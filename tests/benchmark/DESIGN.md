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
holdout rooms 1000 onwards (`runner.REALISATION_BASE`), so a holdout run
never replays the noise, windows or weather a training run has seen.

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
every 30 min. It holds the band and the overshoot at the end of every
block and at every simulator step of its first 90 min, the half hour it
runs and the hour after it in which the heat it leaves in the radiator
still reaches the room: a plan that saw the room only at block ends
could heat into a window it would not see open between two of them. It
keeps 0.005 K inside the band, so a state it plans on the band's edge
does not fall outside it by a rounding error. The valve
fraction that delivers the planned heat follows from the radiator's
temperature at each step, and the actuator's curve turns it into a
command, so non-linear valves, deadbands and hysteresis cost the
reference no more than their physics does. While a window is open or the
heat source pauses, the radiator takes no heat from it, as from every
candidate.

Three of the runs are clairvoyant: they know the scenario's whole future
(setpoint, outdoor temperature, sun, windows, heat-source pauses, flow
temperature). Each minimises one comfort component of the scored phase
first and discomfort second, because no single controller is best in
all three. Against the 5-minute window of S09 in the fastest training
room (`ideal_169_hall1550`), the run that minimises discomfort heats the
room 1.4 K above the setpoint before the window opens, which is an
overshoot; the run that minimises overshoot heats nothing ahead and pays
five times the discomfort (1.11 against 0.22 K·h).

| run | minimises first |
|---|---|
| `ideal_oracle:discomfort` | the deviation beyond the comfort band over the scored phase |
| `ideal_oracle:overshoot` | the largest excess over the setpoint in the scored phase |
| `ideal_oracle:settling` | the time until the room enters the band to stay before the setpoint next moves: inside that window being outside the band weighs a thousand times discomfort, doubling by the window's end; after it, comfort only breaks ties |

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
warm for the return and delivers 642 K of heat on average over the
training rooms, where the run without foresight, which keeps the
vacation setpoint, delivers 613 K. Their valve travel and heat measure
that strategy, not what following the scenario takes. The fourth run, `ideal_oracle`
(`tracking`), knows the plant as the others do but not the future: it
plans as if every input stayed at its present value, plans again as soon
as one moves (the outdoor temperature by 0.5 K, the sun by a twentieth),
and holds the room where the sensor reads the setpoint, as a controller
must that cannot see the sensor's calibration error. Its valve travel
and its heat are the actuator and energy yardsticks: what a controller
that knows the room needs to move and spend to follow the scenario as it
comes. It scores 1.0 on both by construction, except where it moves the
valve more than the actuator ceiling of §6. Its comfort is that of
the best controller without foresight, and it is no bound: over the
training matrix of the acceptance check below, candidates beat its
discomfort beyond the tolerance in 494 runs, its overshoot in 1028 and
its settling in 470.

### The acceptance check

The plan's blocks leave the reference a little short of the true
optimum, so a candidate counts as beating it only beyond a tolerance
(`scoring.beaten_components`): 0.005 K of discomfort averaged over the
scored phase, 0.05 K of overshoot, 2 min of settling. The reference is
accepted when no candidate beats it in any component beyond those
tolerances. `test_reference_bound.py` checks that on six short
scenarios, S21 among them, with seven controllers in the fastest and the
slowest named room, the ceiling check of `test_regression_gate.py` on
every gate run.

Over the default matrix, the 18 training rooms, the 29 scenarios that
run in every room and all 34 controllers besides the reference (17 748
runs), and over the
same matrix in the holdout rooms, no candidate beats the reference in
any component beyond its tolerance. Within it, candidates come out
ahead on overshoot in 535 training and 566 holdout runs, by at most
0.030 and 0.044 K: `default`, linear P and `no_calibration` in S21,
which leave the room below the setpoint and do not overshoot at all,
and the TPI wrappers in S31's 0.2 K setpoint moves. On discomfort three
training runs are ahead, by less than 0.001 K; on settling none.

