# Calibration Controller Benchmark

Pure-simulation comparison framework for Better Thermostat's calibration
controllers (`mpc_v2`, `mpc`, `pid`, `tpi`) against reproducible thermal-dynamics
scenarios in rooms fitted to measured homes. No Home Assistant runtime and
no hardware; the rooms are parameter sets fitted to 56 rooms of 23 homes,
52 of which run, each with the radiator its own pipe clamps measured,
and every result is a deterministic function of code + seeds.

This README covers *running* the benchmark and *reading* its output. For
*why* it is designed this way — the simulation approach, the oracle
normalisation, the scenario taxonomy, and the metric/scoring rationale —
see [`DESIGN.md`](DESIGN.md).

## Quick start

```sh
uv run python -m tests.benchmark.runner
```

runs the 29 scenarios that run in every room in each of the 26 training
rooms (see [Rooms, holdout and intervals](#rooms-holdout-and-intervals))
and prints a controller × dimension score matrix, the mean over the
rooms, followed by each controller's overall mean with its 95 % interval
and a comparison of each controller with the one ranked next below it.
Under it a separate matrix scores the nine scenarios that pin a plant of
their own; it ranks nothing. [Results](#results) gives the current
numbers.

The single-TRV runs spread over one worker process per CPU (`--jobs`);
the full default run, all 33 controllers, takes about eighteen minutes
with 12 workers on a 14-core machine, the same in the holdout rooms.
`--compare` without `--controller` runs only the compared controllers
and the reference.

Every run is stored in `.benchmark-cache/` (`--cache-dir`, off with
`--no-cache`) under a hash of the run and of every file it can depend
on, so a repeated run is read instead of simulated. Each controller's
key covers the import closure of the runner and of the adapter modules
its factory in `ADAPTER_FACTORIES` names, read from the source
(`tests/benchmark/cell_cache.py`); a reference run names no factory and
its key holds no controller code. After a change to one controller only
the controllers whose closure holds the changed file run again: a change
to `adapters/mpc_v2_adapter.py` runs MPC v2 again and reads PID, TPI and
the reference. PID, TPI, MPC and MPC v2 all import
`utils/state_manager.py`, which imports the code of all four, so a
change to any of them in the integration runs those four again; the
passive modes, the baselines, the heating-power controller and the
reference stay read. The benchmark's data files, the integration's
manifest, `uv.lock`, the Python version and the solver build are in
every key. The reference is most of the cost: about ten of the full
run's eighteen minutes. In the 26 training rooms,
`--compare pid tpi` takes about ten minutes from an empty cache, eleven
seconds after a change to PID and under a second unchanged. Scripts that call the runner directly
use the cache named by `BT_BENCHMARK_CACHE`.

## Common runs

| Command | What it shows |
|---|---|
| `uv run python -m tests.benchmark.runner` | All controllers × all scenarios × the 26 training rooms (default) |
| `uv run python -m tests.benchmark.runner --compare mpc_v2 pid` | Only the two controllers, with their difference, its interval and a verdict, overall and per dimension |
| `uv run python -m tests.benchmark.runner --rooms holdout` | The 26 holdout rooms, with their own noise, windows and weather, to confirm a change decided on the training rooms; never tune against them |
| `uv run python -m tests.benchmark.runner --rooms quintiles --per-room` | The five named measured rooms, one column each |
| `uv run python -m tests.benchmark.runner --controller mpc --scenario S01_setpoint_step_small` | One controller × one scenario |
| `uv run python -m tests.benchmark.runner --profile longevity_first` | Re-weight toward actuator wear |
| `uv run python -m tests.benchmark.runner --per-scenario` | Add the per-scenario score table and the motor starts and radio writes per day per TRV |
| `uv run python -m tests.benchmark.runner --per-scenario --seeds 5` | Average every cell over five sensor-noise seeds, plus each cell's spread |
| `uv run python -m tests.benchmark.runner --multi-trv` | Add one matrix per multi-TRV layout: each room's radiator split over three TRVs |
| `uv run python -m tests.benchmark.runner --plant measured_p90` | Every scenario on one plant (`measured_p10` … `measured_p90`, `underfloor`, a fitted room such as `ideal_62_bedroom708`; `all` for every named one) |
| `uv run python -m tests.benchmark.runner --plant-sweep --rooms quintiles` | The 29 scenarios that run in every room, in each room of the set, one matrix per room. Every scenario runs with the default sensor and an equal-percentage valve in place of its own, so a scenario built on a sensor or valve fault runs without it: S12 without its sensor dropout, S20 without its valve deadband. These matrices show how the scenarios' schedules and disturbances fare from room to room, not fault coverage. The nine scenarios that pin a plant of their own (underfloor, low-temperature supply, pipe delay, heat pump, the winter weeks) are left out |
| `uv run python -m tests.benchmark.service_runner` | Two weeks of service in each training room, scored day by day ([Service runs](#service-runs-service_runner)) |
| `uv run python -m tests.benchmark.runner --report-threshold 0.5 --heartbeat-s 3600 --learned-sensor` | A sensor that reports on a 0.5 K change or hourly, with MPC v2 past its first day |

## Results

The default run and `--rooms holdout`, balanced profile, one noise seed.
Each score is the mean over 26 rooms × the 29 scenarios that run in every
room; the intervals are the runner's 95 % intervals from the bootstrap
over the rooms' homes and the scenarios. Comfort is measured against the
clairvoyant bound, actuator and energy against the reference's run
without foresight, `ideal_oracle`, which therefore scores 1.0 there
except where it moves the valve more than the actuator ceiling or starts
its motor more than once per control tick (DESIGN.md §3, §6).

| controller | overall, training [95 %] | comfort | actuator | energy | overall, holdout [95 %] |
|---|---|---|---|---|---|
| `ideal_oracle` | 0.901 [0.855, 0.942] | 0.817 | 0.974 | 1.000 | 0.913 [0.872, 0.949] |
| `mpc_v2` | 0.866 [0.822, 0.911] | 0.791 | 0.927 | 0.964 | 0.869 [0.827, 0.910] |
| `mpc_v2+flow_temperature` | 0.865 [0.821, 0.908] | 0.792 | 0.921 | 0.965 | 0.865 [0.822, 0.906] |
| `mpc_v2+large_room` | 0.852 [0.807, 0.899] | 0.786 | 0.891 | 0.958 | 0.842 [0.793, 0.892] |
| `pid` | 0.845 [0.798, 0.893] | 0.766 | 0.919 | 0.932 | 0.852 [0.805, 0.902] |
| `mpc_v2+indirect_trv` | 0.784 [0.739, 0.833] | 0.762 | 0.724 | 0.927 | 0.785 [0.730, 0.845] |
| `pid+indirect_trv` | 0.754 [0.706, 0.811] | 0.728 | 0.719 | 0.871 | 0.755 [0.686, 0.830] |
| `tpi` | 0.744 [0.712, 0.776] | 0.670 | 0.749 | 0.919 | 0.728 [0.686, 0.764] |
| `heating_power` | 0.723 [0.689, 0.757] | 0.631 | 0.699 | 0.992 | 0.734 [0.687, 0.773] |
| `mpc` | 0.723 [0.684, 0.768] | 0.723 | 0.576 | 0.943 | 0.749 [0.707, 0.790] |
| `heating_power+indirect_trv` | 0.719 [0.686, 0.755] | 0.737 | 0.521 | 0.969 | 0.723 [0.685, 0.763] |
| `tpi+indirect_trv` | 0.718 [0.677, 0.764] | 0.734 | 0.624 | 0.820 | 0.706 [0.649, 0.769] |
| `default` | 0.699 [0.667, 0.732] | 0.438 | 0.935 | 1.000 | 0.722 [0.679, 0.761] |
| `mpc+indirect_trv` | 0.692 [0.652, 0.742] | 0.723 | 0.495 | 0.908 | 0.718 [0.671, 0.770] |
| `aggressive` | 0.683 [0.640, 0.738] | 0.762 | 0.433 | 0.862 | 0.682 [0.609, 0.760] |
| `linear_p` | 0.680 [0.645, 0.717] | 0.497 | 0.773 | 1.000 | 0.707 [0.652, 0.751] |
| `no_calibration` | 0.616 [0.587, 0.651] | 0.336 | 0.826 | 1.000 | 0.628 [0.589, 0.671] |
| `bangbang` | 0.597 [0.507, 0.690] | 0.572 | 0.598 | 0.658 | 0.623 [0.512, 0.739] |

The `mpc_v2` row runs MPC v2 as it ships on `Auto`, through the
integration's own functions (`adapters/mpc_v2_production_adapter.py`,
DESIGN.md §2): the room model of the `Medium` room size, a room time
constant of 480 min, and one controller state per 0.5 °C target bucket.
The `mpc_v2` rows above, the comparisons below and the regression gate
run with its write threshold of 3 % and its outdoor temperature damped
over 24 h; together they raised the `mpc_v2` row by 0.020. The three `mpc_v2+…` rows predate
a threshold fix that moved the `mpc_v2` row by 0.001. The `mpc_v2`
figures in the sections further down and in DESIGN.md were run without
the two, and the valve-split figures also used an earlier weighting of
valve moves (43 against 400, growing with the square of the sensor
threshold rather than with the threshold).
`mpc_v2+large_room` runs the `Large` room size, 720 min.
A `*+indirect_trv` row is the
mean over the four vendor presets (see
[Indirect TRVs](#indirect-trvs-pidindirect_trv-tpiindirect_trv-mpcindirect_trv-mpc_v2indirect_trv)).
The `mpc_v2+flow_temperature` row is described in
[Known flow temperature](#known-flow-temperature-mpc_v2flow_temperature).

Differences between neighbours and between the production modes, with
the interval of the difference (paired over homes and scenarios) and the
verdict; `--compare A B` prints each, per dimension as well. The holdout
difference is in the fourth column, and the fifth gives the verdict over
the 15 holdout rooms of the homes no split has trained on
(`--rooms holdout-clean`), which alone confirm a change decided before
the present split. Three
verdicts differ in the holdout rooms, two of them in the never-trained
ones too.

| comparison | training: difference [95 %] | verdict | holdout: difference, verdict | never-trained holdout |
|---|---|---|---|---|
| `mpc_v2` − `pid` | +0.021 [+0.008, +0.035] | better | +0.017, **not distinguishable** | +0.020, **not distinguishable** |
| `mpc_v2` − `tpi` | +0.123 [+0.092, +0.153] | better | +0.141, better | +0.122, better |
| `pid` − `tpi` | +0.101 [+0.066, +0.139] | better | +0.123, better | +0.102, better |
| `pid` − `default` | +0.146 [+0.096, +0.198] | better | +0.130, better | +0.140, better |
| `tpi` − `default` | +0.044 [+0.015, +0.077] | better | +0.006, **not distinguishable** | +0.038, better |
| `tpi` − `mpc` | +0.021 [−0.010, +0.059] | not distinguishable | −0.021, not distinguishable | +0.005, not distinguishable |
| `default` − `mpc` | −0.023 [−0.067, +0.021] | not distinguishable | −0.027, not distinguishable | −0.033, not distinguishable |
| `mpc` − `heating_power` | −0.001 [−0.039, +0.035] | not distinguishable | +0.015, not distinguishable | −0.000, not distinguishable |
| `heating_power` − `bangbang` | +0.127 [+0.039, +0.222] | better | +0.111, **not distinguishable** | +0.141, **not distinguishable** |

Every verdict that differs loses its training verdict to an interval
that reaches zero. Two overall differences change sign in the holdout
rooms, `tpi` − `mpc` (−0.021) and `mpc` − `heating_power` (+0.015),
and neither can be told apart from zero on either side. MPC v2 leads
PID by about 0.02 in all three sets of rooms, but only the training
rooms tell the two apart: the interval starts at −0.002 in the holdout
rooms and at −0.003 in the never-trained ones. Both are ahead of TPI in
all three.

Per dimension (training), PID is ahead of TPI in comfort (+0.096
[+0.047, +0.150]) and in actuator (+0.170 [+0.121, +0.219]), not in
energy (+0.013 [−0.019, +0.047]). MPC v2 is ahead of PID in comfort
(+0.025 [+0.007, +0.044]) and in energy (+0.032 [+0.016, +0.051]); the
holdout rooms confirm the lead in energy. In actuator the two cannot
be told apart (+0.008 [−0.003, +0.022]). MPC v2 starts its motor a
median 39 times a day, PID 42 and TPI 95. TPI wears the valve less than MPC
v1 (actuator +0.174 [+0.136, +0.209]), in the holdout rooms too. In
energy MPC v2 (0.96) heats least beyond the reference of the three, PID
(0.93) and TPI (0.92) next. `default`, which leaves the room cold,
scores within 0.05 of TPI overall: it loses comfort and wins it back on
a still valve and on energy, which never rewards a cold room
(DESIGN.md §6).

**Scenarios on their own plants.** The nine scenarios that pin a plant
(underfloor, a 42 °C supply, a pipe delay, the heat pumps, the
cold-climate weeks) run apart and rank nothing (DESIGN.md §8). Their
mean, training realisation (holdout realisation in brackets):
`mpc_v2+large_room` 0.960 (0.963), `mpc_v2` 0.956 (0.959), `pid` 0.944 (0.955), `tpi` 0.815 (0.822),
`mpc` 0.798 (0.791), `heating_power` 0.773 (0.789), `bangbang` 0.721
(0.717).

A run draws its sensor noise and random events from a fixed seed, so
every run is reproducible. A single seed is one realisation, though.
Across five seeds (`--seeds 5`) the means of `mpc_v2`, `tpi`, `pid`,
`mpc`, `heating_power` and `bangbang` move by at most 0.004
(`heating_power`), but a single room × scenario cell moves by up to 0.67
(`bangbang` on S11 in `ideal_105_bedroom1114`), and the better of two of
them changes between seeds in 1238 of 11310 cell × pair comparisons.
Averaged over the five seeds, every verdict among these six stays the
one of the single seed. Read the matrix from one seed; read
`--per-scenario` with `--seeds`, and a difference between two
controllers from its interval.

### Anchor points

* **`ideal_oracle`** — the reference's run without foresight. It scores
  1.0 in actuator and energy by construction, except in the cells where
  it moves the valve beyond the actuator ceiling (S21 and S36 in every
  room, S25, S31, S06, S20 and S07 in some) or starts its motor more
  than once per control tick (88 of the 754 training cells); in comfort
  it is measured against the clairvoyant bound like every candidate,
  and stays below 1.0 wherever foresight helps.
* **`bangbang`** — the noise floor, a deliberately naive on/off
  controller; anything near it has a clear weakness in at least one
  dimension. Its few large moves cost it less on the actuator's
  logarithm than its overshoot costs it in comfort and energy.
* **Controllers.** `mpc_v2` and PID score highest of the candidates.
  MPC v2 is ahead in the training rooms; in the holdout rooms its lead
  is about as large but not certain. Both are ahead of TPI.
* **The offset modes rest on an estimate.** Nothing but the TRV's own
  loop moves the valve of `default`, `aggressive` and `no_calibration`,
  so their rows depend on the TRV motor's deadband, 5 % of the stroke,
  which nobody has measured. At 2, 5 and 10 % `default` scores 0.668,
  0.699 and 0.691 and `no_calibration` 0.629, 0.616 and 0.601
  (training rooms, DESIGN.md §6). Their scores are provisional until a
  measured deadband replaces the 5 %, and so is their distance to the
  controller modes.
* **Read the columns, not the overall alone.** `no_calibration` keeps
  a fairly still valve (actuator 0.83) while it leaves the room cold
  (comfort 0.34); `aggressive` scores near the bottom the other way
  round, with comfort 0.76 and actuator 0.43.

Rule of thumb: when a controller scores well below the reference, look at
which dimension column dropped. A 0.80 comfort with 0.40 actuator means
the controller tracks the setpoint by thrashing the valve.

## Rooms, holdout and intervals

The rooms are fitted to the IDEAL dataset and split once, by home, into
training and holdout rooms; DESIGN.md §8 gives the population, the
radiators, the excluded rooms and the split.

* **Training rooms** (`--rooms train`, the default) rank the controllers.
  Tune against them.
* **Holdout rooms** (`--rooms holdout`) confirm a change once it is
  decided on the training rooms after the present split. Never tune
  against them: a change adjusted until it passes there has seen them,
  and they no longer confirm anything. The report repeats the rule. They
  run their own realisations of sensor noise, window openings and
  weather, so they confirm a change on rooms and events the training
  runs never saw.
* **Never-trained holdout rooms** (`--rooms holdout-clean`) are the 15
  holdout rooms of the homes no split has trained on. Nine of the 26
  holdout rooms were training rooms under the split before this one
  (`rooms.TRAINED_BEFORE_THE_SPLIT`, DESIGN.md §8), and two more share
  their homes, so a change decided before the present split may have
  been tuned against them or their homes; only these 15 confirm it.
* **Gate rooms** (`--rooms gate`) are the regression gate's five training
  rooms, one per fifth.
* **Quintile rooms** (`--rooms quintiles`) are the five named measured
  rooms, `measured_p10` … `measured_p90`.

Under the matrix each controller's overall mean carries a 95 % interval,
and each controller is compared with the next one down: the difference
of the means, its interval, and `better`, `worse` or `not
distinguishable` (the interval holds zero). The bootstrap draws homes,
each with all its rooms, and scenarios. The comparison is paired, so a
room or scenario that is hard for both cancels out. `--compare A B` adds
any pair, overall and per dimension, and without `--controller` runs
only the compared controllers. DESIGN.md §9 gives the method and what a
verdict does not say.

Run `uv run python -m tests.benchmark.runner --help` for the full flag list.

## How to read the results

### What each dimension measures

The formulas and failure thresholds are in DESIGN.md §6; what follows
is how to read a score.

**comfort** — how close the room temperature stays to the setpoint:
discomfort beyond ±0.2 K over the scored phase, overshoot and, where
the scenario opens with a setpoint step, settling: the deviation beyond
the band until the setpoint next moves, weighed the more the later it
lies, so an error that closes right after the step costs little and one
that lingers costs fully. Each is measured against the best a
clairvoyant reference run reaches in it on the same scenario. A
controller that oscillates after it settled, or holds an offset, pays
for every hour of it, and a room that leaves the band again has not
settled.

| Score | What it means in practice |
|---|---|
| 1.00 | Matches the clairvoyant bound. |
| 0.90–0.99 | Excursions and settling times within a comfort margin a user wouldn't notice. |
| 0.70–0.90 | Noticeable temperature swings or a slow setpoint follow-through. |
| 0.50–0.70 | Clear comfort violations on the harder scenarios. |
| < 0.50 | Significant deviations, often a scenario the controller never converges on. |

**actuator** — what the controller costs the TRV's motor per day: the
valve travel (`Σ|Δu_pct|` over the run, divided by its length in days)
plus 2 % of travel for each motor start, a start being a change of the
position the valve holds. It is measured against the same cost of the
Oracle, the reference's run without foresight, whose travel counts at
most 1000 % a day and whose starts at most one per control tick (288 a
day). Both are offset by 200 % a day, and the score falls with the
logarithm of the ratio of the offset costs: each doubling of the cost
plus 200 % loses 0.20, and the score reaches 0 where that sum is 30
times the Oracle's cost plus 200 %. Against an idle Oracle a cost of
100 % a day loses 0.12 and 0 comes at 5800 %; against one at 1000 % a
day it comes at 35 800 %. Well above the floor the ratio is close to
that of the raw costs, so halving a controller's wear from 4000 % a day
shows almost as much as halving it from 400 %.

| Score | What it means in practice |
|---|---|
| 1.00 | As little actuator activity as the Oracle. |
| 0.80–1.00 | Healthy modulation: cost plus 200 % up to twice the Oracle's. |
| 0.60–0.80 | Detectable wear / battery drain on Zigbee TRVs: two to four times. |
| 0.40–0.60 | High wear; expect motor lifetime and battery hits: four to eight times. |
| < 0.40 | Pathological cycling: more than eight times the Oracle's cost plus 200 %. |

**energy** — heat the radiator delivered to the room beyond the heat of
the Oracle, against the heat that would warm the room 0.5 K and hold it
there over the run, which scores 0. Each kelvin of room temperature
costs about 6 % of the heating energy, so that is a small amount: a
controller that overshoots and over-heats loses a visible share of the
dimension. Heat below the Oracle's earns no extra credit: mostly it
means the room missed its setpoint, which comfort already scores, and a
controller cannot raise its energy score by leaving the room cold. It
follows the plant, not the command: a command that deadband or stiction
holds back adds no heat over a closed valve, however often it is sent.

| Score | What it means in practice |
|---|---|
| 1.00 | No more heat than the Oracle. |
| 0.75–1.00 | Extra heat of up to warming the room 0.125 K above its held state and holding it there, the wall's charge included. |
| 0.50–0.75 | Extra heat of warming it 0.125–0.25 K and holding it there. |
| 0.00 | Extra heat of warming it 0.5 K and holding it there, or more: 14 % above the Oracle's heat in the median training run. |

**overall** — profile-weighted sum. Defaults to `balanced`
(0.5·comfort + 0.3·actuator + 0.2·energy). Other profiles
(`comfort_first`, `longevity_first`, `energy_first`) re-weight; the
ranking can flip. Always check the per-dimension columns to see *why*
a controller wins.

**motor starts per day** and **radio writes per day** — reported with
`--per-scenario`. A motor start is a change of the position the valve
holds, after the actuator's deadband, hysteresis and quantisation, on
the whole-percent grid; it is scored, inside the actuator dimension. A
radio write is a changed command BT sends one TRV: the whole-percent
valve command, or the setpoint of an indirect TRV. It is the radio and
battery cost of a controller, which neither travel nor starts see, and
it is reported, not scored. Samples with an open window count no write
(BT switches the TRV off instead), and the offset modes show NaN: the
benchmark does not simulate the offset they write. Below the scenario
rows each table gives each controller's median, 90th percentile and
maximum; with `--seeds` each cell is the mean over the seeds.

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
* **Start**: every run starts with the room held at its first setpoint,
  the wall at rest and the valve at the holding command. Every
  controller has held the room for a day under the scenario's first
  inputs before the scenario starts, beginning with the holding valve
  handed over (DESIGN.md §7, *Start and length of a run*). Scenario
  times are wall clock and the same in every room.

The room sensor is the least certain part of that path. No measurement
of a real Zigbee sensor stands behind 0.02 K: it lies between the high-
and medium-repeatability modes of a Sensirion SHT3x (3σ = 0.04 / 0.08 K).
Air turbulence adds nothing a 90 s sensor body would pass on. How often
the sensor reports matters as much: Aqara documents reports on a 0.5 K
change or hourly, Sonoff's SNZB-02 defaults to about 0.2 K. Mean overall
score by noise and reporting threshold (balanced profile, the 29
scenarios that run in every room, in each of the 26 training rooms):

| σ | threshold | mpc_v2 | mpc_v2 learned | tpi | pid | mpc | heating_power | bangbang |
|---|---|---|---|---|---|---|---|---|
| 0.00 K | 0.1 K | 0.852 | 0.852 | 0.778 | 0.847 | 0.721 | 0.754 | 0.597 |
| **0.02 K** | **0.1 K** | **0.846** | **0.846** | **0.744** | **0.845** | **0.723** | **0.723** | **0.597** |
| 0.05 K | 0.1 K | 0.824 | 0.824 | 0.688 | 0.833 | 0.718 | 0.652 | 0.595 |
| 0.00 K | 0.5 K | 0.820 | 0.819 | 0.759 | 0.772 | 0.649 | 0.735 | 0.562 |
| 0.02 K | 0.5 K | 0.817 | 0.816 | 0.757 | 0.766 | 0.651 | 0.733 | 0.564 |
| 0.05 K | 0.5 K | 0.805 | 0.804 | 0.753 | 0.758 | 0.657 | 0.729 | 0.561 |

Bold is the default; the 0.5 K rows add an hourly report. TPI depends on
the noise most: on a noise-free 0.1 K sensor it scores 0.778, behind
PID's 0.847; at the default 0.02 K it falls to 0.744, and at 0.05 K to
0.688, behind PID and MPC v1. Its actuator score falls from 0.86 to 0.56
over those three rows, while PID's falls from 0.92 to 0.88. On a 0.5 K
sensor TPI scores 0.75–0.76 at every noise level, level with PID
(0.76–0.77). PID depends on the threshold: 0.83–0.85 on a 0.1 K sensor,
within 0.010 of MPC v2, and 0.76–0.77 on a 0.5 K sensor, where MPC v2
leads it by 0.05 and its actuator score falls to 0.82–0.87.
Read the ranking of TPI, PID, `heating_power` and MPC v2 as dependent on
the sensor. MPC v2 learns the sensor's reporting threshold from the steps
between readings, treats a repeated value as "still within that
threshold" rather than as a fresh measurement, and weighs valve moves
more heavily the coarser the threshold is, in proportion to it.

The `mpc_v2` column is MPC v2 after a single day of holding the room
before each scenario, and until MPC v2 has seen three steps it treats
the sensor as a 0.1 K one. A 0.5 K sensor in a steady room takes hours
to show three. The `mpc_v2 learned` column starts it with the threshold
already learned (`--learned-sensor`), which is where it stands once
enough steps are stored; they survive restarts. Learning it moves the
score by at most 0.001.

### Multi-TRV (`--multi-trv`)

Three radiators share one room state, each behind a TRV with its own
valve, and each TRV gets the controller's single output, as BT gives
every TRV of a group the same command by default. The TRVs here have no
maximum opening: BT holds each TRV's command to its own cap, so a 60 %
command reaches TRVs capped at 100 % and 30 % as 60 % and 30 %, which
the plant does not model.

The groups run in the rooms of `--rooms`, the same 26 training or 26
holdout rooms as the single-TRV matrix, on the scenarios that run in
every room, restarts included, from the same held start after the same
day of holding, on the scenario's wall clock. The room, its wall, its
flow temperature, its radiator time constant and its valve
characteristic are the fitted room's; a scenario that names a valve of
its own (S19, S20, S31) gives it to every TRV. How its radiator is split over
three TRVs is assumed (`multi_trv_plant.TRV_LAYOUTS`); the three
couplings add up to the room's, so the group gives the room what its
radiator gave:

- `symmetric`: three equal radiators.
- `asymmetric`: couplings 0.8, 1.0 and 1.2 thirds of the room's, heater
  gains 0.75, 1.0 and 1.25 times the room's.
- `heterogeneous`: three equal radiators, the middle TRV ignoring
  commands below 22 %. Where its first opening would overheat the room,
  no single command holds the setpoint. The run then starts from the
  state the last command below the deadband holds or from the one the
  deadband itself holds, whichever leaves the room nearer the setpoint.

Each layout prints its own matrix and headline, with a home × scenario
bootstrap interval, and `--compare` applies to each; with `--per-scenario`
it adds the motor starts per day, each TRV's averaged over the group,
and the radio writes per day, each TRV's own, since every TRV receives
the group command. The reference
(`IdealOracleAdapter`, DESIGN.md §3) plans every radiator's heat on its
own and commands each TRV on its own, the middle TRV of
`heterogeneous` either shut or past its deadband: more freedom than any
candidate has.

What it tests: does the controller's output shape *survive* radiators
that answer it differently? Overall mean over the 26 training rooms
with its 95 % interval, and the mean over the 15 never-trained holdout
rooms (`--rooms holdout-clean`). MPC v2 runs as production runs a group,
on the room model of its room size without an applied valve. The
`mpc_v2+large_room` row ran in the training rooms only.

| controller | symmetric [95 %] | asymmetric | heterogeneous | never-trained holdout, symmetric |
|---|---|---|---|---|
| `mpc_v2` | 0.843 [0.798, 0.887] | 0.842 | 0.849 | 0.849 |
| `pid` | 0.843 [0.796, 0.891] | 0.843 | 0.853 | 0.849 |
| `mpc_v2+large_room` | 0.836 [0.791, 0.882] | 0.835 | 0.838 | – |
| `tpi` | 0.743 [0.711, 0.775] | 0.744 | 0.763 | 0.748 |
| `heating_power` | 0.723 [0.689, 0.757] | 0.724 | 0.731 | 0.744 |
| `mpc` | 0.722 [0.683, 0.767] | 0.722 | 0.729 | 0.743 |
| `default` | 0.700 [0.668, 0.732] | 0.700 | 0.681 | 0.711 |
| `no_calibration` | 0.616 [0.587, 0.652] | 0.616 | 0.628 | 0.627 |
| `bangbang` | 0.594 [0.504, 0.687] | 0.593 | 0.606 | 0.601 |

In the symmetric and asymmetric layouts every controller scores within
0.005 of its single-TRV score. MPC v2 and PID cannot be told apart in
any layout (symmetric: +0.000 [−0.022, +0.020] for MPC v2;
`heterogeneous`: −0.003 [−0.024, +0.016]), and both are ahead of TPI
(symmetric: MPC v2 +0.100 [+0.068, +0.131], PID +0.100 [+0.064,
+0.137]). The never-trained holdout rooms give the same verdicts: PID
and MPC v2 not distinguishable (symmetric: +0.000 [−0.027, +0.030] for
MPC v2), both ahead of TPI (symmetric: MPC v2 +0.101 [+0.059, +0.162],
PID +0.101 [+0.040, +0.174]). `Large` and `Auto` cannot be told apart
in any layout (symmetric: −0.007 [−0.020, +0.003]). Per dimension PID
moves the valves least of the three: it is ahead of MPC v2 in actuator
(symmetric: +0.053 [+0.029, +0.082]) and of TPI (+0.169 [+0.121,
+0.218]), while MPC v2 is ahead in energy (+0.036 [+0.017, +0.055]). The deadband of `heterogeneous` helps TPI most (+0.020 against
`symmetric`) and costs `default` most (−0.019).

The room is one node, so the plant cannot show a TRV in a colder part of
the room. BT offers a split of the opening by the TRVs' own readings as
the opt-in group option *Split the valve opening by each TRV's own
temperature*. `--multi-trv` does not run it, since a single room node
cannot show the case it is meant for; the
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
controller's absolute behaviour in production. MPC v2 gets no applied
valve, as production passes none for a room with several TRVs.

The rooms are synthetic, have two zones and are not fitted to a measured
room: they are assumed, the report says so first, and they rank no
controller. Read the table as where the split can pay off. Whether a real room
gets there takes a reference sensor in each part of the room.

### Known flow temperature (`mpc_v2+flow_temperature`)

MPC v2 with its plant model set to the scenario plant's `T_water`, as if it
were given the nominal flow temperature. The plain `mpc_v2` row models
65 °C, as the integration does. Each fitted room runs the flow
temperature its clamps measured (40.6–72.3 °C, DESIGN.md §8), so the two
rows differ in the rooms as well as on the heat-source plants. On S39
and S40 the heating curve moves the real flow temperature around the
nominal 35 °C; of the controllers only `mpc_v2+flow_sensor` and the
reference see that movement.

### Flow temperature sensor (`mpc_v2+flow_sensor`)

MPC v2 as it ships with a flow temperature sensor configured: the
scenario's flow temperature runs through production's `FlowReference`,
which models it relative to its three-day mean. The sensor only matters
where the flow temperature moves, on S39 and S40. Everywhere else the row
equals `mpc_v2`, so the results table leaves it out.

### Service runs (`service_runner`)

```sh
uv run python -m tests.benchmark.service_runner \
    --controller mpc_v2 --controller mpc --seeds 3
```

It runs in the training rooms unless `--rooms` or `--plant` says
otherwise. Its headline gives each controller's mean over the measured
rooms with a 95 % interval from a bootstrap over the rooms, compares
adjacent ranks, and takes `--compare A B` as the runner does.

A scenario run scores one event after a single day of holding the room.
A service run keeps one controller in one room for days, so what a
controller learns on one day, such as MPC v1's learned room, carries
into the next. Each day is scored against the
reference's runs on the same day, as a run of its own (DESIGN.md §3). A
day is 86400 s in every room, and the run starts held at the first
setpoint, as a scenario does.

Two scenarios live in `service_scenarios.py`, outside the scenario
library. Both start at 18 °C and keep 21 °C from 06:00 to 22:00 and
18 °C otherwise:

* `setback_sine`: the outdoor temperature swings 0 ± 4 °C once a day.
* `winter_weather`: S37's synthetic winter weather with its sun, and a
  window open from 08:00 to 08:15 every day.

`--days` defaults to 14. The example above, two requested controllers
with three seeds each in the 26 training rooms, plus TPI, PID and the
four reference runs, takes about four minutes with 12 workers
(`--jobs`) on a 14-core machine; service runs are not cached. The tests
run one or two days; the sweep itself is not in CI.

The report prints, per controller and room:

* the overall score on day 1, days 2–3, days 4–7 and days 8–14
  (`--per-day` adds every day);
* the hours from 10:00 to 22:00: mean |room − setpoint|, the swing
  (largest minus smallest error) and the valve travel per 12 h;
* the headline: the mean days 8–14 score over the measured rooms with
  equal weights and its 95 % interval from a bootstrap over the rooms,
  ranked by that mean, then each controller against the next one down;
  the bootstrap draws the rooms' homes. Each room's regret is the better of
  TPI and PID in that room minus the controller's score, and the room
  with the largest regret is named; `!` marks a regret above 0.05
  (`--regret-threshold`) and never changes the order. TPI and PID run in
  every service run for this, requested or not, and alone when no
  controller is requested. Without `--plant` the
  rooms are the training rooms (`--rooms` picks another set); a room added
  with `--plant underfloor` follows in a block of its own marked
  "(assumed)", in the measured order, and ranks nothing.

`--restart-at-day N` restarts every controller at day N from what it
persists.

`setback_sine`, 14 days, three seeds, mean over the training rooms. A
service day scores no settling: it opens at midnight, between the
setpoint's moves.

| controller | days 8–14 [95 %] | day 1 | 10–22 h, days 8–14: mean \|error\| / swing / travel per 12 h |
|---|---|---|---|
| `pid` | 0.674 [0.646, 0.715] | 0.705 | 0.42 K / 0.62 K / 93 % |
| `mpc_v2` | 0.667 [0.641, 0.707] | 0.688 | 0.40 K / 0.52 K / 153 % |
| `mpc_v2+large_room` | 0.657 [0.631, 0.699] | 0.679 | 0.41 K / 0.57 K / 182 % |
| `tpi` | 0.610 [0.592, 0.636] | 0.615 | 0.70 K / 0.40 K / 233 % |

PID and MPC v2 cannot be told apart (+0.007 [−0.001, +0.016] for PID);
both are `better` than TPI (MPC v2 +0.057 [+0.038, +0.078], PID
+0.064 [+0.044, +0.087]). The service scores sit below the scenario
matrix because each day brings two setpoint changes that the
clairvoyant reference heats ahead of.

`Auto` keeps its room model fixed. A room model fitted to each room's
recorded heating and cooling (an RC2 fit with a held-out check, run every
six hours once 240 samples are buffered) takes the slow wall of a
measured RC3 room for the room itself: on the earlier weighting of valve
moves it was accepted in 25 of the 26 rooms, in the median after 2.7
days, and put the room time constant on its 2000 min bound in 15. MPC
v2, which plans one hour ahead, swings the room on that slow model. Run
on every fit it accepted, MPC v2 with the present weighting scored 0.601
on days 8–14 against 0.669 on the fixed model, a difference of −0.067
[−0.100, −0.033], better by more than 0.01 in no room and worse by more
than 0.03 in 15. Planning four hours ahead (48 steps of 5 min, a weight
of 800 against valve moves) did not help either: 0.599 against 0.666 on
the fixed model. The fit no longer ships and no longer runs here. In
`ideal_139_kitchen1315`, the room with the least headroom, no fit was
accepted: its valve stays open while the room rises 0.3 K, too little
for a heat-up segment.
PID scores highest on day 1 and moves the valve least, 87 % per 12 h
on day 1 and 93 % on days 8–14, against MPC v2's 117 % and 153 %;
MPC v2 holds the room a little closer. On days 8–14 PID scores best in
14 of the 26 rooms, MPC v2 in 7 and TPI in 3, and two rooms tie between
MPC v2 and PID: `ideal_96_livingroom997` and `ideal_139_kitchen1315`,
the room with the least headroom, where both score 1.000 because the
reference saturates there.

### Indirect TRVs (`pid+indirect_trv`, `tpi+indirect_trv`, `mpc+indirect_trv`, `mpc_v2+indirect_trv`)

A wrapper that mediates the controller's valve-% intent through an
offset-mode TRV (Tado, Bosch BTH-RA, Sonoff TRVZB offset-mode, Tuya
TS0601). The TRV runs its own internal P-loop and only accepts a
quantised setpoint; the score reflects what physically reaches the room,
not what the controller intended. While a window is open, or when the
controller stands down, the wrapper closes the valve instead of mapping
a zero intent onto a setpoint, as BT turns the TRV off.

Each row aggregates the four vendor presets × all single-TRV scenarios
in each room of the set; `--controller tpi+indirect_tado` and the like
run one preset. The vendor parameters are heuristic operating points based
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
estimate, and it moves the ranking (mean over the training rooms). MPC
v2 leads behind Bosch, Sonoff and Tuya at every fraction, by as little
as 0.003 on Bosch at 0.2; behind Tado it leads at 0.05, by 0.001, and
PID leads at 0.1 and 0.2, by 0.004 and 0.006. Of the other four, PID
leads behind Tado, Bosch and Tuya at every fraction; behind Sonoff
`heating_power` leads them at 0.05 and 0.1 and PID at 0.2. Absolute
scores move by up to 0.108 between 0.05 and 0.2, MPC v2 behind a Tado
the most.
The older `"heuristic"` and `"inversion"` mappings remain selectable.

The TRV's motor follows the opening its loop wants only once that lies
5 % of the stroke away, a close or a full opening at once
(`motor_deadband_percent`, one value for every preset and for the offset
modes; DESIGN.md §8). The setpoint BT sends is what the radio writes
count.

`reports_valve_position` decides what the inner controller gets as the
previous valve: off (the default for all four presets), its own
previous command; on, the opening the TRV actually chose, which Better
Thermostat reads from a `valve_position` attribute on the TRV's climate
entity.

### Edge cases (`--dead-time-s`, `--radiator-scale`, `--quick-opening-valve`)

The fitted rooms run a motorised valve on a heat source that is always
ready. Three flags lay one installation the controller cannot see over
every room of the run, at a level a datasheet or a field study supports
(`edge_cases.py` names the sources):

* `--dead-time-s S` delays every valve command by `S` seconds more. A
  thermoelectric actuator waits 1 to 2 min and strokes for 3 to 4.5 min;
  a boiler's anti-cycling lock holds the burner off for up to 13 min, a
  heat pump's start limit for up to 20 min.
* `--radiator-scale F` multiplies the radiator's output. Radiators in
  existing houses give 0.5 to 4.5 times the room's design heat load, 1 to
  6 times within one house.
* `--quick-opening-valve` replaces the room's valve with a thermostatic
  insert's curve, which passes most of the flow in the first fifth of the
  lift (`1 − (1 − x)⁴`); the room keeps its deadband and quantisation.

The reference runs on the changed plant and valve too, so a score stays
relative to what the room allows. The flags combine;
`--dead-time-s` does not combine with `--multi-trv`, whose TRV group has
no valve delay. Under the training
rooms, MPC v2 and PID score:

| Edge case | `mpc_v2` | `pid` | `mpc_v2 − pid` |
|---|---|---|---|
| none | 0.846 | 0.845 | +0.000 [−0.021, +0.020] |
| dead time 120 s | 0.841 | 0.835 | +0.006 [−0.017, +0.027] |
| dead time 300 s | 0.829 | 0.819 | +0.010 [−0.013, +0.032] |
| dead time 1200 s | 0.706 | 0.715 | −0.009 [−0.043, +0.016] |
| radiator ×0.5 | 0.909 | 0.921 | −0.012 [−0.021, −0.004] |
| radiator ×2 | 0.789 | 0.738 | +0.051 [+0.015, +0.079] |
| radiator ×4 | 0.672 | 0.598 | +0.074 [+0.028, +0.111] |
| quick-opening valve | 0.807 | 0.761 | +0.046 [+0.018, +0.078] |

MPC v2 assumes a valve dead time of 300 s
(`ASSUMED_VALVE_DEAD_TIME_S`) and predicts over the commands still in
flight; a dead time costs it about as much as PID, and the two cannot be told
apart up to 1200 s. An oversized radiator and the quick-opening valve
put MPC v2 ahead, an undersized radiator PID. An undersized radiator
raises both scores: the valve stands open longer, and the reference
cannot do better either.

### Limitations

[DESIGN.md §10](DESIGN.md#10--what-not-to-conclude) lists what a result
does not say: it is a simulation, the reference cheats, the weights are
opinionated, energy scores over-heating only, and a tuned controller has
seen the training rooms. Beyond those:

* **The price of a motor start, the TRV's motor deadband and the
  discomfort threshold move the ranking.** DESIGN.md §6 shows by how
  much. The deadband, an unmeasured 5 %, moves `default` by up to 0.031
  and `no_calibration` by up to 0.028.
* **The scenario library doesn't cover everything.** Notable
  omissions: multi-zone thermal coupling outside the valve split sweep,
  occupancy schedules, photovoltaic-driven setpoint shifts, HVAC
  topologies beyond radiator + boiler / heat pump.
* **Indirect-TRV presets are heuristic.** Vendor params reflect
  user-reported behaviour, not bench measurements. The wrapper itself
  is approximate (it ignores actual firmware quirks like Sonoff's
  pre-FW 1.3 deadband, which lives in the direct-valve actuator
  profile instead).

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
calls it before the first step. An adapter whose state carries the valve
that holds the room, as a PID's integral does, offers
`adopt_holding_valve(valve_percent: float)`: every run starts with the
room held at its setpoint, and the runner hands the holding valve over
before the day of holding that precedes the scenario.

Register it in the `runner.ADAPTER_FACTORIES` dict literal, importing
the adapter at the top of `runner.py` and naming it only in its factory:

```python
"my": MyAdapter,
```

The cache reads the literal: its runs are keyed on the adapter's module
and what that imports. A label added at runtime, or one whose factory is
replaced at runtime, bypasses the cache: its runs are simulated every
time and never stored.

Existing wrappers under `adapters/` (`mpc_adapter`, `pid_adapter`,
`tpi_adapter`) serve as templates; `mpc_v2_production_adapter` shows how
an adapter runs a production path cycle by cycle.

## Adding a scenario

A scenario is a `ScenarioConfig` literal in `scenarios.py`:

```python
SXX_MY_SCENARIO = ScenarioConfig(
    name="SXX_my_scenario",
    description="...",
    duration_minutes=24 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.step(30 * 60.0, 20.0, 21.0),
    outdoor_schedule=schedules.constant(5.0),
    transient_start_s=30 * 60.0,
)
```

Add the constant to the `ALL_SCENARIOS` dict at the bottom of the file.
A scenario on `DEFAULT_ROOM` runs in each room of the set; one that sets a
plant of its own (built on `PROFILE_MEASURED_P50`, as the heat-source
variants in `plant.py` are) runs on that plant alone. Times are wall
clock and the same in every room. The run starts from the steady state
that holds the first setpoint, after the controller has held it for a
day; `initial_room_temperature` holds the room at another temperature
and starts the controller cold, without that day. A scenario about
settling has to outlast the settling of the reference's run without
foresight in every measured room twice over (DESIGN.md §7, *Start and length of a run*;
`test_wall_clock_scenarios.py` checks it).
Schedule shape generators (`step`, `ramp`, `pulse`, `piecewise_step`,
`sinus_diurnal`, `stochastic_windows`, `solar_trapezoid`) live in
`schedules.py`.

## Module layout

```text
tests/benchmark/
├── plant.py              RC2 / RC3 thermal plant, named measured rooms, heat-source variants
├── rooms.py              The 56 fitted rooms, their training / holdout split and the gate's rooms
├── multi_trv_plant.py    N parallel radiators sharing one room, TRV layouts
├── multi_zone_plant.py   One radiator per air zone, zones exchanging heat
├── sensor.py             Room sensor (lag, resolution, reporting, faults) + TRV sensor
├── input_stage.py        BT's acceptance gate, EMA and slope of the room temperature
├── actuator.py           Linear / threshold / quadratic / equal-percentage / quick-opening flow
├── edge_cases.py         Dead time, radiator size and valve curve laid over every room
├── schedules.py          Setpoint / outdoor / disturbance schedule builders
├── scenarios.py          ScenarioConfig library
├── weather/              Synthetic AR(1) outdoor + solar generator
├── metrics.py            Comfort, actuator, energy metrics from a time series
├── scoring.py            0..1 dimension scores + UserProfile weighting
├── reporter.py           Score-matrix and headline rendering
├── bootstrap.py          Intervals and paired comparisons over rooms and scenarios
├── adapters/             Controller adapters; oracle.py is the reference
├── runner.py             CLI entry point
├── multi_trv_runner.py   Drives a TRV group from its held start
├── multi_zone_runner.py  Sweeps the valve split over multi-zone rooms
├── service_scenarios.py  Multi-day scenarios for the service runs
├── service_runner.py     Keeps one controller for days and scores each day
├── plant_fit/            Cooling-window fit demo + synthetic dataset generator
└── tests/                Unit tests
```

## Where the rooms come from

The rooms are RC3 fits to radiator-heated rooms of the IDEAL Household
Energy Dataset (Pullinger et al. 2021, Scientific Data 8:146;
doi:[10.7488/ds/2836](https://doi.org/10.7488/ds/2836)), licensed
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). `rooms.py`
lists the fitted parameters of all 56 and what each radiator's pipe
clamps measured; the five named measured rooms reproduce one fifth of
them each, with an assumed radiator.
[DESIGN.md §8](DESIGN.md#measured-rooms) gives the method, the filters,
the parameters, the split and the limits.

## Plant-fit demo

`plant_fit/fit_plant.py` demonstrates deriving an RC2 time constant from a
recorder-style temperature export; it is not how the measured rooms were
fitted. It finds natural cooling phases and fits
`T(t) = T_outdoor + (T0 − T_outdoor) · exp(−t/τ)` per window.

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
uv run pytest tests/benchmark/tests              # unit tests, about 30 s
uv run pytest tests/benchmark/tests --run-slow -n auto
```

Tests that run longer than a second, simulating many or long
scenarios, most of them against the clairvoyant reference, are marked
`slow` and run only with `--run-slow`; together they take about 40 CPU
minutes. The regular test run and CI skip them, so run them when
changing a controller, the plant, the reference or the scoring. A test
that runs one scenario once stays in the regular run.

`tests/test_regression_gate.py` (slow) runs `mpc`, `mpc_v2`, `pid`, `tpi` and
`default` over five scenarios in each of the five gate
rooms (about a minute) and holds each controller's mean score per
dimension above a floor recorded in `_FLOORS`, about 0.02 below the
current value. A floor more than 0.04 below the measured mean
fails as well, and the message names the value to record. A change that
moves a controller therefore updates `_FLOORS` in the same pull request,
downward with a reason or upward to lock in the gain.
