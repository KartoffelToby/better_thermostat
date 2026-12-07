# Calibration Controller Benchmark

Pure-simulation comparison framework for Better Thermostat's calibration
controllers (`mpc_v2`, `mpc`, `pid`, `tpi`) against reproducible thermal-dynamics
scenarios. No Home Assistant runtime, no hardware, no external data —
every result is a deterministic function of code + seeds.

This README covers *running* the benchmark and *reading* its output. For
*why* it is designed this way — the simulation approach, the oracle
normalisation, the scenario taxonomy, and the metric/scoring rationale —
see [`DESIGN.md`](DESIGN.md).

## Quick start

```sh
uv run python -m tests.benchmark.runner
```

prints a controller × dimension score matrix:

```text
============================================================================================
Score matrix — user profile: balanced (w_c=0.5, w_a=0.3, w_e=0.2)
Scores are 0..1, oracle-normalised; 1.0 = oracle-equivalent.
σ = population stdev across scenarios (lower = steadier per dimension).
============================================================================================
  controller          overall      σ  comfort      σ  actuator      σ   energy      σ    n
 *ideal_oracle          1.000  0.000    1.000  0.000     1.000  0.000    1.000  0.000   38
  mpc_v2                0.852  0.102    0.975  0.026     0.557  0.333    0.988  0.030   38
  tpi                   0.770  0.177    0.779  0.215     0.603  0.348    1.000  0.002   38
  pid                   0.760  0.135    0.866  0.130     0.429  0.367    0.991  0.025   38
  mpc                   0.714  0.124    0.873  0.135     0.263  0.297    0.993  0.025   38
  bangbang              0.662  0.136    0.810  0.156     0.205  0.299    0.975  0.044   38
```

Higher is better. Each dimension is **oracle-normalised**: `1.0` matches
a hypothetical perfect-knowledge controller on the same scenario, `0.0`
is catastrophic. The `overall` column is a weighted sum under the
selected user profile.

Each metric column is followed by its **σ** — the population stdev of
that dimension across scenarios. The mean alone hides bimodal behaviour
(e.g. a controller that's great on most scenarios but catastrophic on a
few). A high σ on `actuator` typically means the controller's valve
discipline is plant-dependent; a high σ on `comfort` means setpoint
tracking is scenario-dependent.

**n** is the number of scenario runs aggregated into the row. Direct
controllers see each scenario once; `*+indirect_trv` rows multiply by
the four vendor presets, so they aggregate more runs than direct rows.

## Common runs

| Command | What it shows |
|---|---|
| `uv run python -m tests.benchmark.runner` | All controllers × all scenarios (default) |
| `uv run python -m tests.benchmark.runner --controller mpc --scenario S01_setpoint_step_small` | One controller × one scenario |
| `uv run python -m tests.benchmark.runner --profile longevity_first` | Re-weight toward actuator wear |
| `uv run python -m tests.benchmark.runner --per-scenario` | Add per-scenario detail table |
| `uv run python -m tests.benchmark.runner --per-scenario --seeds 5` | Average every cell over five sensor-noise seeds, plus each cell's spread |
| `uv run python -m tests.benchmark.runner --multi-trv` | Add multi-TRV matrices (parallel radiators sharing one room) |
| `uv run python -m tests.benchmark.runner --plant-sweep` | Realistic + DOE envelope classes, cross-plant summary |
| `uv run python -m tests.benchmark.runner --report-threshold 0.5 --heartbeat-s 3600 --learned-sensor` | A sensor that reports on a 0.5 K change or hourly, with MPC v2 past its first day |
| `uv run python -m tests.benchmark.runner --mpc-v2-prior-tau 120 --mpc-v2-prior-tau 1500 --plant fast_small` | MPC v2 with its prior room time constant at 120 and 1500 min, on the fast room |
| `uv run python -m tests.benchmark.stability` | How much faster than its prior a room may be before MPC v2 limit-cycles |