The constraints at every step of the first 90 min are what makes S21
pass. A plan that saw the room only at block ends drives the valve open
in S21 into a window that opens between two block ends, and its
overshoot run peaks 0.12 K above the setpoint, unseen; candidates that
stay cold would beat it there by up to 0.2 K.

The run without foresight is no bound: candidates beat its discomfort
beyond the tolerance in 1952 runs of the training matrix, its overshoot
in 2936 and its settling in 400. A feedback oracle that inverts the
plant's steady state and feeds back proportionally on the true room
(`SteadyStateOracleAdapter`, the reference of the multi-TRV matrices) is
beaten in the training matrix by `mpc_v2`, `mpc_v2+prior480`, `tpi`,
`pid`, `mpc`, `heating_power`, `bangbang`, linear P, `default`,
`aggressive` and `no_calibration` (5742 runs) 2037 times on discomfort, by up to 0.60 K on average over the
scored phase, 766 times on overshoot, by up to 2.9 K, and 554 times on
settling, by up to 36 h.

### What a bound costs

A 1.0 in comfort means "as good as the best a controller of this plant
can do in that component", which no controller reaches in a scenario
whose components trade off — the reference's own runs included. Where
foresight helps, the gap between the bound and any controller without
it is large and much the same for all of them. The reference settles
the small steps of S01 and S35 within minutes by heating ahead of them,
so candidates reach the settling component's failure in 60 and 63 % of
their runs there. In S16 and S30 it has the room warm when the occupants
return: every candidate run of S16 and 92 % of S30 reach the settling
failure, and discomfort saturates too, for every candidate in six of
the 18 training rooms in S16 and in four in S30. That lowers every
candidate's comfort score in those scenarios and leaves less of the
scale to tell them apart there. Over all settling scenarios, 53 % of
the candidate runs saturate settling, mostly because the room is
outside the band when the setpoint next moves or the run ends: 96 % of
`default`'s runs and all of `no_calibration`'s never settle, 44 % of
TPI's, 25 % of PID's, 18 % of MPC v2's and 11 % on its fixed prior.

The multi-TRV matrices keep the steady-state oracle on an equivalent
single radiator: the reference reads a single-TRV plant only. Service
runs score each day against the same four runs over the whole service;
the clairvoyant runs bound the service as a whole and each day only as
far as the day is what their plan works for.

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
   indirectly in the cold-start and restart scenarios (§7-H). The
   `mpc_v2` row learns within a run what production learns: the
   heat-loss rate, the re-identified plant and one controller state per
   target bucket. A scenario lasts 2 h to 21 days, the same in every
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
  band a user does not notice. Unlike settling, which is a single
  instant, and the peak overshoot, it charges an oscillation that starts
  after settling and an offset that never closes, for as long as they
  last. `transient_duration_h` records the length of the scored phase.
