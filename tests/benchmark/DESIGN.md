# Benchmark Design & Rationale

This document explains *how* the calibration benchmark is designed and
*why* — the reasoning behind the simulation approach, the scenario
library, the metrics, and the scoring. For *running* the benchmark and
reading its output tables, see [`README.md`](README.md); this document is
the "why" behind those numbers.

The numbered sections are referenced directly from the source
(`metrics.py`, `scoring.py`, `actuator.py`, `sensor.py`).

---

## §1 — What question the benchmark answers

A single one:

> Which Better Thermostat calibration mode keeps the room closest to the
> setpoint — under which conditions, and at what cost in actuator wear and
> energy?

Better Thermostat ships several calibration modes (`mpc`, `pid`, `tpi`,
`heating_power`, the offset family `default` / `aggressive` /
`no_calibration`). They cannot be compared on real hardware on equal
footing: every house, TRV, and week of weather is different, and a single
field test confounds the controller with its environment. The benchmark
removes that confound by putting every controller in the *same* simulated
houses, through the *same* scripted situations, and scoring them by the
*same* criteria.

It is a **comparison and regression tool**, not a deployment validation.
The absolute scores are simulation artefacts; the *relative ranking* and
the *per-dimension breakdown* are what carry meaning.

---

## §2 — Design philosophy

### Pure simulation, fully deterministic

No Home Assistant runtime, no hardware, no recorded data at run time:
the rooms (§8) are parameter sets fitted once. Every result is
a deterministic function of *code + seeds*. The same commit always
produces the same matrix. This is what makes the benchmark usable as a
regression gate: a number that moves is a number that a code change moved,
not weather noise.

All randomness (sensor noise, sample jitter, stochastic windows,
synthetic weather) flows from explicit seeds. The sensor RNG is seeded
per scenario (derived from the scenario name via a stable CRC, not
Python's salted `hash`) so noise realisations are decorrelated across
scenarios yet reproducible run to run. A realisation
(`scenarios.realised`) draws the sensor's noise and the scenario's
random events anew: S21's window openings and the weather of S37–S40
come from seeds of their own. `--seeds N` averages every cell over N
realisations. The training rooms run realisations 0 to N − 1, the
holdout rooms 1000 onwards (`runner.REALISATION_BASE`), however they are
selected, and `--seeds` stops at 1000 (`runner.MAX_SEEDS`), so a holdout
run never replays the noise, windows or weather a training run has seen.

### Functional decomposition: plant / sensor / actuator / controller

The simulator separates the things a real controller cannot see from the
things it acts on, mirroring the physical signal chain:

```text
            commanded valve %                    measured °C
controller ───────────────► actuator ──► PLANT ──► sensor ──► controller
 (adapter)                  (flow curve)  (RC2/3)   (lag,        (next step)
                                                      noise,
                                                      dropout)
```

* **Plant** (`plant.py`) — the room's thermal truth (an RC2/RC3 model,
  §8). It owns `T_room`, `T_rad`, optionally `T_wall`. The controller
  never reads this directly.
* **Sensor** (`sensor.py`) — converts the plant's true temperature into
  what the controller actually *sees*: sampled, lagged, optionally noisy,
  biased, drifting, or dropped out. This is where "garbage in" enters.
* **Input stage** (`input_stage.py`) — what Better Thermostat makes of
  the sensor reports before a controller sees them: the 0.11 K
  acceptance gate, the EMA and its slope, as `events/temperature.py`
  keeps them. The runner also models the TRV's own sensor and runs the
  production controllers only on BT's control cycles.
* **Actuator** (`actuator.py`) — converts the controller's commanded
  valve-% into the *delivered* flow the plant receives (a non-linear flow
  curve, deadband, stiction, quantisation). This is where "intent ≠
  action" enters.
* **Controller adapter** (`adapters/`) — the unit under test. Wherever
  possible it calls the **real production code**: `mpc_adapter`,
  `pid_adapter`, `tpi_adapter` import and invoke `compute_mpc` /
  `compute_pid` / `compute_tpi` unchanged. The adapter only translates
  between the benchmark's `BenchmarkContext`/`BenchmarkOutput` and the
  controller's native interface; it adds no control logic of its own.

This separation is the core design decision. It lets one controller face
a sensor fault and an actuator fault as *independent* perturbations, and
it keeps the comparison honest: every controller sees the identical plant,
sensor, and actuator.

> Fidelity caveat: the `heating_power` adapter and the offset-family
> adapters re-implement their logic in pure Python because the production
> versions are bolted onto the HA entity and cannot be called headless. A
> drift-guard test (`tests/test_production_drift.py`) pins the
> `heating_power` formula to its production source so the re-implementation
> cannot silently diverge.

> Production path: the `mpc_v2` rows run MPC v2 through the functions the
> integration calls on every control cycle (`MpcV2ProductionAdapter`): the
> plant prior `Auto` resolves, one controller state per 0.5 °C target
> bucket and, for a single TRV, the re-identification samples, fits and
> their adoption. A twin test
> (`tests/test_mpc_v2_production_drift.py`) runs a day through the adapter
> and through `_compute_mpc_v2_balance` side by side and holds every cycle
> of the two equal. A run starts as a new installation does, on the
> `120 min` start model, so a scenario run scores `Auto` within its
> first days and the service runs the days after them. Figures below
> that ran MPC v2 on the fixed 480 min prior of the `Medium` room size,
> without one state per target bucket, say so; so were the checks of the
> scoring that pool MPC v2's runs with those of other controllers (the
> saturation counts of §3, the correlations and short-run shares of §6).

---

## §3 — Why oracle-normalisation

A raw metric is uninterpretable. Is "0.3 K overshoot" good? It depends
entirely on the house and the disturbance — 0.3 K on a fast small room in
a gentle step is poor; 0.3 K on a leaky house during a −15 K cold snap is
excellent. Comparing raw metrics across scenarios is meaningless.

So every scenario is *also* run by a **reference**: four runs of
`IdealOracleAdapter` (`adapters/oracle.py`) on the same plant. Its metrics
define the per-scenario reference:

* The reference's value → score **1.0**
* A controller at the **failure threshold** (§6) → score **0.0**
* Linear interpolation in between, clamped to `[0, 1]`

This makes scores comparable *across* scenarios and houses: 0.85 always
means "85 % of the way from the failure threshold to the reference, in
this specific situation".

### The reference is a bound on comfort

A candidate that beats the reference scores 1.0 through the clamp, so a
reference that can be beaten says nothing about the candidates that beat
it: "better than the reference" would not mean "better". The reference is
therefore built to be at least as comfortable as any controller of the
plant can be, in every run, component by component.

Each run is a receding-horizon optimiser that knows what no real
controller knows: the simulated plant itself (its parameters, its full
state with the radiator and the wall, the true room temperature behind
the sensor), the actuator's curve and the pipe delay. It decides the
radiator's heat input, in which the plant is linear, so the plan is a
quadratic programme on the exact discrete plant, solved with `daqp`. The
plan reaches three days ahead in blocks of 2 min for the first half hour,
then 10 min to 4 h, 30 min to 12 h and 3 h to 72 h, and is solved again
every 30 min, and again as soon as a window opens or closes or the heat
source pauses or resumes, so that no block straddles a step in the heat
the radiator can take. It holds the band and the overshoot at the end of every
block and at every simulator step of its first 90 min, the half hour it
runs and the hour after it in which the heat it leaves in the radiator
still reaches the room: a plan that saw the room only at block ends
could heat into a window it would not see open between two of them. It
keeps 0.005 K inside the band, so a state it plans on the band's edge
does not fall outside it by a rounding error. The valve
fraction that delivers the planned heat follows from the radiator's
temperature at each step, up to a full valve, so the room follows the
plan between two solves, and the actuator's curve turns it into a
command, so non-linear valves, deadbands and hysteresis cost the
reference no more than their physics does. While a window is open or the
heat source pauses, the radiator takes no heat from it, as from every
candidate.

Three of the runs are clairvoyant: they know the scenario's whole future
(setpoint, outdoor temperature, sun, windows, heat-source pauses, flow
temperature). Each minimises one comfort component of the scored phase
first and discomfort second, because no single controller is best in
all three. Against the 5-minute window of S09 in the fastest training
room (`ideal_106_bedroom1088`), the run that minimises discomfort heats
the room ahead of the window and overshoots the setpoint by 0.86 K; the
run that minimises overshoot heats nothing ahead and pays 2.4 times the
discomfort (2.02 against 0.84 K·h).

| run | minimises first |
|---|---|
| `ideal_oracle:discomfort` | the deviation beyond the comfort band over the scored phase |
| `ideal_oracle:overshoot` | the largest excess over the setpoint in the scored phase |
| `ideal_oracle:settling` | the deviation beyond the band before the setpoint next moves, weighed by the share of that window gone by, as the settling metric weighs it: a thousand times discomfort at the window's end, never less than discomfort, so the run enters the band early and stays; after it, comfort only breaks ties |

Before the scored phase these runs weigh discomfort at a thousandth, so
they do whatever helps the scored phase: they heat before a setpoint step
and before a window opens. Each comfort component of the reference is the
best value any of the four runs reaches in it (`runner.reference_metrics`).

The clairvoyant runs control the true room temperature, so a sensor's
calibration error (S17's bias, S18's drift) is not theirs: they hold the
room at the setpoint. Both faults start with the scenario, on a room held
at the true setpoint (§7). A reference that shared the fault, holding the room
where the sensor reads the setpoint, could be beaten by a controller that
errs the other way, so in S17 and S18 discomfort is scored against the
room the sensor misleads every candidate about: the fault costs comfort.

**The yardsticks of valve travel and energy.** The clairvoyant runs
spend whatever the scored phase gains from, and nothing before it counts
against them: through S16's vacation the discomfort run keeps the room
warm for the return and delivers 580 K of heat on average over the
training rooms, where the run without foresight, which keeps the
vacation setpoint, delivers 553 K. Their valve travel and heat measure
that strategy, not what following the scenario takes. The fourth run, `ideal_oracle`
(`tracking`), knows the plant as the others do but not the future: it
plans as if every input stayed at its present value, plans again as soon
as one moves (the outdoor temperature by 0.5 K, the sun by a twentieth),
and holds the room where the sensor reads the setpoint, as a controller
must that cannot see the sensor's calibration error. Its valve travel
and motor starts, and its heat, are the actuator and energy yardsticks: what a controller
that knows the room needs to move and spend to follow the scenario as it
comes. It scores 1.0 on both by construction, except where it moves the
valve more than the actuator ceiling of §6 or starts its motor more than
once per control tick. Its comfort is that of
the best controller without foresight, and it is no bound: over the
training matrix of the acceptance check below, candidates beat its
discomfort beyond the tolerance in 2782 runs, its overshoot in 4033 and
its settling in 42.