Each scenario draws its sensor noise from a fixed seed, so every run is
reproducible. A single seed is one realisation, though: across five
seeds the controller means move by at most 0.014, but a single
scenario cell moves by up to 0.31 (PID), and the better of two
controllers changes in 47 of 360 scenario × pair cells. Read the
matrix from one seed; read `--per-scenario` with `--seeds`.

Run `uv run python -m tests.benchmark.runner --help` for the full flag list.

## How to read the results

### What each dimension measures

**comfort** — how close the room temperature stays to the setpoint.
Internally a weighted sum: 0.5·discomfort-excess + 0.25·overshoot-excess
+ 0.25·settling-time ratio, all measured against the Oracle on the same
scenario. Discomfort is the deviation beyond ±0.2 K of the setpoint,
integrated in K·h over the scored phase, so a controller that oscillates
after it settled, or holds an offset, pays for every hour of it.

| Score | What it means in practice |
|---|---|
| 1.00 | Matches the Oracle. |
| 0.90–0.99 | Excursions and settling times within a comfort margin a user wouldn't notice. |
| 0.70–0.90 | Noticeable temperature swings or a slow setpoint follow-through. |
| 0.50–0.70 | Clear comfort violations on the harder scenarios. |
| < 0.50 | Significant deviations, often a scenario the controller never converges on. |

**actuator** — `1 − (excess valve travel) / (4 × max(Oracle travel, 125 %))`,
where travel is `Σ|Δu_pct|` over the run. The 125 % floor keeps the score
continuous on scenarios where the Oracle barely moves the valve.

| Score | What it means in practice |
|---|---|
| 1.00 | As little actuator activity as the Oracle. |
| 0.70–1.00 | Healthy modulation. |
| 0.40–0.70 | Detectable wear / battery drain on Zigbee TRVs. |
| 0.20–0.40 | High wear; expect motor lifetime and battery hits. |
| < 0.20 | Pathological cycling (BangBang territory). |

**energy** — heat the radiator delivered to the room beyond the Oracle's
optimum. Heat below the Oracle's earns no extra credit: mostly it means
the room missed its setpoint, which comfort already scores, and only
where the Oracle over-heats, as under sun, is it a saving. It follows
the plant, not the command: a command that deadband or stiction holds
back adds no heat over a closed valve, however often it is sent.
Overshoot costs little here, since 0.3 K above the setpoint raises the
losses by only a few per cent, so most controllers land between 0.95 and
1.00.

| Score | What it means in practice |
|---|---|
| 1.00 | No more heat than the Oracle. |
| 0.75–1.00 | Up to ~25 % more heat than the optimum. |
| 0.50–0.75 | 25–50 % over-heating. |
| 0.00 | 2× the Oracle's heat or more. |

**overall** — profile-weighted sum. Defaults to `balanced`
(0.5·comfort + 0.3·actuator + 0.2·energy). Other profiles
(`comfort_first`, `longevity_first`, `energy_first`) re-weight; the
ranking can flip. Always check the per-dimension columns to see *why*
a controller wins.

### Anchor points

* **Oracle = 1.0** — the reference by construction. Every dimension
  normalises against the Oracle, so it scores itself 1.0 on every
  scenario, including the permanent-disturbance ones (diurnal outdoor,
  multi-day weather) where the disturbance cancels on both sides.
* **BangBang ≈ 0.66** — noise floor. A deliberately naive on/off
  controller; anything close to BangBang has a problem. `default`,
  `no_calibration` and `linear_p` sit there: they leave the room below
  its setpoint, and the discomfort score counts every hour of that.
* **Production controllers (`pid`, `tpi`, `mpc`, `heating_power`) ≈
  0.70–0.78, `mpc_v2` ≈ 0.86.** That band is the realistic operating
  range. A controller above 0.78 is beating most of the field; near the
  BangBang floor means a clear weakness in at least one dimension.