* **max_overshoot_K / max_undershoot_K** — peak excursion past the
  setpoint, measured only after `transient_start_s` (so the initial rise
  isn't counted as overshoot). Captures the worst-case the user feels.
* **settling_time_min** — minutes from the start of the scored phase
  until the room enters the band `|T − setpoint| < 0.2 K` for the last
  time before the setpoint next moves or the run ends: from then on it
  stays in the band to the end of that settling window
  (`settling_window_min`). A room that holds the band for a while and
  leaves it again has not settled, so the band cannot be held briefly
  for the score and left afterwards. Returns ∞ if the room is outside
  the band when the window ends — a deliberate resilience signal, not a
  number to average away. Scoring takes such a run as settling at the
  end of its window (§6). Only a scenario whose scored phase opens with
  the setpoint moving away from the temperature the room has been held
  at, by more than the band, scores settling (`scenarios.scores_settling`):
  a step at the start of the scored phase, or the cold start of S13. In
  the others the room starts in the band, and the time until it enters
  the band for good would measure only when the last disturbance has
  passed, which discomfort already counts.
* **held_offset_K** — how far the controller's day of holding (§7) left
  the room from the setpoint, the offset of its own equilibrium after a
  day. The run itself starts every controller on the held room, so this
  is reported, not scored.
* **steady_state_error_K** — mean absolute error over the final 30 min;
  the offset a user would read on the thermostat once things calm down.
  Reported as a diagnostic: discomfort already contains it.
* **rmse_tracking_K** — RMS error across the whole transient;
  complements settling (which is a single instant) with an integral view.

### Actuator longevity

* **total_valve_travel_percent** = Σ|Δu| over the run, scored per 24 h
  of the run (`run_duration_h`). This — not cycle count
  — is the headline wear/battery proxy. A precise controller (the
  reference included) makes *many small* moves; counting "cycles" would punish it
  for being smooth. Summed absolute travel is the honest measure: every
  millimetre of motor movement costs the same battery regardless of
  whether it reverses direction.
* **valve_cycle_count** — direction reversals (with a 0.5 % deadband to
  ignore micro-noise). Reported as diagnostics, *not* scored.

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
  extra. Settling fails at four times the larger of the oracle's
  settling and 30 min (`SETTLING_FLOOR_MIN`) beyond the oracle's: against
  an oracle that settles slower than half an hour that is five times its
  time, as a ratio; against one that settles at once, because it heated
  ahead of the step, every minute a candidate needs still costs, up to
  two hours, so the component keeps a slope there instead of a step at
  the first few minutes. A run that never settles counts as settling at
  the end of its settling window, the least the run shows: its settling
  penalty is never below that of a run that settles just in time.
  Without an oracle settling, settling scores nothing. In a scenario
  that scores no settling (§5) discomfort and overshoot share the comfort
  score 2 : 1. Discomfort carries half the weight because it is the only
  component that sees the whole run.
  Between 0.25 and 1 K the threshold keeps the order of `mpc_v2+prior480`,
  `pid` and of `mpc_v2` and `tpi` behind them (balanced, mean over the
  training rooms; the 0.5 K scores are the training column of the
  [README results](README.md#results)):

  | threshold | `mpc_v2+prior480` | `pid` | `mpc_v2` | `tpi` | `no_calibration` | `default` | `mpc` | `heating_power` | `bangbang` |
  |---|---|---|---|---|---|---|---|---|---|
  | 0.25 K | 0.766 | 0.725 | 0.635 | 0.630 | 0.649 | 0.605 | 0.546 | 0.564 | 0.442 |
  | 1 K | 0.826 | 0.792 | 0.703 | 0.718 | 0.708 | 0.714 | 0.625 | 0.668 | 0.551 |

  It moves the controllers that leave the room cold: at 0.25 K
  `no_calibration` ranks above TPI and MPC v2, at 1 K `default` above
  `no_calibration`; MPC v2 and TPI, level at 0.5 K, swap places.
* **Actuator** = 1 − excess travel per day / (4 × max(yardstick,
  200 %)), the yardstick being the oracle's travel per day, at most
  1000 % (`ACTUATOR_CEILING_PCT_PER_DAY`). Travel is Σ|Δu| over the run
  divided by the run's length in days, for the candidate and the oracle
  alike, so a run's length does not change the score of the same daily
  behaviour. Failure at 5× the oracle's travel per day. When the oracle
  barely moves, the floor of 200 % a day takes its place, so 800 % a day
  scores 0 against an idle oracle and the score does not jump as the
  oracle's travel nears zero. The ceiling keeps a busy oracle from making
  travel free: the run without foresight plans again at every window and
  setpoint change, and in S21 and S36 it moves the valve several
  thousand percent a day, against which a candidate could move it as
  much again without losing a point.

  The floor is about what the oracle moves the valve on an ordinary day
  of use: on a `setback_sine` service day (two setpoint changes and a
  daily outdoor swing) its median travel is 200–221 % a day across the
  training rooms, on a `winter_weather` day 400–598 %. Within the
  scenario library the oracle moves much less per day in most runs,
  because a scenario is one event followed by a long settled tail: a
  median of 48 % a day, about 1000 % at the 90th percentile and 9200 %
  at the 99th. The ceiling sits at that 90th percentile; it binds in 57
  of the 522 training cells, all in S21, S36, S31, S25 and S20.
  A fixed floor per run would make the score depend on the run's length:
  a run ten times as long would keep the same floor over ten times the
  valve travel. The ranking depends on the floor and, less, on the
  ceiling (balanced, mean over the training rooms; the 200 % and
  1000 % scores are the training column of the
  [README results](README.md#results)):

  | floor / ceiling % a day | `mpc_v2+prior480` | `pid` | `mpc_v2` | `tpi` | `no_calibration` | `mpc` | `heating_power` | `bangbang` |
  |---|---|---|---|---|---|---|---|---|
  | floor 100 | 0.762 | 0.748 | 0.651 | 0.636 | 0.663 | 0.587 | 0.602 | 0.507 |
  | floor 300 | 0.823 | 0.774 | 0.692 | 0.722 | 0.670 | 0.604 | 0.655 | 0.513 |
  | floor 500 | 0.844 | 0.787 | 0.718 | 0.763 | 0.671 | 0.637 | 0.714 | 0.535 |
  | ceiling 500 | 0.790 | 0.756 | 0.661 | 0.669 | 0.662 | 0.577 | 0.608 | 0.492 |
  | no ceiling | 0.813 | 0.776 | 0.688 | 0.688 | 0.673 | 0.605 | 0.631 | 0.521 |

  TPI moves the valve 509–864 % a day in half its runs (interquartile
  range), around where a 200 % floor reaches 0, so it moves most with
  the floor: below `no_calibration` at 100 %, ahead of MPC v2 at 300 %
  and 500 %. MPC v1 and `bangbang` exceed 800 % a day in 89 and 95 % of
  their runs. The ceiling lowers every candidate
  by about 0.01, the same for all; without it valve travel would be free
  in S21 and S36.

  **Run length elsewhere.** The other dimensions were checked for the same
  effect. Discomfort is already a mean over the scored phase (K beyond the
  band per hour, over at least 4 h), overshoot is a peak, settling an
  excess over the oracle's settling in the same run, and energy a ratio to
  the oracle's heat over the same run; none carries a fixed amount per
  run. The energy floor (0.1 K of heat) is absolute, but it only applies
  when the oracle delivered less, which in the training rooms never
  happens: its lowest heat in a run is 0.19 K. Settling counts a run that never settles as
  settling at the end of its window, so a longer run does not raise its
  penalty beyond what the run shows. A long scenario does dilute its event, in
  comfort, actuator and energy alike: the scored phase grows, the event
  does not. Every room runs a scenario for the same time, so the
  dilution weighs a scenario against the others, never one room
  against another.
* **Energy** = 1 − max(ratio − 1, 0) on delivered heat. Failure at 2× the
  oracle's heat. When the oracle's heat is below a small floor (the
  scenario barely heated), the candidate's absolute excess over the
  oracle is scored against that floor, so a grossly over-heating
  controller cannot escape via the edge case.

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
scenario that runs in every room is checked in each named measured room
and each fitted room of the split.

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
cannot hold its first setpoint starts where the fully open valve leaves
the room; no scenario in the library reaches that, a service run on an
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
median 0.55 K below, `no_calibration` 1.4 K, `heating_power` 0.24 K, and
BangBang 0.14 K above, while PID and MPC v2 on the fixed prior end within
0.13 K (training rooms, all scenarios that start held; each run records
its `held_offset_K`). The scenario still starts every controller on the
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
mean overall score in the training rooms falls by 0.162 to 0.603
(actuator by 0.45 to 0.21). Over the first hour of holding 21 °C against
5 °C outdoor with the default sensor, started fresh with the holding
valve, the PID keeps the room within 0.03 K in every training room, TPI
within 0.02–0.24 K, `heating_power` within 0.08–0.43 K and MPC v2
within 0.04–0.52 K. On the fixed prior MPC v2 moves its valve at least
1.4 times as fast in its first six hours as on its second day in the
same room, which the day of holding keeps out of the score. The
reference's run without foresight keeps the held room within 0.05 K for
the first hour of every scenario that starts held, non-linear valves
included (`test_wall_clock_scenarios.py`).

**Long enough to settle.** A scenario that scores settling (§5) and
whose settling window runs to its end lasts until the reference's run
without foresight has settled in every named measured room and every
room of the split (on its own plant where it pins one), with a settling
window at least twice its longest settling time. The length is the same
in every room; scores are per hour or per day of the run, so the length
weighs a scenario's event against the other scenarios, not one room
against another. `test_wall_clock_scenarios.py` holds every such
scenario to the rule, in the named rooms and in the split room where
that run settles slowest (found by a sweep of all 36).

The lengths were set against a slower oracle, a steady-state inversion
with proportional feedback, so most of them hold the rule several times
over. The settling column is the run without foresight's longest
settling over the 41 rooms (and the room it is in), on the run's own
plant where it pins one:

| scenario | designed | runs | longest settling | settling window ÷ settling |
|---|---|---|---|---|
| S01 setpoint step 20 → 21 | 3 h | 24 h | 2.1 h (`ideal_208_bedroom1937`) | 11.3 |
| S35 sample jitter | 4 h | 24 h | 2.1 h (`ideal_208_bedroom1937`) | 11.3 |
| S02 setpoint step 19 → 23 | 5 h | 5 d | 31.5 h (`ideal_227_bedroom2100`) | 3.8 |
| S03 frost to comfort 12 → 21 | 12 h | 9 d | 106.7 h (`ideal_227_bedroom2100`) | 2.0 |
| S04 setpoint drop 22 → 19 | 5 h | 6 d | 62.4 h (`ideal_208_utility1939`) | 2.3 |
| S13 cold start 15 → 20 | 6 h | 5 d | 24.9 h (`ideal_227_bedroom2100`) | 4.8 |
| S16 vacation, return to 20 | 6 d | 18 d | 146.3 h after the return (`ideal_227_bedroom2100`) | 2.1 |
| S20 valve deadband, 20 → 21 | 3 h | 5 h | 2.1 h (`ideal_208_bedroom1937`) | 2.2 |
| S28 indirect-TRV step 19 → 21 | 4 h | 3 d | 7.1 h (`ideal_105_bedroom1115`) | 10.0 |
| S30 frost recovery 12 → 21 | 7 d 8 h | 21 d | 158.0 h after the return (`ideal_227_bedroom2100`) | 2.1 |
| S05 underfloor step | 8 h | 2 d | 4.7 h | 10.1 |
| S23 42 °C supply, 15 → 21 | 12 h | 6 d | 45.2 h | 3.2 |
| S27 step through a pipe delay | 4 h | 2 d | 2.2 h | 21.2 |
| S33 underfloor asymmetric | 16 h | 2 d | 2.7 h | 17.6 |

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
  censored when the setpoint next moves: the run without foresight
  settles from 0.6 h into S06's 2 h window and not at all in 20 of the
  41 rooms, from 1.0 h into S14's 9.5 h and not at all in 14, and from
  0.7 h into S25's 2 h and not at all in 24.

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

A lumped-RC thermal network, integrated with explicit Euler (stable for
`tau_rad ≥ 5 min` and steps ≤ 60 s; the runner uses 30 s).

* **RC2** (room + radiator): heat flows radiator → room → outdoor.
* **RC3** (adds a wall mass): heat flows room → wall → outdoor, giving the
  room a slow "thermal coast" after the heater stops — closer to real
  buildings (Bacher & Madsen 2011; ISO 52016-1).
* **Pipe-transport delay**: an optional dead-time on the valve command
  models the boiler→radiator transport lag (≈ 30 s – 3 min).

The rooms are measured (see *Measured rooms* below): RC3 fits to real
radiator-heated rooms. Every scenario that does not pin a plant of its
own runs in each room of the set, and a controller's headline is its
mean over the 18 training rooms (*The rooms a matrix runs in* below).
Five named profiles stand for the fifths of the 56 rooms, from the
fastest to the slowest. The plants that pin one keep the median profile
(`PROFILE_MEASURED_P50`)
and assume the rest: underfloor heating (`PROFILE_UNDERFLOOR`: a 60 min,
45 °C emitter at 0.8 of the radiator's coupling), a 42 °C supply
(`PROFILE_BOILER_LIMITED`), a radiator sized for −15 °C (1.4× the
coupling, `PROFILE_COLD_CLIMATE`), a heat pump on a heating curve (3× the
coupling at a nominal 35 °C, `PROFILE_HEAT_PUMP_CURVE`) and a 120 s pipe
delay (`PROFILE_PIPE_DELAY`). The multi-TRV plants put three such
radiators into the median room. `runner.MEASURED_ROOMS` names the measured
rooms; reports mark every other plant as assumed.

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
* **Radiator side not identified.** The dataset has no valve position or
  heat flow, so τ_rad, the heater gain and the flow temperature (15 min,
  2.0, 65 °C) are assumed, the same in every measured room.

The fit scripts are not part of this repository: they need pandas, numba
and SciPy, which the project does not depend on. The steps above are
complete enough to repeat them.

### The rooms a matrix runs in

The five profiles above are named rooms: `measured_p50` carries the
pinned plants of §7 G, and `--plant` and `--rooms quintiles` run them.
The ranking comes from the fitted rooms themselves, listed in `rooms.py`
with their parameters, `t50` and side of the split (the parameters, not
the data; attribution as above). Each keeps the assumed radiator side of
the profiles.

**Excluded rooms.** Twenty of the 56 are left out, for one of two
reasons; they stay in the table, marked `EXCLUDED`, and `test_rooms.py`
holds each of them to its reason.

* Sixteen cannot hold some scenario's setpoint with the valve at most
  90 % open: their fitted coupling is weak (`G` 0.35–0.48), and with the
  assumed radiator the cold scenarios saturate them, so a run there
  measures the radiator rather than the controller (the headroom rule of
  `test_scenario_feasibility.py`). The fit's constant gain holds people,
  cooking and sun, which the simulator leaves out, so these are most
  likely rooms whose own gains made their radiator look weaker than it
  is.
* Four fits end on a lower bound of the fit (`rooms.FIT_BOUNDS`, step 3
  above): the wall coupling `r` at 0.02 in all four, the radiator
  coupling `c` too in `ideal_168_bedroom1538`. The window filter of step
  5 tests only the upper bounds, so these passed it. A parameter on its
  bound is not the room's value but the edge of the search, and the
  room it describes loses 2 % of its indoor-outdoor difference through
  the wall; in `ideal_73_bathroom787` the valve that holds the room is
  1 %, so whole-percent valve steps, not control, would decide the
  result there.

The other 36 rooms are in 19 homes.

**Training and holdout rooms.** The 36 are split into 18 training and
18 holdout rooms by home, so no home has rooms on both sides: rooms of
one home share a building, a boiler and a household, and a split that
put them on both sides would let the holdout rooms repeat what the
training rooms already showed. The split is stratified by `t50`: each
fifth of the 36, from the fastest to the slowest, has as many rooms on
each side as its size allows (the fastest fifth holds eight rooms, four
on each side; each other fifth seven, four on one side and three on the
other). Of the assignments of the 19 homes that do this, the split is
the one whose sides have the closest median `t50`, then the closest
mean (they differ by 5.5 and 1.6 min). The training rooms come from 10
homes, the holdout rooms from 9. It is committed, never drawn again.

The training rooms rank the controllers by default (`--rooms train`,
also for the service runs), and a change to a controller may be tuned
against them. The holdout rooms (`--rooms holdout`) only confirm a change
that was decided on the training rooms; they are never tuned against. A
change that was tried on them, failed and was adjusted until it passed
has been tuned against them, and they no longer say whether it
generalises. The regression gate runs five training rooms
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
quantisation model real valve imperfections (the §7-F family).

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
draws: the 18 training rooms come from 10 homes, up to three from one,
the 18 holdout rooms from 9, five of them from one.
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
  saving under sun goes unrewarded. If you would trade comfort for
  savings, read the columns separately.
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