### The acceptance check

The plan's blocks leave the reference a little short of the true
optimum, so a candidate counts as beating it only beyond a tolerance
(`scoring.beaten_components`): 0.005 K of discomfort averaged over the
scored phase, 0.05 K of overshoot, and 0.005 K of settling, the
deviation averaged under the settling weight (§6). The reference is
accepted when no candidate beats it in any component beyond those
tolerances. `test_reference_bound.py` checks that on six short
scenarios, S21 among them, with seven controllers in the fastest and the
slowest named room and in three training rooms whose radiator the named
rooms do not have (the least headroom, a linear valve on the steepest
radiator, the coolest flow), the ceiling check of `test_regression_gate.py`
on every gate run.

Over the default matrix, the 26 training rooms, the 29 scenarios that
run in every room and all 31 controllers besides the reference (23 374
runs), no candidate beats the reference in any component beyond its
tolerance. Within it, and counting a run as ahead where it is ahead by
more than 1e-9 K, a rounding floor, candidates come out ahead on
overshoot in 404 runs, by at most 0.016 K: `default`, linear P,
`no_calibration`, TPI and `heating_power` in S31's coarse valve (182
runs), in S21 (167) and in S07 (45), a few in S03, mostly where they
leave the room below the setpoint. On discomfort 336 runs are ahead, by
at most 0.0025 K, and on settling 76, all of them in S13's cold start
and most of them by the indirect-TRV wrappers. Counting any lead above
zero, 754 runs are ahead on overshoot and 343 on discomfort.
In the same matrix in the holdout rooms one run beats the reference
beyond the tolerance: `bangbang` in S21 in `ideal_169_hall1550`, ahead
on discomfort by 0.0058 K against a tolerance of 0.005 K. Planning again
at every window event, which makes every block start where a window
opens or closes, did not remove it, so a block that straddles a window
event is not its cause; what is has not been found. It is left as it is: the holdout
rooms confirm, they do not tune the reference, and the room is one of
the nine an earlier split trained on.

The constraints at every step of the first 90 min are what makes S21
pass. A plan that saw the room only at block ends drives the valve open
in S21 into a window that opens between two block ends, and its
overshoot run peaks 0.12 K above the setpoint, unseen; candidates that
stay cold would beat it there by up to 0.2 K.

The run without foresight is no bound (see above). A feedback oracle
that inverts the plant's steady state and feeds back proportionally on the true room
(`SteadyStateOracleAdapter`, which normalises no score) is
beaten in the training matrix by `mpc_v2`, `tpi`,
`pid`, `mpc`, `heating_power`, `bangbang`, linear P, `default`,
`aggressive` and `no_calibration` (7540 runs, MPC v2 on the fixed
480 min prior of the `Medium` room size) 3788 times on discomfort,
by up to 1.1 K on average over the scored phase, 568 times on
overshoot, by up to 2.8 K, and 110 times on settling.

### Rooms with several TRVs

The multi-TRV matrices (README, *Multi-TRV*) put three radiators behind
three TRVs into each room. The reference models all of them: its state
holds every radiator's temperature, the room's and the wall's, and its
decision is each radiator's heat input in each block, bounded by what
that radiator's full valve gives. Each TRV gets its own command, which
no candidate can send: a candidate's one command goes to every TRV.
A TRV that ignores commands below a deadband gives either no flow or at
least the flow at the deadband, which no convex programme expresses.
The plan is solved once without that floor, then again with each of
that TRV's blocks held shut or held at least at the floor, whichever
the first plan was nearer; at each step a flow that still falls inside
the deadband goes to the nearer of the two. Its valve travel and
motor starts, the actuator yardstick, are each TRV's own, averaged over
the TRVs, not those of their mean command. On one radiator behind one
TRV the plan is the single-TRV reference's (`test_multi_trv.py`).

Over the multi-TRV training matrix, the 26 training rooms, the 29
scenarios that run in every room, the three layouts and eight
controllers (`mpc_v2`, `pid`, `tpi`, `heating_power`, `mpc`, `default`,
`no_calibration`, `bangbang`; 18 096 runs, MPC v2 on the fixed 480 min
prior of the `Medium` room size), one run beats the reference
beyond its tolerance: PID in S09 in `ideal_106_bedroom1088` in the
`heterogeneous` layout, ahead on discomfort by 0.0053 K against a
tolerance of 0.005 K. The next leads on discomfort are 0.0039 K (PID
in S07) and 0.0037 K (`bangbang` in S24), both in `heterogeneous`; in the
other two layouts no lead exceeds 0.0025 K. The most a candidate comes
out ahead on overshoot is 0.041 K. In the same matrix in the holdout rooms three runs
come out ahead beyond the tolerance, all `bangbang` in S21 in
`ideal_169_hall1550`, one per layout, by 0.0058 K of discomfort against
a tolerance of 0.005 K: the single-TRV case above, on three radiators.
`test_multi_trv.py` checks the bound on four short scenarios,
three layouts and two rooms with seven controllers.

### What a bound costs

A 1.0 in comfort means "as good as the best a controller of this plant
can do in that component", which no controller reaches in a scenario
whose components trade off — the reference's own runs included. Where
foresight helps, the gap between the bound and any controller without
it is large and much the same for all of them. The reference settles
the small steps of S01 and S35 within minutes by heating ahead of them,
and in S16 and S30 it has the room warm when the occupants return;
discomfort saturates there for each of `mpc_v2`, `pid`, `tpi`,
`heating_power` and `mpc` in 12 of the 26 training rooms in
S16 and in eight in S30. That lowers every candidate's
comfort score in those scenarios and leaves less of the scale to tell
them apart there. Settling is measured so that it keeps a slope there
(§5): over the 26 training rooms it reaches its failure in 1.5 to 10 %
of the settling runs of those five, and only where the room stays far
from the setpoint does it saturate: in 70, 54 and 99 % of the runs of
`default`, linear P and `no_calibration`, which leave the room cold.
In more than 99 % of the saturated runs of these eight, `bangbang` and
`aggressive`, discomfort has reached at least half its failure.

Service runs score each day against the same four runs over the whole
service; the clairvoyant runs bound the service as a whole and each day
only as far as the day is what their plan works for.

---

## §4 — The five user-priority dimensions

The benchmark frames "good control" as five dimensions a user actually
cares about. Four are measured per run; the fifth is suite-level.

1. **Comfort** — how close the room stays to the setpoint. The headline
   axis; everything else is a cost paid to achieve it.
2. **Actuator longevity** — valve wear and TRV battery drain. A
   controller that tracks perfectly by thrashing the valve is a bad trade
   on battery-powered Zigbee hardware.
3. **Energy** — heat actually spent beyond the optimum. Heat below it
   earns no extra credit; where it misses the setpoint, comfort counts
   it.
4. **Resilience** — behaviour under faults (sensor dropout, large
   disturbances). Not a separate per-run score: it surfaces as
   catastrophic comfort/actuator values on the fault scenarios (§7-E/F),
   captured by averaging across the library.