Rule of thumb: when a controller scores well below the Oracle, look at
which dimension column dropped. A 0.92 comfort with 0.25 actuator means
the controller tracks the setpoint by thrashing the valve.

### Signal path

Every controller sees the room through the signal path Better Thermostat
runs in production, not through the plant's truth:

* **Room sensor** (`REALISTIC_SENSOR_PARAMS`): sampled once a minute,
  90 s thermal lag, 0.02 K noise, reported in 0.1 K steps whenever the
  value changes by a tenth. A scenario can set its own sensor.
* **Input stage** (`input_stage.py`): BT commits a reading only when it
  moves the committed value by 0.11 K, when same-direction moves add up
  to that, or when a smaller move holds for 120 s. Controllers see the
  committed value; PID and MPC v1 also get its EMA (τ = 300 s) and the
  slope of that EMA, as in production.
* **TRV sensor**: the TRV reads the room plus a tenth of the radiator's
  excess and reports in 0.1 K steps. The TRV's own regulation runs on the
  unrounded value.
* **Control cycles**: the production controllers compute only when BT
  runs a cycle, on a committed reading, a changed TRV report, a setpoint
  or window change, and on the 300 s tick (not for `heating_power`). In
  between the TRV keeps the last command, written as a whole percent.

The room sensor is the least certain part of that path. No measurement
of a real Zigbee sensor stands behind 0.02 K: it lies between the high-
and medium-repeatability modes of a Sensirion SHT3x (3σ = 0.04 / 0.08 K).
Air turbulence adds nothing a 90 s sensor body would pass on. How often
the sensor reports matters as much: Aqara documents reports on a 0.5 K
change or hourly, Sonoff's SNZB-02 defaults to about 0.2 K. Mean overall
score by noise and reporting threshold (balanced profile, 36 scenarios):

| σ | threshold | mpc_v2 | mpc_v2 learned | tpi | pid | mpc | heating_power | bangbang |
|---|---|---|---|---|---|---|---|---|
| 0.00 K | 0.1 K | 0.866 | 0.866 | 0.836 | 0.767 | 0.715 | 0.751 | 0.660 |
| **0.02 K** | **0.1 K** | **0.859** | **0.859** | **0.779** | **0.764** | **0.717** | **0.698** | **0.662** |
| 0.05 K | 0.1 K | 0.867 | 0.867 | 0.692 | 0.749 | 0.705 | 0.593 | 0.663 |
| 0.00 K | 0.5 K | 0.872 | 0.913 | 0.813 | 0.689 | 0.674 | 0.746 | 0.638 |
| 0.02 K | 0.5 K | 0.865 | 0.901 | 0.807 | 0.696 | 0.675 | 0.736 | 0.637 |
| 0.05 K | 0.5 K | 0.858 | 0.895 | 0.804 | 0.702 | 0.678 | 0.726 | 0.638 |

Bold is the default; the 0.5 K rows add an hourly report. At the 0.1 K
threshold TPI leads PID up to about 0.02 K of noise and falls behind it
at 0.05 K; at 0.5 K it leads at every noise level. Read the ranking of
TPI, PID and `heating_power` as dependent on the sensor. MPC v2 leads in
every row. It learns the sensor's reporting threshold from the steps
between readings, treats a repeated value as "still within that
threshold" rather than as a fresh measurement, and weighs valve moves
more heavily the coarser the threshold is. A noisy 0.1 K sensor reports
uneven steps and so counts as somewhat coarser, which is why 0.05 K of
noise costs MPC v2 no score here while it costs TPI 0.09.

The `mpc_v2` column is MPC v2's first day. Every scenario starts with
nothing learned, and until MPC v2 has seen three steps it treats the
sensor as a 0.1 K one. A 0.5 K sensor in a steady room takes hours to
show three. The `mpc_v2 learned` column starts it with the threshold
already learned (`--learned-sensor`), which is where it stands once
enough steps are stored; they survive restarts. On a 0.1 K sensor the
two columns agree. On a 1.0 K sensor with an hourly report, MPC v2
scores 0.838 on its first day and 0.900 learned (mean of three seeds).
One scenario drops: S05, a 1 K setpoint step on underfloor heating,
falls from 0.92 to about 0.6 on that sensor, the same as TPI. The
sensor cannot show a step that small, and the first day scores higher
only because treating the sensor as fine happens to be right in this
scenario.

### Multi-TRV (`--multi-trv`)

Parallel radiators share one room state, and each gets the controller's
single output u, as BT gives every TRV of a group the same command by
default. The
TRVs here have no maximum opening: BT holds each TRV's command to its
own cap, so a 60 % command reaches TRVs capped at 100 % and 30 % as
60 % and 30 %, which the plant does not model.
Plant variants run independently — `multi-symmetric`,
`multi-asymmetric` (radiators of different size and coupling),
`multi-heterogeneous` (one TRV has a wide actuator deadband). Each
emits its own score matrix.

What it tests: does the controller's output shape *survive* radiators
that answer it differently? Multi-TRV often inverts the single-TRV
ranking — smooth outputs (TPI, MPC) carry over cleanly across the
radiators, while aggressive ones (PID, BangBang) divergence-amplify.