5. **Adaptation** — learning quality across runs (e.g. `heating_power`'s
   EMA, MPC's online estimates). This is a *suite-level* property, not a
   single-run metric, so it is not in the score matrix; it shows up
   indirectly in the cold-start and restart scenarios (§7-H). A
   scenario lasts 2 h to 21 days, the same in every
   room, after a day of holding the room, so the score matrix scores a
   new installation's first days to weeks; the service runs keep one
   controller for two weeks and score each day, so a room that has
   learned is scored as well.

The score matrix reports the first three as explicit columns; resilience
and adaptation are emergent across scenarios. This is why the per-scenario
σ (stdev across scenarios) matters as much as the mean — a controller with
a great mean but a high comfort σ is fragile on a subset of conditions,
which is exactly a resilience signal.

---

## §5 — Metrics: what is measured and why

All metrics are computed from a `TimeSeries` (`metrics.py`) of
`(t, T_room, T_setpoint, valve_percent)`. Per dimension:

### Comfort

* **discomfort_K_h** — ∫ max(|T − setpoint| − 0.2 K, 0) dt over the
  scored phase, in K·h: how far and how long the room sat outside the
  band a user does not notice. Unlike the peak overshoot, it charges an
  oscillation that starts after settling and an offset that never
  closes, for as long as they last, and it weighs every hour of the
  scored phase alike. `transient_duration_h` records the length of the scored phase.
* **max_overshoot_K / max_undershoot_K** — peak excursion past the
  setpoint, measured only after `transient_start_s` (so the initial rise
  isn't counted as overshoot). Captures the worst-case the user feels.
* **settling_error_K_h** — ∫ (τ / W) · max(|T − setpoint| − 0.2 K, 0) dt
  over the settling window, in K·h: the window runs from the start of
  the scored phase to the next move of the setpoint or the end of the
  run (`settling_window_min`, W), and τ is the time since it opened. It
  measures how much of the step's error is still there late in the
  window: a deviation as the setpoint moves weighs nothing, one as the
  window closes weighs fully.

  It replaces the time until the room enters the band to stay, which
  saturated: over the 26 training rooms and ten controllers
  (`mpc_v2`, `pid`, `tpi`, `heating_power`, `mpc`, `default`,
  `no_calibration`, `bangbang`, linear P, `aggressive`), 69 %
  of the candidate runs that score settling, and 63 % of those of the
  first five, reached its failure, mostly because the room was outside
  the band when the window closed. Whether such a run missed the band by
  0.05 K or by 2 K, after three hours or three days, that time could not
  say, so an optimiser saw no slope there. The integral has one
  everywhere:

  - it is continuous, with no step at the band's edge or at the window's
    end, and more deviation at any moment never lowers it;
  - touching the band briefly saves only the deviation of the minutes
    spent in it, and leaving the band again late in the window costs
    more than leaving it early, so neither games it;
  - it measures what discomfort does not: discomfort weighs every hour
    alike, so two runs with the same K·h score the same there whether
    the error closes right after the step or lingers to the end. Settling
    separates them, charging an error that persists (a slow approach, a
    tail, an offset that never closes) up to fully and the error right
    after a step hardly at all. Where an offset lasts, both count it:
    that is what not settling means, and the time to settle charged it
    too, as its full penalty.

  The reference's settling run minimises the same deviation under the
  same weight, held at least at discomfort's weight where the window has
  just opened (§3); no candidate comes out ahead of it beyond the
  tolerance of the acceptance check. Only a
  scenario whose scored phase opens with the
  setpoint moving away from the temperature the room has been held at,
  by more than the band, scores settling (`scenarios.scores_settling`):
  a step at the start of the scored phase, or the cold start of S13. In
  the others the room starts in the band, and the deviation after it
  would measure only the last disturbance, which discomfort already
  counts. In a room whose radiator brings it into the band late or never,
  settling is not scored either: only where the reference settles within
  half the settling window (`scoring.reference_settling_is_scored`).
  Elsewhere even the reference is still outside the band late in the
  window; that deviation is the radiator's shortfall, which every
  candidate shares, and scoring it would hand every candidate settling
  credit for the room's physics. Comfort weighs discomfort and overshoot
  2:1 there, as in a scenario without settling.
* **settling_time_min** — minutes from the start of the scored phase
  until the room enters the band `|T − setpoint| < 0.2 K` for the last
  time in the settling window, ∞ if it is outside the band when the
  window closes. Reported, not scored; the reference's decides where
  settling is scored.
* **held_offset_K** — how far the controller's day of holding (§7) left
  the room from the setpoint, the offset of its own equilibrium after a
  day. The run itself starts every controller on the held room, so this
  is reported, not scored.
* **steady_state_error_K** — mean absolute error over the final 30 min;
  the offset a user would read on the thermostat once things calm down.
  Reported as a diagnostic: discomfort already contains it.
* **rmse_tracking_K** — RMS error across the whole transient, inside the
  band included.

### Actuator longevity

* **total_valve_travel_percent** = Σ|Δu| over the run, scored per 24 h
  of the run (`run_duration_h`) together with the motor starts. A
  precise controller (the reference included) makes *many small* moves;
  counting "cycles" would punish it for being smooth. Summed absolute
  travel prices the distance: every millimetre of motor movement costs
  the same battery regardless of whether it reverses direction.
* **motor_start_count**, **motor_starts_per_day** — how often the
  position the valve *holds* changes, on the whole-percent grid a TRV's
  motor positions to (`metrics.MOTOR_STEP_PERCENT`); where a group's
  TRVs hold positions of their own, each TRV's starts averaged over the
  group. Travel misses what every start costs whatever distance follows:
  the motor's inrush, the gear's backlash taken up and the position or
  end-stop check, so twelve 1 % steps wear the drive more than one 12 %
  step. The count is taken after the actuator model (`actuator.py`), for
  every mode alike: a command that the valve's deadband, hysteresis or
  quantisation swallows starts nothing, a drift within one percent
  starts nothing, and the close for an open window starts the motor as
  any other move does. For the modes in which the TRV regulates itself
  (the offset modes and the indirect TRVs) the position is that of the
  TRV's own motor, which moves only once the opening its loop wants lies
  a deadband away (§8, Actuator). Scored with the travel (§6).
* **valve_cycle_count** — direction reversals (with a 0.5 % deadband to
  ignore micro-noise). Reported as diagnostics, *not* scored.
* **radio_write_count**, **radio_writes_per_day** — how often Better
  Thermostat sends one TRV a changed command: the whole-percent valve
  command in the valve modes, the setpoint it pushes in the indirect
  modes (`BenchmarkOutput.sent_setpoint`, the setpoint before the TRV's
  latency); where the TRVs of a group get commands of their own, each
  TRV's writes counted on its own whole-percent command and averaged
  over the group. A battery TRV pays for every command it receives
  (radio, often a wake-up) whatever it then does with it. While a window is open
  BT switches the TRV off with a mode write, whatever the controller
  does, so those samples count no write, and the first command after the
  window is compared with the one sent before it; keep-alive writes are
  not simulated. The offset modes (`default`, `aggressive`,
  `no_calibration`) report none (NaN): the benchmark models the loop the
  TRV closes on the offset, not the offset BT writes, its rounding and
  its write throttling, and modelling them would take a model of
  `calibration.py`'s offset channel the passive adapters do not have.
  Reported, *not* scored: the actuator score prices the motor, which
  wears; radio time drains the battery too, but it does not depend on
  the valve, and no comparable price per write exists for it yet.

### Energy

* **delivered_heat_K** = ∫ coupling·(T_rad − T_room) / tau_room dt, the heat
  the radiators delivered to the room, expressed as the room-air
  temperature rise it would cause without losses. Taken from the plant, so
  deadband, stiction and pipe delay count as they act on the room.
  Scored one-sided against the heat of the reference's run without
  foresight (§3, §6): heat beyond it is waste; heat below it earns no
  extra credit. It is usually a missed setpoint, which comfort scores
  once, in the dimension the user feels it in; where the reference heats
  more, as under sun, it is a saving the score does not reward.
* **heat_per_kelvin_K** — the heat that warms the room 1 K above its
  held state and holds it there over the run, from the plant itself
  (`plant.heat_to_hold_warmer_K`): the 1 K that warms the air, the extra
  loss to outdoor and, on an RC3 plant, the heat that charges the wall on
  its way to its new rest. With the room held 1 K warmer from rest, the
  wall's excess relaxes to `r / (1 + r)` at the rate
  `(1 + r) / tau_wall`, and over a run of length D the yardstick is
  `1 + r / (1 + r) · D / tau_room + (r / (1 + r))² · tau_wall / tau_room
  · (1 − exp(−(1 + r) D / tau_wall))`; on an RC2 plant `1 + D / tau_room`.
  The first two terms alone, the air's 1 K and the steady-state loss,
  left out the wall's charge, which in these rooms is several times the
  air's: over the training rooms the full heat is a median 2.0× those
  two terms over 6 h, 2.2× over 24 h and 1.6× over 72 h (up to 4.3×),
  so the energy score failed at 0.12–0.5 K of sustained over-heating
  depending on the wall, not at 0.5 K. The energy score's yardstick (§6).
* **integral_valve_percent_minutes** = ∫ valve% dt of the commanded valve.
  Reported as a diagnostic, *not* scored: it charges a valve the actuator
  never opened, and it overstates a wide-open valve, because a hotter
  radiator takes up less heat per valve percent.

### Diagnostics (measured, not scored)

* **time_above/below_setpoint_K_h** — asymmetric comfort accounting in
  K·h (the BOPTEST `tdis_tot` split), for analyses where overshoot and
  undershoot have different cost.
* **valve_sweet_spot_residency_percent** — fraction of time the valve sits at
  40–60 %. Heat-pump COP suffers at the extremes; mid-range modulation is
  efficient. Surfaced for heat-pump scenarios (§7-G), not folded into the
  score.

---

## §6 — Scoring: thresholds and profiles

Each dimension maps its metrics to `[0, 1]` against the reference (§3):
each comfort component against the clairvoyant bound, valve travel and
heat against the run without foresight. **Failure thresholds** are chosen
so the scale is interpretable rather than arbitrary. Where the text below
says "oracle", it means that reference:

* **Comfort** = 1 − (0.5·discomfort-excess + 0.25·overshoot-excess +
  0.25·settling-excess). Discomfort fails at a mean of 0.5 K beyond the
  oracle's, averaged over the scored phase but over at least 4 h, so a
  brief event in a short scenario still weighs; overshoot fails at +1 K
  extra. Settling fails where its deviation (§5), averaged under its
  weight over the settling window (the weight integrates to half the
  window), lies 0.5 K beyond the oracle's (`SETTLING_FAILURE_K`): the
  discomfort threshold, so a room that stays 0.7 K off the setpoint to
  the window's end fails both, and one that stays 0.3 K off loses a fifth
  of each. The threshold is taken from discomfort, not fitted to the
  matrix. Without an oracle settling, settling scores nothing. In a scenario
  that scores no settling (§5) discomfort and overshoot share the comfort
  score 2 : 1. Discomfort carries half the weight because it is the only
  component that sees the whole run.
  The threshold below moves both: discomfort's and, since settling takes
  it from discomfort, settling's. Between 0.25 and 1 K it keeps
  `mpc_v2` first and `pid` second (balanced, mean over the
  training rooms; the 0.5 K scores are the training column of the
  [README results](README.md#results)):

  | threshold | `mpc_v2` | `pid` | `tpi` | `no_calibration` | `default` | `mpc` | `heating_power` | `bangbang` |
  |---|---|---|---|---|---|---|---|---|
  | 0.25 K | 0.769 | 0.729 | 0.673 | 0.606 | 0.670 | 0.666 | 0.649 | 0.527 |
  | 1 K | 0.840 | 0.818 | 0.806 | 0.646 | 0.753 | 0.763 | 0.797 | 0.656 |

  Moving discomfort's threshold alone, with settling's held at 0.5 K,
  changes these scores by at most 0.010 and no pair's order (measured
  with MPC v2 on the fixed 480 min prior of the `Medium` room size). It moves the controllers
  that leave the room cold: at 0.25 K `default` comes within 0.003 of
  TPI and ranks above MPC v1; at 1 K it ranks below both.

  Settling largely re-measures discomfort: over the settling-scored
  runs of the ten controllers of §5 in the training rooms (2710 runs)
  the two penalties correlate at r = 0.87, and at r = 0.81 over the 1885
  runs where neither saturates; a lasting offset late in the window
  costs in both. Comfort therefore weighs late deviation more than early
  deviation, which is the intent, and gives an optimiser no separate
  signal for the speed of settling. Subtracting a run's own late offset
  from its settling deviation would isolate the transient, but it would
  reward a run that holds an offset over one that closes it late, and
  the reference, which minimises the deviation itself, would no longer
  bound it; so the component stays as it is.

  Whether a cell scores settling switches at a reference that settles
  within exactly half its window, and the comfort weights switch with
  it, from 0.5 / 0.25 / 0.25 to 2/3 and 1/3. Of the 338 training cells
  of a scenario that scores settling, 271 score it, 48 have a reference
  that never settles, and 13 lie near the switch, with the reference
  settling between 40 and 60 % of its window (8 between 45 and 55 %);
  a small change of a room moves those cells' weights for every
  candidate alike.
* **Actuator** = 1 − ln((cost + 200 %) / (yardstick + 200 %)) / ln 30,
  clipped to [0, 1]. The cost is the run's valve travel per day plus
  2 % of travel for each motor start per day (§5,
  `MOTOR_START_COST_PCT`); the yardstick is the oracle's cost, its travel
  taken at most at 1000 % a day (`ACTUATOR_CEILING_PCT_PER_DAY`) and its
  starts at most at one per control tick of Better Thermostat, 288 a day
  (`MAX_REFERENCE_STARTS_PER_DAY`, 86 400 s / `CONTROL_TICK_S`). Both
  are taken per day of the run, for the candidate and the oracle alike,
  so a run's length does not change the score of the same daily
  behaviour. At or below the yardstick the score is 1, so the oracle
  scores 1 against itself wherever neither cap binds.

  *A start's price.* Every start runs the motor for about 0.5–1 s
  before the valve moves usefully: the inrush, the gear's backlash taken
  up, and the position or end-stop check. A TRV drive runs its whole
  stroke in 25–40 s, so a start costs as much as 1.3–4 % of travel; 2 %
  sits inside that range. Over the training rooms the ranking barely
  depends on it (balanced, mean over the training rooms):

  | start cost | `mpc_v2` | `pid` | `mpc_v2+indirect_trv` | `tpi` | `heating_power` | `mpc` | `default` | `bangbang` |
  |---|---|---|---|---|---|---|---|---|
  | 1 % | 0.814 | 0.780 | 0.746 | 0.745 | 0.722 | 0.720 | 0.700 | 0.590 |
  | 2 % | 0.809 | 0.779 | 0.748 | 0.744 | 0.723 | 0.723 | 0.699 | 0.597 |
  | 5 % | 0.798 | 0.777 | 0.751 | 0.740 | 0.724 | 0.726 | 0.698 | 0.610 |

  The first four ranks hold at every price; `heating_power` and `mpc`
  trade the fifth. With MPC v2 on the fixed
  480 min prior of the `Medium` room size, of the 120 pairs of the 16
  candidates 3 swapped between 1 and 2 % and 4 between 2 and 5 %, each
  pair lying within 0.025 of each other at either price. MPC v2 as it
  ships starts its motor more often than the other modes, so it loses
  the most to a dearer start: 0.016 between 1 and 5 %.

  *The reference's starts.* The oracle commands a continuous valve and
  pays nothing per command, so its plan moves the valve at almost every
  step; on the whole-percent grid it starts the motor a median 29 times a
  day over the training cells, 321 at the 90th percentile and up to
  1608. BT reaches the valve once per control cycle, so the yardstick
  counts at most one start per tick; the cap binds in 88 of the 754
  training cells, where the oracle's own run then scores below 1. With
  the travel ceiling (112 cells) the oracle's actuator mean is 0.974.

  *A logarithm, not a line.* The cost spans two orders of magnitude:
  the oracle's median is 123 % a day, `default`'s 192, `pid`'s 685,
  `mpc`'s 2007 and `aggressive`'s 3417 (medians over the training
  cells). The linear scale that failed at five times the yardstick put
  57 % of `mpc`'s runs and 25 % of `pid`'s at 0, where halving their wear
  changed nothing. On the logarithm each doubling of the offset cost
  (cost plus 200 % a day, see below) costs the same share,
  ln 2 / ln 30 = 0.20, wherever it lies, as each doubling of the wear
  halves the battery's or the gear's life; well above the floor that is
  close to a doubling of the cost itself. No gated controller reaches 0
  in any training run, and `aggressive`, the most, in 3 %. The score
  reaches 0 where the offset cost is 30 times the offset yardstick,
  `cost = 30 · yardstick + 5800 %` a day: a TRV whose batteries last a
  heating season of about 210 days at the reference's wear lasts a week
  at thirty times it, which no user keeps (`ACTUATOR_FAILURE_RATIO`).

  *The floor.* Cost and yardstick are both offset by 200 % a day
  (`ACTUATOR_FLOOR_PCT_PER_DAY`) before they are compared. It keeps the
  score continuous as the oracle's cost nears zero: against an idle
  oracle a candidate loses 0.12 at 100 % a day, 0.20 at 200 % and
  reaches 0 at 5800 %, instead of failing on any movement. The floor sits a little below
  what the oracle moves the valve on an ordinary day of use: on a
  `setback_sine` service day (two setpoint changes and a daily outdoor
  swing) its median travel is 254–405 % a day across the training rooms,
  save 2 % in `ideal_139_kitchen1315`, the training room with the least
  headroom; on a `winter_weather` day it is 248–783 %. Within the
  scenario library the oracle moves much less per day in most runs,
  because a scenario is one event followed by a long settled tail: a
  median of 65 % a day, about 1200 % at the 90th percentile and about
  9700 % at the 99th (percentiles interpolated linearly). The travel
  ceiling sits below that 90th percentile; it binds in 112 of the 754
  training cells, in S21 and S36 in every room and in S25, S31, S06, S20
  and S07 in some. Without it a candidate could move the valve as much
  as the oracle's thousands of percent a day in S21 and S36 without
  losing a point. A fixed floor per run would make the score depend on
  the run's length: a run ten times as long would keep the same floor
  over ten times the valve travel.

  *The TRV's own motor.* The offset and indirect modes run their
  motor behind the TRV's deadband (§8), and that deadband is an
  estimate, not a measurement. The offset modes depend on it most,
  because nothing but the TRV's own loop moves their valve:

  | motor deadband | `default` | `no_calibration` | `aggressive` | `mpc_v2+indirect_trv` | `tpi+indirect_trv` |
  |---|---|---|---|---|---|
  | 2 % | 0.668 | 0.629 | 0.682 | 0.750 | 0.713 |
  | 5 % | 0.699 | 0.616 | 0.683 | 0.756 | 0.718 |
  | 10 % | 0.691 | 0.601 | 0.682 | 0.768 | 0.742 |

  (Training rooms, balanced, MPC v2 on the fixed 480 min prior of the
  `Medium` room size; the other modes do not change.) `default`
  moves by 0.031 between 2 and 5 %: at 2 % it ranks behind
  `mpc+indirect_trv` and `aggressive`, at 5 % ahead of both, and its
  motor starts fall from 94 to 26 a day. `no_calibration`
  moves the other way, by 0.028 from 2 to 10 %: its loop closes on the
  TRV's own sensor beside the radiator, and a deadband turns that fast
  loop into a limit cycle that travels more (353, 533 and 768 % a day,
  with 97, 80 and 66 motor starts). Read the rows of the offset modes,
  and their distance to the controller modes, as conditional on the
  5 %; the indirect rows keep their order among themselves except
  `heating_power` and `tpi` behind an indirect TRV, which tie at 2 %.

  **Run length elsewhere.** The other dimensions were checked for the same
  effect. Discomfort is already a mean over the scored phase (K beyond the
  band per hour, over at least 4 h), overshoot is a peak, settling an
  average over the settling window, and energy an excess over the
  oracle's heat against the heat of holding the room warmer over the
  same run; none carries a fixed amount per run. The one fixed term is
  the 1 K of heat that warms the room air in energy's yardstick, which
  weighs in a run of a few hours and vanishes in one of days, as warming
  a room once does against holding it warm. A long scenario does dilute its event, in
  comfort, actuator and energy alike: the scored phase grows, the event
  does not. Every room runs a scenario for the same time, so the
  dilution weighs a scenario against the others, never one room
  against another.
* **Energy** = 1 − max(heat − oracle's heat, 0) / (0.5 K ×
  `heat_per_kelvin_K`) on delivered heat (`ENERGY_FAILURE_K`): failure
  at the heat that warms the room 0.5 K above its held state and holds
  it there over the run, the wall's charge included (§5), the discomfort
  threshold read as a room held that much too warm. The physics behind
  it is the rule of thumb that each kelvin of room temperature costs
  about 6 % of the heating energy (Umweltbundesamt, *Energiesparen im
  Haushalt*, 2003; Verbraucherzentrale NRW), which holds once the wall
  has followed: in the runs of several days (S03, S16, S30) the heat
  that holds a room 1 K warmer is a median 4.8–5.5 % of the oracle's
  heat. In a run of hours the wall has not followed, and charging it
  costs more than the loss over the run: over the whole training matrix
  the median is 28 %, and in the morning sun of S11, where little heat
  is needed, 203 %. Taken from each room's own plant, it charges an
  over-heating run in the scenario's own terms instead of a fixed
  share. Before the wall's charge was counted, the yardstick failed a
  run at 0.12–0.5 K of sustained over-heating depending on the wall,
  0.23 K in the median 24 h training run.

  The ratio it replaces failed at twice the oracle's heat, which no
  controller that follows a setpoint comes near: 0.3 K above the
  setpoint raises the losses by a few per cent, so every controller
  scored 0.93–1.00 and the dimension told them apart by a few
  hundredths. Over the 26 training rooms the mean energy of
  `mpc_v2`, `tpi` and `pid` is 0.86–0.97 and that of
  `bangbang` 0.66; up to 2.3 % of the runs of the first three reach 0,
  `bangbang`'s 7.8 %.
  The fixed 1 K of heat that warms the room air keeps short runs from
  failing on the heat a radiator still holds when the run ends: without
  it the 5 h runs of S07 and S11 would reach 0 in 5 and 7 % of the
  runs of the first five controllers of §5.

  Heating less than the oracle earns nothing, so a controller cannot buy
  energy score by leaving the room cold: `default` and `no_calibration`
  score 1.0 in energy as the oracle does, and pay for the cold room in
  comfort (`test_underheating_buys_no_energy_score` holds that for a room
  held up to 3 K low). What the sharper scale does change is the weight
  energy carries: under-heaters lose nothing in it, controllers that
  overshoot do. Between 0.25 and 1 K the threshold keeps the order of
  `mpc_v2`, `pid` and `tpi` (balanced, mean over the 26 training rooms,
  one seed):

  | threshold | `mpc_v2` | `pid` | `tpi` | `no_calibration` | `default` | `heating_power` | `mpc` | `bangbang` |
  |---|---|---|---|---|---|---|---|---|
  | 0.25 K | 0.803 | 0.760 | 0.729 | 0.616 | 0.699 | 0.722 | 0.713 | 0.561 |
  | 0.5 K | 0.809 | 0.779 | 0.744 | 0.616 | 0.699 | 0.723 | 0.723 | 0.597 |
  | 1 K | 0.812 | 0.793 | 0.752 | 0.616 | 0.700 | 0.724 | 0.728 | 0.628 |

  `default` and `no_calibration`, which leave the room cold, stay behind
  TPI at every threshold; at 0.25 K `heating_power` ranks above MPC v1,
  at 0.5 K they tie and at 1 K MPC v1 is ahead. The
  balanced weights stay 0.5 / 0.3 /
  0.2: they say what a user trades, and a dimension that separates
  controllers is no reason to weigh it less.

The **overall** column is a weighted sum under a `UserProfile`. Four
profiles bracket reasonable priorities — `balanced` (0.5 / 0.3 / 0.2),
`comfort_first`, `longevity_first`, `energy_first` — and the ranking can
flip between them. The profiles exist precisely because there is no single
correct weighting; the honest answer to "which controller is best" is
"for which priority?". Always read the dimension columns to see *why* a
controller wins, not just the overall.

---

## §7 — Scenario taxonomy: what is covered and why

The 38 scenarios are not arbitrary. Each probes a specific stress that a
real Better Thermostat install encounters. They group into families;
within a family, scenarios vary magnitude or plant to expose where a
controller breaks.

### A — Setpoint dynamics (tracking user commands)

| Scenario | Probes |
|---|---|
| `S01_setpoint_step_small` (20→21) | The canonical small step — baseline tracking. |
| `S02_setpoint_step_large` (19→23) | Large step — saturation, overshoot discipline. |
| `S03_frost_to_comfort` (12→21, −2 °C out) | Cold-home recovery: big error + heavy loss. |
| `S04_setpoint_drop` (22→19) | Downward step — must coast down without re-heating. |
| `S06_setpoint_during_heating` (20→22→21) | Mid-transient re-planning. |

*Why:* setpoint changes are the most frequent real event; this family is
the core tracking test (rise time, overshoot, re-planning).

### B — Outdoor / load disturbances (rejecting uncommanded change)

| Scenario | Probes |
|---|---|
| `S07_outdoor_step_cold` (5→−5, hold 21) | Sudden cold snap — disturbance rejection. |
| `S08_outdoor_ramp_warm` (5→12 over 6 h) | Slow load change — drift, integral action. |
| `S22_diurnal_outdoor` (24 h cycle) | Continuous disturbance — never settles. |

*Why:* heat loss is never constant; the controller must hold setpoint
against a moving load.

### C — Fast transient disturbances (the window problem)

| Scenario | Probes |
|---|---|
| `S09_window_open_short` (5 min) | Brief open — recovery from a short, sharp drop. |
| `S10_window_open_long` (20 min) | Sustained open — deep drop + recovery overshoot. |
| `S21_stochastic_windows` (3 random, Annex-79 style) | Realistic irregular venting. |

*Why:* open windows are the classic TRV failure mode (the valve opens
fully against the cold air). Better Thermostat turns every TRV off while
a window is open, whatever the calibration mode, so the runner closes
the valve for every controller, the reference included, for as long as the
window is open. The controller still runs and is told the window is
open. What these scenarios score is how each controller brings the room
back once the window closes, and what its state carries through the
window into that recovery.

### D — Solar gain & forecast (anticipation)

| Scenario | Probes |
|---|---|
| `S11_solar_gain_morning` (trapezoid) | Free heat — should back off the valve. |
| `S32_forecast_mismatch_solar` (sees 1.0, gets 0.0) | Robustness to a *wrong* forecast. |

*Why:* solar gain is significant free heat that an anticipating
controller (MPC) exploits; the mismatch tests that anticipation degrades
gracefully when the forecast is wrong.

### E — Sensor faults (garbage-in resilience)

| Scenario | Probes |
|---|---|
| `S12_sensor_dropout` (10 min none) | Holds sane output through a reporting gap. |
| `S17_sensor_bias` (+0.5 K) | Constant offset — no error beyond the bias it cannot see. |
| `S18_sensor_drift` (+0.05 K/h) | Slow drift — no error beyond the moving blind spot. |
| `S35_sample_jitter` (±45 s) | Irregular Zigbee report timing. |

*Why:* real Zigbee temperature sensors drop out, drift, and report
irregularly. This family is the resilience (§4) backbone.

### F — Actuator faults (intent ≠ action)

| Scenario | Probes |
|---|---|
| `S19_valve_stiction` (5 % stick-slip) | Hunting / limit-cycling on a sticky valve. |
| `S20_valve_deadband` (3 % deadband) | Small steps swallowed by the deadband. |
| `S31_boiler_cycle_stress` (20 % deadband + wobble) | Boiler short-cycling under coarse actuation. |

*Why:* cheap TRV valves stick and have deadbands; a controller that
ignores this hunts and wears the motor.

### G — Plant & HVAC topology (generalising beyond a radiator)

| Scenario | Probes |
|---|---|
| `S05_slow_radiator` (underfloor) | A slow plant — controllers tuned for fast radiators. |
| `S33_ufh_asymmetric` | Underfloor with asymmetric over/undershoot cost. |
| `S23_boiler_limited` (42 °C supply HP) | Low supply temperature — limited authority. |
| `S29_heatpump_steady_state` | Valve sweet-spot residency for heat-pump COP. |
| `S27_pipe_fill_after_idle` (120 s delay) | A setpoint step through the boiler→radiator transport lag. |
| `S39_heat_pump_heating_curve` (7 d, flow 28–41 °C) | A flow temperature that a heating curve moves with the weather. |
| `S40_heat_pump_hot_water` (S39 + 2 × 45 min a day) | A heat source that stops heating the radiators while it makes hot water. |

*Why:* BT runs on radiators, underfloor and heat pumps; a controller must
not assume a hot, fast, instantly-responding radiator.

S39 and S40 run on `PROFILE_HEAT_PUMP_CURVE`, whose radiator is sized for
low flow temperatures (three times the median room's radiator-to-room
coupling). Its `T_water` of 35 °C is the nominal flow temperature; the scenario's `flow_temperature_schedule` sets the water that
actually reaches the radiator, and `heat_delivery_schedule` switches the
heat off. The reference reads the actual flow temperature and the pauses
from the scenario, so the two scenarios score a controller against one
that knows them.

Every scenario leaves headroom: the steady-state valve that holds the
setpoint (`SteadyStateOracleAdapter.steady_state_valve_percent`) stays at
or below 90 % at every five-minute sample of the setpoint and outdoor
temperature the scenario visits (`test_scenario_feasibility.py`). A setpoint the plant cannot hold
saturates every controller at a fully open valve and turns the run into a
measure of the plant's capacity, in which a naive controller ties the
reference. The two synthetic winter weeks reach about −15 °C and therefore run
on `PROFILE_COLD_CLIMATE`, whose radiator is sized for that design
temperature; the median room's own radiator needs 86 % at −15 °C. A
scenario that runs in every room is checked in each named measured room.
The fitted rooms are not held to the rule: each has the radiator its own
pipe clamps measured (§8, *Radiators*), and in the rooms with the least
headroom the cold scenarios open the valve fully. They stay in the
population as the hard cases, scored against the reference in the same
room, which bounds what any controller can do with that radiator.

### H — Lifecycle & operational (real-world operation)

| Scenario | Probes |
|---|---|
| `S13_cold_start` (no prior state) | First-run behaviour with nothing learned, in a room held 5 K below the setpoint. |
| `S24_controller_restart` (reset at 2 h) | HA-restart state rehydration mid-run. |
| `S36_user_override` (API every 8 min) | High command throughput — must not drop updates. |
| `S25_demand_response` (pre-heat / setback) | Grid signals shifting the setpoint. |

*Why:* HA restarts, users fiddle, and grids signal; this family tests
state handling and command throughput — and indirectly adaptation (§4).

### I — Schedules & multi-day (long-horizon realism)

| Scenario | Probes |
|---|---|
| `S14_nightly_setback` | Setback → wake-up → setback. |
| `S15_daily_cycle` (24 h) | Morning / away / evening / night profile. |
| `S16_vacation` (5 d frost-protect, 13 d back) | Long idle then return. |
| `S30_frost_drift_recovery` (7 d frost, 14 d recovery scored) | Recovery from deep setback. |

*Why:* real thermostats run setback schedules; behaviour across day/night
and after long idle is part of everyday use.

### J — Realistic weather weeks (integration / face validity)

| Scenario | Probes |
|---|---|
| `S37_winter_week_humid_continental` (Chicago-like AR(1)) | A full week of synthetic-but-realistic weather. |
| `S38_winter_week_semi_arid` (Denver-like) | A drier, larger-swing climate. |

*Why:* an end-to-end integration test that exercises every subsystem
together over a realistic horizon, as a face-validity check on the
single-effect scenarios.

### K — Indirect-TRV native

| Scenario | Probes |
|---|---|
| `S28_indirect_trv_tado` | Offset-mode TRV behaviour as a first-class scenario (others apply the indirect-TRV wrapper instead). |

### Start and length of a run

**On the clock.** A scenario's events and its duration are wall-clock
times, the same in every room: S15's setback at 22:00 comes 16 h into
the run in the fastest room and the slowest alike, as a household's
schedule does. A slow room answers the same event more slowly, and the
run shows more of its tail.

**From a held room.** Every run starts from the steady state that holds
the scenario's first setpoint at its first outdoor temperature, flow
temperature and sun (`runner.holding_start`, `plant.holding_state`): the
room at the setpoint, the wall at rest, the radiator where the holding
valve keeps it, the pipe's delay line full of that valve and the
actuator at the holding command, which its hysteresis remembers. No
warm-up of a slow room is scored. The one exception is S13: its room is
held at 15 °C and the setpoint is 20 °C from the start. A plant that
cannot hold its first setpoint starts where the fully open or the closed
valve leaves the room, whichever is nearer the setpoint; no scenario in the library reaches that, a service run on an
assumed plant can.

Every controller starts as one that has held the room. It is handed the
holding command as its previous valve, and an adapter that offers
`adopt_holding_valve` is handed it into its state, as below. It then
holds the room for a day under the scenario's first inputs, with the
sensor's noise but without its scheduled dropout, drift or calibration
error (`runner._hold_the_day_before`), so whatever it estimates,
integrates or learns while holding has settled. A sensor fault (S17's
bias, S18's drift) therefore starts with the scenario, on a room held at
the true setpoint. Nothing of that day is scored; the scenario starts the
plant afresh from the same steady state and the controller's clock a day
on, at the same time of day (`HOLDING_DAY_S` is a whole day, and
`test_wall_clock_scenarios.py` holds both). In S13 the controller starts
cold, without that day.

**One start for all.** A controller without integral action holds the
room off the setpoint: after the day of holding, `default` has left it a
median 1.05 K below, `no_calibration` 1.9 K, `heating_power` 0.44 K, TPI
0.27 K, and BangBang 0.16 K above, while PID and MPC v2 end within
0.1 K in nine of ten runs (training rooms, all
scenarios that start held; each run records its `held_offset_K`). In
the few rooms whose radiator cannot hold the first setpoint every
controller ends the day below it. The scenario still starts every controller on the
held room, where the reference starts too, and a controller with an
offset drifts back to it during the run. Continuing the plant from where
the day left it would make the start each controller's own, but a
candidate held below the setpoint then has less to fall in S04 and less
to overshoot when the setpoint drops or the sun comes out, and the
reference no longer bounds it: measured against one version of the
reference, continuing the plant let candidates beat it in 181 training
runs on settling, most of them in S04, and in 12 on discomfort, against
100 and none with the common start. The cost of the common start is that a slow room shows a
controller's own offset only as fast as it drifts there; the
`held_offset_K` column says how far that is.

| adapter | what it is handed at the start |
|---|---|
| `pid` | the holding valve as its integral and as its last output, the bumpless transfer of a PID |
| indirect-TRV wrappers | the holding valve as the inner controller's last command; an inner PID takes it as above |
| `mpc_v2` and its variants | the holding valve as the applied valve of the first cycle; the disturbance observer and the Kalman filter settle during the day of holding |
| `tpi`, `heating_power`, `default`, `aggressive`, `no_calibration`, BangBang, linear P | nothing: their output follows from the readings and their configured state; `heating_power` learns during the day of holding |
| `mpc` (v1) | nothing: its per-bucket learned state starts empty and learns during the day of holding |
| reference runs | nothing, and no day of holding: they read the plant itself and keep no history |

The PID's integral decides most: started without it, a PID closes the
valve on a room at its setpoint, lets it cool and winds the integral up
again, a day of holding does not undo that in the slower rooms, and its
mean overall score in the training rooms falls by 0.140 to 0.602
(actuator by 0.36 to 0.32). Over the first hour of holding 21 °C against
5 °C outdoor with the default sensor, started fresh with the holding
valve, the PID keeps the room within 0.05 K in every training room but
the one with the least headroom (`ideal_139_kitchen1315`, 0.27 K), TPI
within 0.03–0.50 K, `heating_power` within 0.07–0.56 K and MPC v2, on
the fixed 480 min prior of the `Medium` room size, within 0.03–1.06 K.
There MPC v2 moves its valve at least 1.3 times as fast
in its first six hours as on its second day in the same room, which the
day of holding keeps out of the score. The
reference's run without foresight keeps the held room within 0.05 K for
the first hour of every scenario that starts held, non-linear valves
included (`test_wall_clock_scenarios.py`).

**Long enough to settle.** A scenario that scores settling (§5) and
whose settling window runs to its end lasts until the reference's run
without foresight has settled in every named measured room (on its own
plant where it pins one), with a settling window at least twice its
longest settling time. In the split rooms the rule holds where the
radiator can bring the room into the band in time; in the rooms with
the least headroom the run settles late or never, and settling is not
scored there (§5). No settling scenario leaves it unscored in more than
a quarter of the 52 split rooms: S16, S30 and S20, whose 5 h are kept
for its valve deadband, in nine, S03 in eight, S02 in six and the rest
in at most four, each counted against the reference, as scoring decides
it. The three whose schedule closes the window are below. The length is the same
in every room; scores are per hour or per day of the run, so the length
weighs a scenario's event against the other scenarios, not one room
against another. `test_wall_clock_scenarios.py` holds every such
scenario to the rule, in the named rooms and in the split room where
that run settles slowest among those that score settling, and lists the
rooms that do not (found by a sweep of all 52).

The lengths were set against a slower oracle, a steady-state inversion
with proportional feedback, so in the named rooms most of them hold the
rule several times over. The settling column is the run without
foresight's longest settling over the 57 rooms (the five named and the
52 split rooms; the room it is in), on the run's own plant where it pins
one, among the rooms where it settles at all; the last column counts
the rooms where it never does. A room scores settling only where the
reference settles within half the window (§5):

| scenario | designed | runs | longest settling | settling window ÷ settling | never settles |
|---|---|---|---|---|---|
| S01 setpoint step 20 → 21 | 3 h | 24 h | 7.9 h (`ideal_228_hall2105`) | 3.0 | 4 of 57 |
| S35 sample jitter | 4 h | 24 h | 7.9 h (`ideal_228_hall2105`) | 3.0 | 4 of 57 |
| S02 setpoint step 19 → 23 | 5 h | 5 d | 39.9 h (`ideal_212_kitchen1973`) | 3.0 | 6 of 57 |
| S03 frost to comfort 12 → 21 | 12 h | 9 d | 128.3 h (`ideal_212_kitchen1973`) | 1.7 | 7 of 57 |
| S04 setpoint drop 22 → 19 | 5 h | 6 d | 62.8 h (`ideal_208_utility1939`) | 2.3 | 0 of 57 |
| S13 cold start 15 → 20 | 6 h | 5 d | 104.6 h (`ideal_145_bedroom1346`) | 1.1 | 1 of 57 |
| S16 vacation, return to 20 | 6 d | 18 d | 239.3 h after the return (`ideal_212_kitchen1973`) | 1.3 | 8 of 57 |
| S20 valve deadband, 20 → 21 | 3 h | 5 h | 3.2 h (`ideal_208_bedroom1936`) | 1.4 | 6 of 57 |
| S28 indirect-TRV step 19 → 21 | 4 h | 3 d | 66.1 h (`ideal_145_bedroom1346`) | 1.1 | 3 of 57 |
| S30 frost recovery 12 → 21 | 7 d 8 h | 21 d | 151.3 h after the return (`ideal_136_kitchen1294`) | 2.2 | 9 of 57 |
| S05 underfloor step | 8 h | 2 d | 4.7 h | 10.1 | — |
| S23 42 °C supply, 15 → 21 | 12 h | 6 d | 45.2 h | 3.2 | — |
| S27 step through a pipe delay | 4 h | 2 d | 2.2 h | 21.1 | — |
| S33 underfloor asymmetric | 16 h | 2 d | 2.7 h | 17.5 | — |

In S16 and S30 the time away before the return stays as designed: the
scored phase starts at the return.

Kept at their designed length:

* **No settling to score.** S07–S12, S15, S17–S19, S21, S22, S24, S29,
  S31, S32, S36 and S37–S40 open their scored phase with the room in the
  band; they score discomfort and overshoot only.
* **A schedule closes the settling window.** S06 (a second setpoint
  change 2 h after the first), S14 (setback, wake-up, setback) and S25
  (a demand-response event) follow a schedule on the clock; more hours
  would add time the schedule says nothing about. Settling there is
  censored when the setpoint next moves and scored only where the
  reference settles within half the window (§5): in 25 of the 52 split
  rooms in S06, in 23 in S14 and in 24 in S25.

### Deliberate omissions

The library intentionally does **not** model: multi-zone thermal coupling
between rooms, occupancy/presence schedules beyond the diurnal profile,
photovoltaic-driven setpoint shifts, HVAC topologies beyond
radiator + boiler / heat pump. These are plant-architecture extensions, not
missing controller coverage — appropriate follow-up work, called out so
the absence reads as a choice, not an oversight.

---

## §8 — Modelling basis (plant, sensor, actuator)

The physical models are deliberately simple — lumped-parameter, not CFD —
because the goal is *relative* controller comparison, not absolute
building simulation. The modelling choices and the references already
carried in the source:

### Plant (`plant.py`)

A lumped-RC thermal network, integrated with explicit Euler, stable
while a step `dt` keeps `dt · (1 + g · u) / τ_rad < 2` and free of
overshoot at ≤ 1. Every fitted room meets the bound of 1 at 60 s with
the valve open (largest 0.68, `test_rooms.py`), and so does the largest
radiator of the asymmetric multi-TRV layout, 1.25 × the room's gain
(0.84); the runner uses 30 s.

* **RC2** (room + radiator): heat flows radiator → room → outdoor.
* **RC3** (adds a wall mass): heat flows room → wall → outdoor, giving the
  room a slow "thermal coast" after the heater stops — closer to real
  buildings (Bacher & Madsen 2011; ISO 52016-1).
* **Pipe-transport delay**: an optional dead-time on the valve command
  models the boiler→radiator transport lag (≈ 30 s – 3 min).

The rooms are measured (see *Measured rooms* below): RC3 fits to real
radiator-heated rooms. Every scenario that does not pin a plant of its
own runs in each room of the set, and a controller's headline is its
mean over the 26 training rooms (*The rooms a matrix runs in* below).
Five named profiles stand for the fifths of the 56 rooms, from the
fastest to the slowest. The plants that pin one keep the median profile
(`PROFILE_MEASURED_P50`)
and assume the rest: underfloor heating (`PROFILE_UNDERFLOOR`: a 60 min,
45 °C emitter at 0.8 of the radiator's coupling), a 42 °C supply
(`PROFILE_BOILER_LIMITED`), a radiator sized for −15 °C (1.4× the
coupling, `PROFILE_COLD_CLIMATE`), a heat pump on a heating curve (3× the
coupling at a nominal 35 °C, `PROFILE_HEAT_PUMP_CURVE`) and a 120 s pipe
delay (`PROFILE_PIPE_DELAY`). The multi-TRV matrices split each room's
own radiator over three TRVs (*Rooms with several TRVs* in §3). The
named profiles keep the radiator side assumed before each room got its
own (τ_rad 15 min, heater gain
2.0, 65 °C flow, a linear valve unless the scenario names one).
`runner.MEASURED_ROOMS` names the measured rooms; reports mark every
other plant as assumed.

Every run starts from the steady state that holds its first setpoint,
the wall at rest with it, and lasts the scenario's wall-clock duration
in every room (§7, *Start and length of a run*).

### Measured rooms

The room and wall parameters come from the IDEAL Household Energy
Dataset: Pullinger, M. et al. (2021), *The IDEAL household energy
dataset, electricity, gas, contextual sensor data and survey data for
255 UK homes*, Scientific Data 8:146; data at Edinburgh DataShare,
doi:[10.7488/ds/2836](https://doi.org/10.7488/ds/2836), licensed
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The profiles
are derived from it; the data themselves are not part of this repository.

Method:

1. **Rooms.** Every room with a room temperature sensor and both radiator
   pipe probes (`*_room_temperature`, `*_tempprobe_radiator-input`,
   `*_tempprobe_radiator-output` from the `sensordata` archive). The
   radiator temperature is the mean of the flow and return pipe clamps.
   The outdoor temperature is the dataset's weather feed for the home's
   location (`weatherreading.csv.gz`, location from `metadata/home.csv`).
   Readings are in tenths of a degree; outdoor readings outside −30 to
   40 °C are discarded. All three are resampled to one minute, and gaps up
   to 10 min (room, radiator) and 3 h (outdoor) are interpolated.
2. **Windows.** November to March only, cut into consecutive 10-day
   windows: 7 days to fit, the following 3 days to test. A window needs
   more than 95 % of its minutes and a radiator that swings by more than
   15 K; inside the window, gaps up to 120 min are interpolated again, and
   the window still needs 95 % of its minutes afterwards.
3. **Fits.** The room node of `plant.py` driven by the measured radiator
   temperature, explicit Euler at one minute:
   RC2 `dT/dt = (c (T_rad − T) − (T − T_out)) / τ_r + q`, RC3
   `dT/dt = (c (T_rad − T) − r (T − T_w)) / τ_r + q`,
   `dT_w/dt = (r (T − T_w) − (T_w − T_out)) / τ_w`, with a constant gain
   `q` for everything else and the initial wall at a fitted fraction
   between outdoor and room. Least squares (`scipy.optimize.least_squares`)
   on log parameters within τ_r 3–5000 min, c and r 0.02–50, τ_w
   60–50 000 min, q ±0.05 K/min; three starts (τ_r 30, 120, 480 min for
   RC3), the first 12 h of each window left out of the residual.
4. **Result.** 420 windows in 110 rooms of 26 homes. RC3 predicts the
   three test days better than RC2 in 80 % of the windows (median test
   RMSE 0.75 K against 1.07 K).
5. **Filters.** Windows where τ_r, τ_w, r or c lies within 2 % of its
   upper bound are dropped (the lower bounds, `q` and the wall fraction
   are not tested); per room
   the median parameters are kept. A room stays when its steady-state gain
   from radiator to room, `G = c / (c + r / (1 + r))`, is at least 0.35 (a
   lower one cannot be held by its radiator in the simulator) and its
   median test RMSE is below 1 K: 56 rooms in 23 homes.
6. **Profiles.** For each room the two modes of the room-and-wall
   response to a step in radiator temperature: the fast and the slow time
   constant, the share of the final response reached after three fast
   time constants, and `G`. The rooms are split into fifths by `t50`, the
   time that step needs to move the room halfway. Each profile is the
   set of τ_r, c, r, τ_w that reproduces its fifth's median of all four
   (least squares on the four, three starts):

| profile | τ_r min | c | r | τ_w min | fast | slow | fast share | G | fifth's median t50 |
|---|---|---|---|---|---|---|---|---|---|
| `measured_p10` | 263.5 | 0.549 | 1.089 | 3166 | 155 min | 40 h | 0.64 | 0.51 | 379 min |
| `measured_p30` | 753.8 | 1.256 | 7.667 | 3439 | 72 min | 32 h | 0.25 | 0.59 | 776 min |
| `measured_p50` | 703.6 | 1.129 | 6.956 | 4378 | 77 min | 42 h | 0.26 | 0.56 | 1192 min |
| `measured_p70` | 1060.2 | 0.911 | 9.176 | 4528 | 88 min | 50 h | 0.19 | 0.50 | 1529 min |
| `measured_p90` | 1312.4 | 1.012 | 8.831 | 8760 | 119 min | 86 h | 0.20 | 0.53 | 2581 min |

`tests/test_measured_rooms.py` recomputes the modes, share and gain from
the parameters. The profiles' own `t50` (227, 970, 1186, 1668 and
2718 min) follows the same order; p10 responds faster than its fifth's
median because most of its response comes through the fast mode. For
scale: the RC2 room the scenarios were designed for needs 166 min, and
the synthetic rooms the benchmark used before ranged from 33 to 350 min,
faster than nine in ten of the measured rooms.

Limits:

* **Scottish homes.** All homes are in and around Edinburgh: one climate
  and one regional building stock.
* **Pipe clamps, not the radiator surface.** The input is the mean of the
  flow and return pipe temperatures, which leads the radiator surface and
  stands in for it.
* **No occupancy or sun.** People, cooking and sun enter only through the
  constant `q` and the residual; a room with large gains fits a slower,
  weaker radiator than it has.
* **Radiator side from the clamps, valve drawn.** The dataset has no
  valve position or heat flow; the fitted rooms take their flow
  temperature, heater gain and τ_rad from their own pipe clamps, and
  their valve characteristic is drawn (*Radiators* below). The named
  profiles keep an assumed radiator.

The fit scripts are not part of this repository: they need pandas, numba
and SciPy, which the project does not depend on. The steps above are
complete enough to repeat them.

### Radiators

The room fit gives the coupling `c` from the radiator's clamp
temperature to the room, but not the radiator behind it: how hot its
water is, how much of that heat it passes on at full flow, how fast it
follows, how the valve meters it. The same clamps measure the first
three; the valve is drawn. Each fitted room gets its own radiator from
the November-to-March data of its own clamps, resampled to one minute as
in step 1 (`rooms.RadiatorClamps` lists the measured values,
`rooms.py` derives the plant from them, `test_rooms.py` holds the
derivation):

* **Flow temperature** (`T_water`): the 95th percentile of the flow
  pipe clamp over the minutes it is more than 20 K above the room, the
  water the boiler delivers to that radiator at its hottest. Over the 56
  rooms: 40.6–72.3 °C, median 58.2 °C, the middle half 51.4–66.1 °C
  (quartiles by linear interpolation). The
  65 °C assumed before is the 71st percentile; one room in four runs at
  51.4 °C or less, as a condensing boiler on a low setting does. A surface
  clamp reads the pipe, not the water, and reads low by its contact
  resistance; the value is not corrected for that.
* **Share kept at full flow** (`gain_heater`): at full flow the plant's
  radiator settles at `k = g / (1 + g)` of the way from the room to the
  flow, and a radiator's mean temperature, the mean of its flow and
  return, sits half the flow-return spread below the flow:
  `k = 1 − spread / (2 (T_flow − T_room))`. The spread is the median over
  the minutes the supply is within 5 K of its flow temperature and
  steady (flow and return clamps each differ by less than 1 K from
  their value 10 min earlier, `|x(t) − x(t − 10 min)| < 1 K`; not a
  10-minute plateau, which would give `ideal_169_hall1550` a spread of
  21.2 K instead of 16.8 K),
  less the two clamps' median difference when both have sat within 3 K
  of the room for three hours (their offset; median 0.0 K, standard
  deviation 0.6 K over the rooms). A thermostatic valve that throttles
  in those minutes lowers `k`, so the measured share is, if anything,
  below the one at full flow. Measured `k` spans 0.63–1.03, median 0.90
  (spread median 8.4 K at a median 35.7 K supply excess). Above
  `k = 0.95` (`rooms.MAX_FULL_FLOW_SHARE`) the spread is below about
  3.5 K, where a 1 K clamp error moves `g` by more than half, and three
  rooms measure `k ≥ 1`, which no radiator reaches; all three have a
  negative spread (−0.5, −0.9 and −2.0 K, the return warmer than the
  flow), two of them beyond the 0.6 K offset spread, which points to
  swapped or faulty clamps rather than a strong radiator. The clamps measure no share in
  these 10 rooms, and they take the median of the 46 that do,
  `k = 0.883` (`rooms.MEDIAN_FULL_FLOW_SHARE`), as rooms without enough
  cool-downs take the median time constant below. The gains are
  1.7–17.1, median 7.5; the 2.0 assumed before corresponds to `k = 0.67`,
  a spread of two thirds of the supply excess, which only the three rooms
  with the widest spreads reach. A gain this large makes the heat strongly
  concave in the flow: at `g = 7.5` a tenth of full flow gives 49 % of
  full-flow heat, the classic radiator characteristic a linear valve
  hands the controller unchanged.
* **Time constant** (`tau_rad_min`): with the flow stopped the plant's
  radiator falls to the room with τ_rad. A cool-down is a fall of the
  flow clamp by more than 8 K within 15 min from within 8 K of the flow
  temperature; the time constant is the log-linear slope of the clamps'
  mean excess over the room from 10 to 70 min after it starts, where
  that excess stays above 2 K, starts above 10 K and does not rise: no
  minute rises by more than 0.05 K, half the clamps' 0.1 K resolution
  (`rooms.COOL_DOWN_RISE_TOLERANCE_K_PER_MIN`), so a radiator that
  reheats during the decay does not pass for a slow one. Rooms with at
  least five cool-downs (`rooms.MIN_COOL_DOWNS`; 34 of 56) take their
  median, 22.3–51.8 min, median 28.5 min; the other 22 take that
  median. The pipe clamps cool faster than the radiator body, and the
  room fit took the same clamps as the radiator temperature, so this is
  the time constant of the temperature `c` multiplies, not of the
  radiator's surface. Every room steps monotonically at a 60 s step
  with the valve open (`dt (1 + g) / τ_rad ≤ 1`).
* **Valve characteristic** (drawn): nothing in the data shows how a
  smart TRV's commanded percentage maps to flow. EN 215 tests a
  thermostatic valve's characteristic curve but prescribes no shape, and
  the stroke a smart head maps its percentage onto differs by maker. Half
  the 56 rooms get a linear valve and half an equal-percentage one with
  exponent 3 (*Actuator* below), shuffled with a fixed seed
  (`rooms.VALVE_SEED`); the two are the ends the actuator model supports,
  from a valve that adds a radiator's concavity to one that cancels most
  of it. The draw is committed in the table. A scenario that names its
  own valve (S19, S20, S31) runs that valve in every room.

**Headroom.** A radiator's headroom is its full-flow heat over the heat
the room loses at 21 °C against −5 °C outdoor, the coldest steady state
of the scenarios that run in every room, the wall at rest
(`rooms.headroom`). It follows from the fitted room and the measured
radiator alone: `c · k · (T_flow − 21) / (r / (1 + r) · 26)`. Over the
52 split rooms it spans 0.54–5.3, median 1.41, the middle half
1.09–2.09; nine rooms are below 1 and cannot hold 21 °C at −5 °C with
the valve open, three of them not at 5 °C either. Under the radiator
assumed before the median was 1.27 and the rooms ranked much the same
(Spearman 0.83), so the measured radiators do not
change how hard the population is on average; they change which rooms
are hard, and keep the hard ones in.

### The rooms a matrix runs in

The five profiles above are named rooms: `measured_p50` carries the
pinned plants of §7 G, and `--plant` and `--rooms quintiles` run them.
The ranking comes from the fitted rooms themselves, listed in `rooms.py`
with their parameters, `t50`, radiator clamps, valve and side of the
split (the parameters, not the data; attribution as above). Each runs
the radiator its clamps measured (*Radiators* above).

**Excluded rooms.** Four of the 56 are left out because their fit ends
on a lower bound of the fit (`rooms.FIT_BOUNDS`, step 3 above): the wall
coupling `r` at 0.02 in all four, the radiator coupling `c` too in
`ideal_168_bedroom1538`. The window filter of step 5 tests only the
upper bounds, so these passed it. A parameter on its bound is not the
room's value but the edge of the search, and the room it describes
loses 2 % of its indoor-outdoor difference through the wall: a
physically meaningless room, with a headroom of 22 in
`ideal_73_bathroom787`. They stay in the table, marked `EXCLUDED`, and
`test_rooms.py` holds that a room is excluded exactly when its fit sits
on a bound.

No room is left out for its radiator. A room whose radiator cannot hold
some scenario's setpoint saturates every controller there, the
reference included, and the reference is a bound in that room as in any
other: a candidate is scored by how close it comes to the best that
radiator allows, not by whether it holds the setpoint. Those rooms are
the hard cases a controller meets in homes, and dropping them would
leave a population of rooms that are easy to hold. Where such a room
never settles, settling is not scored (§5).

The other 52 rooms are in 23 homes.

**Training and holdout rooms.** The 52 are split into 26 training and
26 holdout rooms by home, so no home has rooms on both sides: rooms of
one home share a building, a boiler and a household, and a split that
put them on both sides would let the holdout rooms repeat what the
training rooms already showed. The split is stratified by `t50` and by
headroom: each fifth of the 52 by `t50` (11, 10, 11, 10 and 10 rooms)
and each third by headroom (18, 17 and 17) has as many rooms on each
side as its size allows, and each side has rooms whose radiator cannot
hold 21 °C at −5 °C. Of the 2^23 assignments of the homes, 260 do this;
the split is the one whose sides have the smallest sum of the median
`t50` difference and the median headroom difference, each relative to
the median of the 52, then the closest mean `t50`, and of the two mirror
images the one with home 61 training. The rule ran on the radiators as
first derived, with a looser cool-down test and `k` capped at 0.95; with
the radiators above, ten rooms take the median `k` and twelve change
their time constant, and the strata still split as the rule requires
(`test_rooms.py`), so the split is kept: drawing it again would move
rooms that have been training rooms to the holdout side. The sides'
median `t50` differ by 124.5 min, their mean by 2.2 min, their median
headroom by 0.038; the training rooms hold four rooms below a headroom
of 1, the holdout rooms five. The training rooms come from 12 homes, the holdout rooms from 11;
14 training and 12 holdout rooms have the equal-percentage valve. The
rule was applied to the rooms and radiators alone, before any controller
ran in them. The split is committed, never drawn again.

The training rooms rank the controllers by default (`--rooms train`,
also for the service runs), and a change to a controller may be tuned
against them. The holdout rooms (`--rooms holdout`) only confirm a change
that was decided on the training rooms after this split; they are never
tuned against. A change that was tried on them, failed and was adjusted
until it passed has been tuned against them, and they no longer say
whether it generalises.

**Rooms an earlier split trained on.** Before this split 36 rooms ran,
18 training and 18 holdout rooms, and 20 were excluded. Nine of today's
holdout rooms were training rooms then (`rooms.TRAINED_BEFORE_THE_SPLIT`:
`ideal_136_bathroom1292`, `ideal_146_kitchen1355`,
`ideal_169_bathroom1548`, `ideal_169_hall1550`, `ideal_208_bedroom1937`,
`ideal_208_utility1939`, `ideal_73_bedroom784`, `ideal_73_bedroom786`,
`ideal_73_hall782`). A change decided before this split may have been
tuned against them, so the full holdout set does not confirm it. Of the 260
assignments the stratification allows, none keeps all ten homes of the
earlier training rooms on the training side, so no split under the rule
avoids this. Their homes hold two more holdout rooms,
`ideal_136_kitchen1294` and `ideal_208_bedroom1936`, which share a
building, a boiler and a household with rooms an earlier split trained
on, for the reason the split goes by home. `--rooms holdout-clean` runs
the 15 holdout rooms of the homes no split has trained on, on the holdout
rooms' realisations, and confirms such a change; the 11 others confirm
only changes decided after this split. The regression gate runs five training rooms
(`--rooms gate`), in each fifth the training room nearest that fifth's
median training `t50`, so its floors never hold a change to a holdout
room.

**Only rooms rank.** A matrix over a room set runs the 29 scenarios that
run in every room in each of its rooms; the headline, its intervals and
its verdicts come from them alone. The nine scenarios that pin a plant
of their own (S05, S23, S27, S29, S33, S37–S40: underfloor heating, a
low-temperature supply, a pipe delay, a heat pump, a cold-climate
radiator) run once per realisation, on that plant, in a table of their
own that ranks nothing (`OWN_PLANTS`). Their plants are assumed, and
they would be the same cells in the training and the holdout matrix:
counted in the headline, a quarter of its weight would never differ
between the two, and a gain tuned on them would pass the holdout
unchanged. Their own table runs each room set's realisations, so its
holdout version still draws other noise and other weather.

### Sensor (`sensor.py`)

Two time-domain effects plus fault injection:

* **Thermal lag** — a first-order filter (time constant 30 s – 3 min): the
  sensor body has its own thermal mass and approaches the air temperature
  gradually. This is the dominant physical lag in residential sensors.
* **Sampling, resolution, reporting** — sensors only emit every
  `sample_interval_s` (1–5 min for Zigbee), on a `resolution_K` grid,
  and only when the value moved `report_threshold_K` since the last
  report or `heartbeat_s` has passed. An optional EMA (`ema_alpha`)
  models a sensor that smooths its own samples.
* **Default** — `REALISTIC_SENSOR_PARAMS`: 60 s, 90 s lag, 0.02 K noise,
  0.1 K resolution and threshold. The noise lies between the high- and
  medium-repeatability modes of a Sensirion SHT3x (3σ = 0.04 / 0.08 K);
  room-air turbulence (0.2–1.2 Hz in a DTU field study of 19 rooms) is
  filtered out by the sensor body. The README tabulates how the scores
  move with noise and reporting threshold.
* **TRV sensor** — `T_room + f·(T_rad − T_room)` with `f = 0.1`,
  reported in 0.1 K steps; the TRV's own regulation uses the unrounded
  value.
* **Faults** — noise, bias, drift, dropout, sample jitter (the §7-E
  family), all deterministic from the per-scenario seed.

### Actuator (`actuator.py`)

The commanded valve-% is mapped to delivered flow through one of four
profiles. `EQUAL_PERCENTAGE` (`flow = (pct/100)^α`, α ≈ 3) is the most
realistic for typical TRV hardware — a given fractional change in valve
position produces the same fractional change in flow, giving the
controller a roughly constant loop gain (Karlsson 1980). `LINEAR` is the
simple reference default. Deadband, hysteresis (stiction), and
quantisation model real valve imperfections (the §7-F family). The
position the actuator holds after them is recorded at every step
(`TimeSeries.held_valve_percent_per_trv`), and its changes are the motor
starts (§5).

A TRV that regulates itself, behind an offset (`adapters/passive_modes.py`)
or behind a setpoint (`adapters/indirect_trv.py`), computes the opening it
wants from its own P-loop, and that opening moves with every change of
its reading. Its motor follows it only once it lies
`MOTOR_DEADBAND_PERCENT` = 5 % of the stroke away (`adapters/trv_motor.py`);
a close and a full opening are driven at once. Without that deadband the
continuous output of the simulated loop changes its whole percent many
times an hour: counted as whole-percent changes, `default` made 97 valve
moves a day and the indirect rows 340–440 (mean over the training
rooms), which no battery TRV makes. The value is one for every TRV
family, derived, not measured: the families' P gains are 15–30 % per
kelvin and their sensors resolve 0.1 K, so one digit of the reading
moves the wanted opening by 1.5–3 %. A firmware that started its motor
for each digit would run it on the flicker of the last digit; waiting
for about two digits at the stiffest gain, 5 %, keeps it still until
the room has moved, and at the start cost of §6 (2 % of travel per
start) keeps a start's overhead below half of the move it makes. It is
an estimate of firmware nobody has documented; §6 gives the scores at 2
and 10 %.

---

## §9 — Interpreting a result

Read the matrix top-down with three anchors (full tables in
[`README.md`](README.md#how-to-read-the-results)):

* **1.0** — as good as the reference in that dimension. In comfort the
  reference is a clairvoyant bound (§3): no controller reaches 1.0 where
  the comfort components trade off or foresight helps, the reference's
  own run without foresight (`ideal_oracle` in the matrix) included,
  which scores 1.0 in actuator and energy by construction.
* **BangBang** — the noise floor. A naive on/off controller; anything
  near it has a real problem.
* **Production controllers** — the realistic band between the two. The
  [README results](README.md#results) give the current values.

Then read *across* the dimension columns, not just `overall`:

* High comfort + low actuator → the controller tracks by thrashing the
  valve (good room temperature, bad battery life).
* High mean + high σ on a dimension → fragile on a subset of scenarios
  (a resilience signal, §4); use `--per-scenario` to find which.
* The ranking flips between profiles → the controllers trade comfort
  against wear/energy differently; pick the profile that matches the
  deployment.

### Is a difference real?

A matrix mean is one draw: other homes would give other rooms, another
library other events, and another seed other noise. Under the score
matrix the runner prints each controller's overall mean with a 95 %
interval and compares each controller with the one ranked next below it
(`bootstrap.py`). The interval comes from a bootstrap that resamples the
homes and the scenarios with replacement, independently, 4000 times;
a drawn home brings all its rooms, because rooms of one home share a
building, a heating system and a household and are no independent
draws: the 26 training rooms come from 12 homes, up to four from one,
the 26 holdout rooms from 11, five of them from one.
Each cell is the mean over its noise seeds, so the seeds sit inside the
cells. Resampling both axes of a crossed grid errs wide (Owen 2007), so
an interval is, if anything, too long.

Two controllers are compared on the same draws: the difference of their
means is taken draw by draw, so what both share, a hard room or a hard
scenario, cancels out of it. The verdict is `better` when the whole
interval of the difference lies above zero, `worse` when it lies below,
and `not distinguishable` otherwise. `--compare A B` prints it for any
pair, in the overall score and in each dimension, on the same draws. The
draws come from a fixed seed, so a report repeats to the digit.

A verdict says whether a difference survives other rooms and other
scenarios like these ones. It does not say the difference matters: a
gain of 0.002 can be `better` when every room shows it.

---

## §10 — What not to conclude

* **It is a simulation.** The room is a 2–3 state RC model; real buildings
  have distributed mass, infiltration, and multi-zone coupling. Trust the
  *relative ranking* far more than the absolute scores.
* **The reference cheats.** It knows the simulator's plant, its full
  state and, in comfort, the scenario's whole future: a definition of
  "achievable with perfect knowledge and foresight", not a deployable
  controller. In comfort it is a bound, within the tolerances of §3; the
  distance to it includes what foresight buys, which no controller
  without a forecast can close.
* **Scoring is opinionated.** A controller can win `balanced` and lose
  `longevity_first`. There is no profile-free "best".
* **Energy scores over-heating only.** Heat below the reference's earns no
  extra credit: a missed setpoint is charged once, in comfort, and a
  saving under sun goes unrewarded. A controller that leaves the room
  cold scores 1.0 in energy, as one that follows the setpoint exactly
  does, and ranks on comfort and valve travel. If you would trade comfort
  for savings, read the columns separately.
* **A tuned controller has seen the training rooms.** Its lead there
  includes what it learned of those rooms. Only the holdout rooms, run
  once the change is decided, say whether the lead carries over (§8).
* **The scenarios on their own plants rank nothing.** Their plants are
  assumed (§8); their table says how a controller copes with underfloor
  heating, a heat pump or a pipe delay, not where it ranks.
* **Not a deployment validation.** The benchmark spots regressions,
  compares controllers on equal footing, and localises a weakness to a
  dimension. Confirming real-world quality still needs hardware field
  testing.