The room is one node, so the plant cannot show a TRV in a colder part of
the room. A split of u by the TRVs' own readings (8 % per K below the
warmest TRV) was measured with the split runner this benchmark no longer
carries, on readings made of each radiator's temperature plus a fixed
offset (-1.5, 0 and +0.5 K on `multi-asymmetric`, none elsewhere). It
scored lower than the even split on `multi-asymmetric` and
`multi-heterogeneous` for MPC v1, MPC v2 and TPI, and the same on
`multi-symmetric`.
BT still offers that split as the opt-in group option *Split the valve
opening by each TRV's own temperature*. `--multi-trv` does not run it,
since a single room node cannot show the case it is meant for; the
[valve split sweep](#valve-split-sweep-multi_zone_runner) does.

This is the closer-to-reality benchmark for **multi-radiator rooms**
(living rooms, larger kitchens) — common in residential setups. For
single-radiator rooms the single-TRV matrix is the relevant one.

### Valve split sweep (`multi_zone_runner`)

```sh
uv run python -m tests.benchmark.multi_zone_runner --rooms 1500
```

Each radiator heats an air zone of its own, and the two zones exchange
heat. The sweep draws rooms by Latin hypercube sampling and runs each one
with the even command and with the production split, under MPC v1 and
MPC v2 and four scenarios. It varies what is unknown for a real room: the
zones' share of the heat loss, the air exchange between them, radiator
size, how much of its radiator a TRV reads, how wrong the cold zone's TRV
reads, how often a TRV reports, sticky valves and where the room sensor
hangs. The room, not the run, is the sample behind each interval.

The table shows 1,500 rooms at seed 0, for the rooms whose cold-zone TRV
carries a fixed bias within ±0.25 K. Its reading still includes its
radiator's share. The change is the split minus the even command, in
the mean excess beyond 0.5 K around the setpoint in the zone that suffers
most, away from setpoint changes. A negative change is an improvement.

| Zone spread, even command | Rooms | Change (K) | 95 % interval (K) | Rooms improved | Opening travel |
| ------------------------- | ----: | ---------: | ----------------- | -------------: | -----------: |
| 0.0–0.2 K                 |   120 |     +0.059 | +0.049 to +0.069  |            5 % |       +22 % |
| 0.2–0.4 K                 |    67 |     +0.057 | +0.039 to +0.078  |           13 % |       +24 % |
| 0.4–0.6 K                 |    44 |     +0.037 | +0.016 to +0.059  |           30 % |       +25 % |
| 0.6–0.8 K                 |    25 |     +0.001 | −0.030 to +0.035  |           44 % |       +25 % |
| 0.8–1.0 K                 |    19 |     −0.052 | −0.113 to +0.002  |           68 % |       +22 % |
| 1.0–1.5 K                 |    32 |     −0.108 | −0.150 to −0.065  |           81 % |       +24 % |
| 1.5–2.5 K                 |    37 |     −0.313 | −0.382 to −0.243  |           97 % |       +29 % |
| above 2.5 K               |    31 |     −0.886 | −1.021 to −0.757  |          100 % |       +36 % |

The split costs comfort below about 0.6 K and helps from about 1 K. In
the hours after a setpoint change it helps only from about 1.5 K. Heat
delivered rises by 0.3 to 1.6 %. A cold-zone TRV that reads too warm hides
part of the difference from the split, so its benefit starts later.
Sticky valves and the TRV report interval leave the comfort result about
where it is. The TRV report interval and the cold TRV's bias act on the
split only.
The controller sees a fresh reading of the room every step, the same in
both arms, so the sweep compares the two arms but does not reproduce the
controller's absolute behaviour in production.

The rooms are synthetic, have two zones and are not fitted to a measured
room. Read the table as where the split can pay off. Whether a real room
gets there takes a reference sensor in each part of the room.

### Known flow temperature (`mpc_v2+flow_temperature`)

MPC v2 with its plant model set to the scenario plant's `T_water`, as if it
were given the nominal flow temperature. The plain `mpc_v2` row models
65 °C, as the integration does. The two rows differ only on plants whose
`T_water` is not 65 °C. On S39 and S40 the heating curve moves the real flow
temperature around the nominal 35 °C; no controller sees that movement
except the oracle.

### Shipped cold start (`mpc_v2+cold_start`)

The `mpc_v2` row starts MPC v2 from `make_plant_prior()` with no inputs, a
room time constant of 480 min. Production on the AUTO preset passes the
learned heat-loss rate instead, and a new thermostat starts that rate at
0.01 °C/min, which gives 1500 min until a rate or an offline
re-identification is learned. The `mpc_v2+cold_start` row starts from that
shipped prior, read from the trackers' defaults, and otherwise matches
`mpc_v2`. Neither row learns a heat-loss rate or re-identifies during a
scenario, so the two rows bracket the first day of a new installation: the
480 min prior is the more favourable start, the 1500 min prior the one that
ships. On the default scenarios the shipped prior scores lower overall,
mostly on actuator wear.

### Prior time constant sweep (`--mpc-v2-prior-tau`)

Each `--mpc-v2-prior-tau MINUTES` adds a row `mpc_v2@tau<MINUTES>`: the
`mpc_v2` row with only the room time constant of its plant prior replaced.
The rows are not registered controllers, so `--controller` does not accept
them, with or without the flag; without `--controller` a run scores the
sweep rows alone. They work
with `--plant`, `--plant-sweep` and `--seeds`, not with `--multi-trv`.
On the AUTO preset production derives the prior from the learned heat-loss
rate, which is capped at 0.05 °C/min; at the assumed 15 K indoor–outdoor
difference that gives a room time constant of at least 300 min. A faster
prior comes only from the small-room preset (180 min) or an offline
re-identification, and no registered row starts from either, so these rows
are the way to score one.

Overall score, balanced profile, one seed, 38 scenarios:

| plant | τ 60 | 120 | 180 | 240 | 480 | 960 | 1500 | 2000 |
|---|---|---|---|---|---|---|---|---|
| scenario default | 0.770 | 0.800 | 0.814 | 0.832 | **0.852** | 0.816 | 0.753 | 0.732 |
| `fast_small` | 0.776 | **0.779** | 0.741 | 0.684 | 0.574 | 0.485 | 0.463 | 0.436 |
| `standard_rc3` | 0.456 | **0.555** | 0.527 | 0.499 | 0.341 | 0.270 | 0.247 | 0.224 |
| `real_living_room_rc3` | 0.465 | 0.572 | **0.574** | 0.533 | 0.369 | 0.278 | 0.252 | 0.243 |

τ 480 is the `mpc_v2` row and τ 1500 the `mpc_v2+cold_start` row. On the
default scenarios 480 min is the best of the sweep; on the fast room and
the two RC3 rooms the best prior lies at 120 to 180 min, and the shipped
1500 min prior scores roughly half of it.

### Oscillation margin (`stability`)

`uv run python -m tests.benchmark.stability` asks how much faster than its
prior a room may be before a controller row falls into a limit cycle. The
answer is reported on its own and never enters the score.

Each row runs against clean RC2 rooms of the prior's model class. A room
takes the prior's radiator time constant, heater gain, coupling and flow
temperature; only its room time constant is the prior's divided by a ratio
of 1, 2, 3, 4 or 6. The sensor reports every minute without noise or
rounding, the TRV reports its radiator, and the valve is linear. The
setpoint steps from 19 to 21 °C after 4 h at 5 °C outdoors, and hours 12 to
20 are judged. A row without an MPC v2 prior is measured in rooms scaled
from the default prior, 480 min, and its verdict says so. A plant-aware row
such as `ideal_oracle` is built for each room, as the runner builds it.

A room oscillates when the judged window shows a sustained cycle:

- the true room temperature reverses direction at least 4 times, each time
  after a move of at least 0.04 K,
- the valve command reverses at least 4 times, each time after a move of
  at least 4 percentage points,
- the mean room swing between reversals over hours 16 to 20 is at least
  0.8 of that over hours 12 to 16.

A room that settles monotonically never reverses, and a cycle that decays
faster than a time constant of about 18 h loses more than a fifth of its
swing over 4 h; neither oscillates. Valve travel is printed but not tested:
a valve that alternates between two neighbouring whole percents travels
several points an hour while the room stays settled. A row is "stable up to
N×" for the largest tested ratio below the first room that oscillates.

The defaults measure `mpc_v2` and `mpc_v2+cold_start`; `--controller`
names other registered rows, `--mpc-v2-prior-tau` adds sweep rows and
`--ratio` replaces the ratios. With the default ratios:

| row | prior τ | stable up to | room swing at 4× | at 6× |
|---|---|---|---|---|
| `mpc_v2` | 480 min | 3× | 0.55 K | 1.42 K |
| `mpc_v2+cold_start` | 1500 min | 3× | 0.25 K | 0.81 K |
| `mpc_v2@tau120` | 120 min | 2× | 0.74 K | 1.51 K |
| `tpi` | none, 480 min used | at least 6× | none | none |

`pid` cycles by about 0.5 to 0.7 K in every room, including the one that
matches the prior. Between 3× and 4× the two priors part: at 3.5× the
`mpc_v2` cycle holds its swing, while the `mpc_v2+cold_start` one decays
and the room settles about 24 h after the step.

The verdicts agree with review experiment e11; its amplitudes do not.
e11 hands MPC v2 the true room temperature every control cycle, while the
benchmark passes it through Better Thermostat's input stage
(`input_stage.py`), which commits a reading only once it has moved by
0.11 K or held for the plateau window. With the true room temperature in
place of the committed one, the `mpc_v2` room span over the judged window
at 4× falls from 0.60 K to 0.06 K; e11 reports 0.09 K at its 60 s cycle.

The margin holds only for this unrounded sensor. A sensor that reports on a
0.1 K grid and a 0.1 K change, as `REALISTIC_SENSOR_PARAMS` does, already
makes both `mpc_v2` priors cycle by about 0.07 K at 2×, so their margin
drops to 1×.

### Indirect TRVs (`pid+indirect_trv`, `tpi+indirect_trv`, `mpc+indirect_trv`, `mpc_v2+indirect_trv`)

A wrapper that mediates the controller's valve-% intent through an
offset-mode TRV (Tado, Bosch BTH-RA, Sonoff TRVZB offset-mode, Tuya
TS0601). The TRV runs its own internal P-loop and only accepts a
quantised setpoint; the score reflects what physically reaches the room,
not what the controller intended. While a window is open, or when the
controller stands down, the wrapper closes the valve instead of mapping
a zero intent onto a setpoint, as BT turns the TRV off.

Each row aggregates the four vendor presets × all single-TRV
scenarios. The vendor parameters are heuristic operating points based
on observed user behaviour, **not calibrated truth** — read the row as
"indicative for offset-mode TRVs in general", not as "calibrated for
Tado specifically".

By default the wrapper maps the valve intent onto a setpoint the way
`calibration.py` does for the controller modes
(`setpoint_mapping="production"`): `T_trv + (T_max − T_trv)·u`, a
setpoint below the TRV's reading at `u = 0`, rounded up while heating
and down while idle, then clamped to the TRV's range. The mapping starts
from the TRV's own reading (see [Signal path](#signal-path)); the
scenario's `trv_sensor_rad_fraction`, 0.1 by default, sets how much of
the radiator's excess that reading picks up. The fraction is an
estimate. Between 0.05 and 0.2, TPI stays first on the Tuya and Sonoff
presets and MPC v2 on Tado; on Bosch, MPC v2 overtakes TPI at 0.2.
Absolute scores move by up to 0.13. The older `"heuristic"`
and `"inversion"` mappings remain selectable.

`reports_valve_position` decides what the inner controller gets as the
previous valve: off (the default for all four presets), its own
previous command; on, the opening the TRV actually chose, as Better
Thermostat passes it to MPC v2 when the TRV's climate entity carries a
`valve_position` attribute.

### Limitations

* **It's a simulation.** The room is a lumped-RC model (2 or 3
  states). Real buildings have distributed wall mass, infiltration,
  multi-zone coupling, and occupant behaviour. Trust the *relative
  ranking* across controllers more than the absolute scores.
* **The Oracle cheats.** The reference controller is plant-aware: it
  knows the simulator's exact parameters and inverts them. That is not
  a real controller, just a definition of "what's achievable with
  perfect knowledge". It is not an upper bound either: candidates beat
  its discomfort in about a quarter of the runs, and their score then
  stops at 1.0.
* **Scoring weights are opinionated.** A controller can win
  `balanced` and lose `longevity_first`. The four profiles bracket
  reasonable user priorities, but if your application is asymmetric
  (e.g. comfort cost ≫ energy cost) the right answer may require
  reading the dimension columns, not the `overall`.
* **Energy scores over-heating only.** Heat below the Oracle's earns no
  extra credit: a missed setpoint shows up in comfort, and a saving
  where the Oracle over-heats goes unrewarded. If you accept a cooler
  room to save energy, read `delivered_heat_K` and the comfort column
  separately and weigh them yourself.
* **The scenario library doesn't cover everything.** Notable
  omissions: multi-zone thermal coupling outside the valve split sweep,
  occupancy schedules, photovoltaic-driven setpoint shifts, HVAC
  topologies beyond radiator + boiler / heat pump.
* **Indirect-TRV presets are heuristic.** Vendor params reflect
  user-reported behaviour, not bench measurements. The wrapper itself
  is approximate (it ignores actual firmware quirks like Sonoff's
  pre-FW 1.3 deadband, which lives in the direct-valve actuator
  profile instead).

Treat the benchmark as a *triangulation tool*: useful for spotting
regressions, comparing controllers on equal footing, and identifying
which dimension a controller's weakness lives in. Not as a
deployment-quality validation — that still needs real-hardware
field-testing.

## Adding a controller

Implement `ControllerAdapter` from `adapters/base.py`:

```python
class MyAdapter:
    name = "my"
    family: ControllerFamily = "valve"

    def reset(self, prior: dict | None = None) -> None: ...
    def step(self, ctx: BenchmarkContext) -> BenchmarkOutput: ...
    def export_state(self) -> dict[str, Any]: ...
```

An adapter that learns the room sensor can also offer
`adopt_sensor(sensor: SensorParams)`; with `--learned-sensor` the runner
calls it before the first step.

Register it in `runner.ADAPTER_FACTORIES`:

```python
ADAPTER_FACTORIES["my"] = MyAdapter
```

Existing wrappers under `adapters/` (`mpc_v2_adapter`, `mpc_adapter`,
`pid_adapter`, `tpi_adapter`) serve as templates.

## Adding a scenario

A scenario is a `ScenarioConfig` literal in `scenarios.py`:

```python
SXX_MY_SCENARIO = ScenarioConfig(
    name="SXX_my_scenario",
    description="...",
    duration_minutes=180,
    initial=InitialConditions(T_room=20.0, T_rad=20.0),
    plant=PROFILE_STANDARD,
    setpoint_schedule=schedules.step(30 * 60.0, 20.0, 21.0),
    outdoor_schedule=schedules.constant(5.0),
    transient_start_s=30 * 60.0,
)
```

Add the constant to the `ALL_SCENARIOS` dict at the bottom of the file.
Schedule shape generators (`step`, `ramp`, `pulse`, `piecewise_step`,
`sinus_diurnal`, `stochastic_windows`, `solar_trapezoid`) live in
`schedules.py`.

## Module layout

```text
tests/benchmark/
├── plant.py              RC2 / RC3 thermal plant + plant profiles
├── multi_trv_plant.py    N parallel radiators sharing one room
├── multi_zone_plant.py   One radiator per air zone, zones exchanging heat
├── sensor.py             Room sensor (lag, resolution, reporting, faults) + TRV sensor
├── input_stage.py        BT's acceptance gate, EMA and slope of the room temperature
├── actuator.py           Linear / threshold / quadratic / equal-percentage flow
├── schedules.py          Setpoint / outdoor / disturbance schedule builders
├── scenarios.py          ScenarioConfig library
├── weather/              Synthetic AR(1) outdoor + solar generator
├── metrics.py            Comfort, actuator, energy metrics from a time series
├── scoring.py            0..1 dimension scores + UserProfile weighting
├── reporter.py           Score-matrix rendering
├── adapters/             Controller adapters
├── runner.py             CLI entry point
├── multi_trv_runner.py   Drives the multi-TRV plant
├── multi_zone_runner.py  Sweeps the valve split over multi-zone rooms
├── stability.py          Oscillation margin against rooms faster than the prior
├── plant_fit/            Plant-fit demo + synthetic dataset generator
└── tests/                Unit tests
```

## Plant-fit demo

`plant_fit/fit_plant.py` demonstrates deriving `PlantParams` from a
recorder-style temperature export. It finds natural cooling phases and
fits `T(t) = T_outdoor + (T0 − T_outdoor) · exp(−t/τ)` per window.

```sh
uv run python -m tests.benchmark.plant_fit.fit_plant
```

Defaults to an in-memory synthetic dataset (deterministic, no committed
CSV). Pass a path to fit against an external HA recorder export:

```sh
uv run python -m tests.benchmark.plant_fit.fit_plant path/to/recorder_export.csv
```

Run `uv run python -m tests.benchmark.plant_fit.generate_synthetic_data` to dump
the synthetic dataset as a CSV in the recorder format, for example to
inspect what shape `fit_plant` expects.

## Tests

```sh
uv run pytest tests/benchmark/tests
```

`tests/test_regression_gate.py` runs `mpc`, `mpc_v2`, `pid`, `tpi` and
`default` over five scenarios and holds each controller's mean
score per dimension above a floor recorded in `_FLOORS`, about 0.02
below the current value. A floor more than 0.04 below the measured mean
fails as well, and the message names the value to record. A change that
moves a controller therefore updates `_FLOORS` in the same pull request,
downward with a reason or upward to lock in the gain.
