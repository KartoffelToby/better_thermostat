# Calibration Controller Benchmark

Pure-simulation comparison framework for Better Thermostat's calibration
controllers (`mpc_v2`, `mpc`, `pid`, `tpi`) against reproducible thermal-dynamics
scenarios in rooms fitted to measured homes. No Home Assistant runtime and
no hardware; the rooms are parameter sets fitted to 40 rooms of 20 homes,
and every result is a deterministic function of code + seeds.

This README covers *running* the benchmark and *reading* its output. For
*why* it is designed this way — the simulation approach, the oracle
normalisation, the scenario taxonomy, and the metric/scoring rationale —
see [`DESIGN.md`](DESIGN.md).

## Quick start

```sh
uv run python -m tests.benchmark.runner
```

runs every scenario in each of the 20 training rooms (see
[Rooms, holdout and intervals](#rooms-holdout-and-intervals)) and prints
a controller × dimension score matrix, the mean over the rooms, followed
by each controller's overall mean with its 95 % interval and a comparison
of each controller with the one ranked next below it.
[Results](#results) gives the current numbers.

The single-TRV runs spread over one worker process per CPU (`--jobs`);
the full default run takes about eight minutes on 14 cores, the same in
the holdout rooms.

## Common runs

| Command | What it shows |
|---|---|
| `uv run python -m tests.benchmark.runner` | All controllers × all scenarios × the 20 training rooms (default) |
| `uv run python -m tests.benchmark.runner --compare mpc_v2 pid` | Only the two controllers, with their difference, its interval and a verdict |
| `uv run python -m tests.benchmark.runner --rooms holdout` | The 20 holdout rooms, to confirm a change decided on the training rooms; never tune against them |
| `uv run python -m tests.benchmark.runner --rooms quintiles --per-room` | The five named measured rooms, one column each |
| `uv run python -m tests.benchmark.runner --controller mpc --scenario S01_setpoint_step_small` | One controller × one scenario |
| `uv run python -m tests.benchmark.runner --profile longevity_first` | Re-weight toward actuator wear |
| `uv run python -m tests.benchmark.runner --per-scenario` | Add per-scenario detail table |
| `uv run python -m tests.benchmark.runner --per-scenario --seeds 5` | Average every cell over five sensor-noise seeds, plus each cell's spread |
| `uv run python -m tests.benchmark.runner --multi-trv` | Add multi-TRV matrices (parallel radiators sharing one room) |
| `uv run python -m tests.benchmark.runner --plant measured_p90` | Every scenario on one plant (`measured_p10` … `measured_p90`, `underfloor`, a fitted room such as `ideal_65_hall731`; `all` for every named one) |
| `uv run python -m tests.benchmark.runner --plant-sweep --rooms quintiles` | The rooms of the set with the default sensor in every scenario and an equal-percentage valve, one matrix per room |
| `uv run python -m tests.benchmark.service_runner` | Two weeks of service in each training room, scored day by day ([Service runs](#service-runs-service_runner)) |
| `uv run python -m tests.benchmark.runner --report-threshold 0.5 --heartbeat-s 3600 --learned-sensor` | A sensor that reports on a 0.5 K change or hourly, with MPC v2 past its first days |

## Results

The default run and `--rooms holdout`, balanced profile, one noise seed.
Each score is the mean over 20 rooms × 38 scenarios; the intervals are
the runner's 95 % intervals over rooms and scenarios. Comfort is measured
against the clairvoyant bound, actuator and energy against the
reference's run without foresight, `ideal_oracle`, which therefore
scores 1.0 there (DESIGN.md §3).

| controller | overall, training [95 %] | comfort | actuator | energy | overall, holdout [95 %] |
|---|---|---|---|---|---|
| `ideal_oracle` | 0.921 [0.887, 0.952] | 0.842 | 1.000 | 1.000 | 0.919 [0.884, 0.951] |
| `mpc_v2+prior480` | 0.818 [0.783, 0.853] | 0.824 | 0.691 | 0.995 | 0.818 [0.782, 0.854] |
| `mpc_v2+prior480+flow_temperature` | 0.799 [0.764, 0.836] | 0.821 | 0.633 | 0.995 | 0.799 [0.764, 0.836] |
| `pid` | 0.793 [0.743, 0.840] | 0.798 | 0.654 | 0.989 | 0.789 [0.738, 0.836] |
| `mpc_v2+cold_start` | 0.724 [0.674, 0.772] | 0.795 | 0.430 | 0.986 | 0.716 [0.667, 0.765] |
| `mpc_v2` | 0.722 [0.673, 0.770] | 0.793 | 0.426 | 0.986 | 0.715 [0.665, 0.763] |
| `mpc_v2+flow_temperature` | 0.708 [0.663, 0.754] | 0.789 | 0.390 | 0.986 | 0.701 [0.654, 0.749] |
| `tpi` | 0.690 [0.651, 0.728] | 0.707 | 0.468 | 0.981 | 0.690 [0.653, 0.727] |
| `no_calibration` | 0.680 [0.657, 0.705] | 0.369 | 0.988 | 0.997 | 0.675 [0.653, 0.700] |
| `pid+indirect_trv` | 0.675 [0.629, 0.719] | 0.774 | 0.308 | 0.978 | 0.665 [0.620, 0.708] |
| `default` | 0.647 [0.614, 0.679] | 0.426 | 0.779 | 1.000 | 0.648 [0.615, 0.682] |
| `tpi+indirect_trv` | 0.646 [0.609, 0.683] | 0.745 | 0.277 | 0.953 | 0.637 [0.602, 0.673] |
| `mpc` | 0.637 [0.603, 0.670] | 0.771 | 0.175 | 0.994 | 0.630 [0.599, 0.662] |
| `mpc_v2+indirect_trv` | 0.632 [0.590, 0.672] | 0.765 | 0.183 | 0.974 | 0.625 [0.583, 0.666] |
| `linear_p` | 0.624 [0.583, 0.664] | 0.515 | 0.554 | 1.000 | 0.628 [0.587, 0.669] |
| `aggressive` | 0.623 [0.589, 0.653] | 0.811 | 0.067 | 0.985 | 0.622 [0.589, 0.654] |
| `heating_power+indirect_trv` | 0.622 [0.590, 0.653] | 0.762 | 0.139 | 0.996 | 0.618 [0.585, 0.652] |
| `heating_power` | 0.617 [0.574, 0.659] | 0.656 | 0.296 | 1.000 | 0.617 [0.577, 0.658] |
| `mpc+indirect_trv` | 0.613 [0.581, 0.643] | 0.765 | 0.111 | 0.988 | 0.607 [0.576, 0.639] |
| BangBang | 0.559 [0.522, 0.596] | 0.651 | 0.143 | 0.951 | 0.554 [0.515, 0.595] |

A `*+indirect_trv` row is the mean over the four vendor presets (see
[Indirect TRVs](#indirect-trvs-pidindirect_trv-tpiindirect_trv-mpcindirect_trv-mpc_v2indirect_trv)).

Differences between neighbours and between the production modes, with
the interval of the difference (paired over rooms and scenarios) and the
verdict. Every verdict is the same in the holdout rooms; the holdout
difference is in the last column.

| comparison | training: difference [95 %] | verdict | holdout difference |
|---|---|---|---|
| `mpc_v2+prior480` − `pid` | +0.025 [−0.009, +0.063] | not distinguishable | +0.029 |
| `pid` − `mpc_v2` | +0.071 [+0.037, +0.107] | better | +0.074 |
| `pid` − `tpi` | +0.103 [+0.047, +0.158] | better | +0.098 |
| `mpc_v2` − `tpi` | +0.032 [−0.024, +0.088] | not distinguishable | +0.024 |
| `mpc_v2` − `mpc_v2+cold_start` | −0.002 [−0.005, +0.001] | not distinguishable | −0.002 |
| `mpc_v2+prior480` − `mpc_v2+prior480+flow_temperature` | +0.019 [+0.005, +0.037] | better | +0.019 |
| `mpc_v2` − `mpc_v2+flow_temperature` | +0.013 [+0.003, +0.026] | better | +0.013 |
| `tpi` − `default` | +0.043 [+0.012, +0.074] | better | +0.042 |
| `tpi` − `mpc` | +0.053 [+0.020, +0.084] | better | +0.060 |
| `default` − `mpc` | +0.010 [−0.015, +0.034] | not distinguishable | +0.017 |
| `mpc` − `heating_power` | +0.020 [−0.009, +0.049] | not distinguishable | +0.013 |
| `heating_power` − BangBang | +0.058 [+0.013, +0.105] | better | +0.063 |

Per dimension, PID moves the valve less than TPI (actuator +0.186
[+0.061, +0.303]) and MPC v2 as it ships (+0.227 [+0.130, +0.327]),
while TPI and MPC v2 cannot be told apart there (+0.041 [−0.085,
+0.163]). In comfort PID and MPC v2 cannot be told apart (+0.005
[−0.008, +0.021]) and both lead TPI. MPC v2 on the fixed prior is ahead
of PID in comfort (+0.025 [+0.010, +0.043]), not in actuator (+0.037
[−0.062, +0.144]). Energy scores 0.95 or more for every controller and
separates almost nothing: no difference among PID, TPI and MPC v2 is
distinguishable.

Each scenario draws its sensor noise from a fixed seed, so every run is
reproducible. A single seed is one realisation, though. Across five seeds
(`--seeds 5`) the means of `mpc_v2`, `mpc_v2+prior480`, `tpi`, `pid`,
`mpc`, `heating_power` and BangBang move by at most 0.008 (`pid`), but a
single room × scenario cell moves by up to 0.68 (BangBang on S11 in
`ideal_62_bedroom708`), and the better of two of them changes between
seeds in 1959 of 15960 cell × pair comparisons. Averaged over the five
seeds, every verdict among these seven stays the same. Read the matrix
from one seed; read `--per-scenario` with `--seeds`, and a difference
between two controllers from its interval.

### Anchor points

* **`ideal_oracle`** — the reference's run without foresight. It scores
  1.0 in actuator and energy by construction; in comfort it is measured
  against the clairvoyant bound like every candidate, and stays below 1.0
  wherever foresight helps.
* **BangBang** — the noise floor, a deliberately naive on/off
  controller. `heating_power`, `aggressive`, `linear_p` and the vendor
  wrappers of MPC v1 and `heating_power` sit within 0.07 above it;
  anything there has a clear weakness in at least one dimension.
* **Production controllers.** PID leads the modes a new installation
  gets; MPC v2 as it ships and TPI follow and cannot be told apart from
  each other. MPC v2 on the fixed 480 min prior (`mpc_v2+prior480`), a
  start a new installation does not get, is level with PID (see
  [MPC v2 as it ships](#mpc-v2-as-it-ships-mpc_v2)).
* **Read the columns, not the overall alone.** `no_calibration` scores
  level with TPI on a still valve (actuator 0.99) while it leaves the
  room cold (comfort 0.37); `aggressive` gets near BangBang the other way
  round, with comfort 0.81 and actuator 0.07.

Rule of thumb: when a controller scores well below the reference, look at
which dimension column dropped. A 0.80 comfort with 0.20 actuator means
the controller tracks the setpoint by thrashing the valve.

## Rooms, holdout and intervals

The rooms are fitted to the IDEAL dataset and split once, by home, into
training and holdout rooms; DESIGN.md §8 gives the population, the
excluded rooms and the split.

* **Training rooms** (`--rooms train`, the default) rank the controllers.
  Tune against them.
* **Holdout rooms** (`--rooms holdout`) confirm a change once it is
  decided on the training rooms. Never tune against them: a change
  adjusted until it passes there has seen them, and they no longer
  confirm anything. The report repeats the rule.
* **Gate rooms** (`--rooms gate`) are the regression gate's five training
  rooms, one per fifth.
* **Quintile rooms** (`--rooms quintiles`) are the five named measured
  rooms, `measured_p10` … `measured_p90`.

Under the matrix each controller's overall mean carries a 95 % interval,
and each controller is compared with the next one down: the difference
of the means, its interval, and `better`, `worse` or `not
distinguishable` (the interval holds zero). The comparison is paired, so
a room or scenario that is hard for both cancels out. `--compare A B`
adds any pair, and without `--controller` runs only the compared
controllers. DESIGN.md §9 gives the method and what a verdict does not
say.

Run `uv run python -m tests.benchmark.runner --help` for the full flag list.

## How to read the results

### What each dimension measures

The formulas and failure thresholds are in DESIGN.md §6; what follows
is how to read a score.

**comfort** — how close the room temperature stays to the setpoint:
discomfort beyond ±0.2 K over the scored phase, overshoot and settling
time, each measured against the best a clairvoyant reference run reaches
in it on the same scenario. A controller that oscillates after it
settled, or holds an offset, pays for every hour of it.

| Score | What it means in practice |
|---|---|
| 1.00 | Matches the clairvoyant bound. |
| 0.90–0.99 | Excursions and settling times within a comfort margin a user wouldn't notice. |
| 0.70–0.90 | Noticeable temperature swings or a slow setpoint follow-through. |
| 0.50–0.70 | Clear comfort violations on the harder scenarios. |
| < 0.50 | Significant deviations, often a scenario the controller never converges on. |

**actuator** — valve travel per day (`Σ|Δu_pct|` over the run, divided
by its length in days) beyond that of the Oracle, the reference's run
without foresight, against a floor of 200 % a day where the Oracle
barely moves the valve.

| Score | What it means in practice |
|---|---|
| 1.00 | As little actuator activity as the Oracle. |
| 0.70–1.00 | Healthy modulation. |
| 0.40–0.70 | Detectable wear / battery drain on Zigbee TRVs. |
| 0.20–0.40 | High wear; expect motor lifetime and battery hits. |
| < 0.20 | Pathological cycling (BangBang territory). |

**energy** — heat the radiator delivered to the room beyond the heat of
the Oracle. Heat below the Oracle's earns no extra credit: mostly it
means the room missed its setpoint, which comfort already scores. It
follows the plant, not the command: a command that deadband or stiction
holds back adds no heat over a closed valve, however often it is sent.
Overshoot costs little here, since 0.3 K above the setpoint raises the
losses by only a few per cent, so every controller lands between 0.95
and 1.00 and the dimension separates little.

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
score by noise and reporting threshold (balanced profile, 38 scenarios in
each of the 20 training rooms):

| σ | threshold | mpc_v2 | mpc_v2 learned | mpc_v2+prior480 | tpi | pid | mpc | heating_power | bangbang |
|---|---|---|---|---|---|---|---|---|---|
| 0.00 K | 0.1 K | 0.733 | 0.733 | 0.841 | 0.791 | 0.793 | 0.640 | 0.717 | 0.559 |
| **0.02 K** | **0.1 K** | **0.722** | **0.722** | **0.818** | **0.690** | **0.793** | **0.637** | **0.617** | **0.559** |
| 0.05 K | 0.1 K | 0.762 | 0.763 | 0.781 | 0.598 | 0.743 | 0.630 | 0.555 | 0.560 |
| 0.00 K | 0.5 K | 0.722 | 0.746 | 0.836 | 0.769 | 0.661 | 0.575 | 0.673 | 0.522 |
| 0.02 K | 0.5 K | 0.724 | 0.738 | 0.829 | 0.764 | 0.628 | 0.574 | 0.665 | 0.521 |
| 0.05 K | 0.5 K | 0.687 | 0.704 | 0.810 | 0.748 | 0.571 | 0.581 | 0.650 | 0.522 |

Bold is the default; the 0.5 K rows add an hourly report. TPI depends on
the noise most: on a noise-free 0.1 K sensor it scores 0.791, level with
PID and ahead of MPC v2 as it ships; at the default 0.02 K it falls to
0.690, and at 0.05 K to 0.598, behind PID, MPC v2 and MPC v1. Its
actuator score falls from 0.81 to 0.16 over those three rows. On a 0.5 K
sensor it scores 0.75–0.77 at every noise level, ahead of PID and of MPC
v2 as it ships in every 0.5 K row. PID depends on the threshold: 0.79
on a 0.1 K sensor without noise or with the default, 0.57–0.66 on a
0.5 K sensor, where its actuator score falls to 0.18–0.38.
Read the ranking of TPI, PID, `heating_power` and MPC v2 as dependent on
the sensor. MPC v2 learns the sensor's reporting threshold from the steps
between readings, treats a repeated value as "still within that
threshold" rather than as a fresh measurement, and weighs valve moves
more heavily the coarser the threshold is. A noisy 0.1 K sensor reports
uneven steps and so counts as somewhat coarser, which is why 0.05 K of
noise gains MPC v2 0.040 here while it costs TPI 0.092. MPC v2 on the
fixed 480 min prior leads in every row.

The `mpc_v2` column is MPC v2 after a single day of holding the room
before each scenario, with nothing else learned, and until MPC v2 has
seen three steps it treats the
sensor as a 0.1 K one. A 0.5 K sensor in a steady room takes hours to
show three. The `mpc_v2 learned` column starts every target bucket with
the threshold already learned (`--learned-sensor`), which is where it
stands once enough steps are stored; they survive restarts. On a 0.1 K
sensor the two columns agree; on a 0.5 K sensor the learned threshold
gains MPC v2 0.014–0.024, not enough to reach TPI. On a 1.0 K sensor with
an hourly report, MPC v2 scores 0.715 on its first day and 0.739
learned, TPI 0.747 (mean of three seeds). On the fixed 480 min prior
MPC v2 scores 0.820 and 0.817 there. S05, a 1 K setpoint step on
underfloor heating, which the sensor cannot show, scores 0.92 and 0.86
on the prior, 0.82 and 0.91 as MPC v2 ships, and 0.71 for TPI.

### Multi-TRV (`--multi-trv`)

Parallel radiators share one room state, and each gets the controller's
single output u, as BT gives every TRV of a group the same command by
default. The
TRVs here have no maximum opening: BT holds each TRV's command to its
own cap, so a 60 % command reaches TRVs capped at 100 % and 30 % as
60 % and 30 %, which the plant does not model.
The room and wall are the median measured room's, each radiator coupled
to it as that room's single radiator is.
Plant variants run independently — `multi-symmetric`,
`multi-asymmetric` (radiators of different size and coupling),
`multi-heterogeneous` (one TRV has a wide actuator deadband). Each
emits its own score matrix.

What it tests: does the controller's output shape *survive* radiators
that answer it differently? Multi-TRV inverts much of the single-TRV
ranking. TPI leads all three variants (0.71–0.76) and `heating_power`
follows (0.71–0.73); PID (0.64–0.66), MPC v1 and MPC v2 on the fixed
prior (0.62–0.65) come next, and MPC v2 as it ships falls to 0.40–0.41,
above BangBang only (0.32–0.33). These matrices are scored against the
steady-state oracle (DESIGN.md §3), which a candidate can beat, so read
them as an order, not as distances to a bound.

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
| 0.0–0.2 K                 |   115 |     +0.059 | +0.047 to +0.071  |           19 % |       +14 % |
| 0.2–0.4 K                 |    70 |     +0.060 | +0.041 to +0.081  |           24 % |       +15 % |
| 0.4–0.6 K                 |    40 |     +0.050 | +0.030 to +0.074  |           22 % |       +15 % |
| 0.6–0.8 K                 |    31 |     +0.009 | −0.024 to +0.043  |           52 % |       +15 % |
| 0.8–1.0 K                 |    17 |     −0.002 | −0.069 to +0.064  |           53 % |       +16 % |
| 1.0–1.5 K                 |    34 |     −0.059 | −0.095 to −0.024  |           59 % |       +14 % |
| 1.5–2.5 K                 |    36 |     −0.194 | −0.248 to −0.141  |           92 % |       +17 % |
| above 2.5 K               |    32 |     −0.629 | −0.738 to −0.531  |           97 % |       +20 % |

The split costs comfort below about 0.6 K and helps from about 1 K. In
the hours after a setpoint change it helps only above about 2.5 K. Heat
delivered rises by 0.1 to 1.3 %. A cold-zone TRV that reads too warm hides
part of the difference from the split, so its benefit starts later.
Sticky valves and the TRV report interval leave the comfort result about
where it is. The TRV report interval and the cold TRV's bias act on the
split only.
The controller sees a fresh reading of the room every step, the same in
both arms, so the sweep compares the two arms but does not reproduce the
controller's absolute behaviour in production. MPC v2 runs as it ships
for a group: it learns the heat-loss rate and keeps a state per target
bucket, gets no applied valve and re-identifies nothing.

The rooms are synthetic, have two zones and are not fitted to a measured
room. Read the table as where the split can pay off. Whether a real room
gets there takes a reference sensor in each part of the room.

### MPC v2 as it ships (`mpc_v2`)

The `mpc_v2` row runs MPC v2 the way a room on the AUTO room size runs it:
the room time constant follows the learned heat-loss rate, samples are
collected and fitted as production re-identifies a single TRV, and each
0.5 °C target bucket keeps its own controller state. The host is
modelled as long running, so the first fit attempt comes as soon as the
buffer holds `REID_MIN_SAMPLES`. `adapters/mpc_v2_production_adapter.py`
lists the cycle order and what a restart keeps.

`mpc_v2+cold_start` runs MPC v2 on the prior a new thermostat starts
from (1500 min) and `mpc_v2+prior480` on `make_plant_prior()` without
inputs (480 min). Both keep their prior for the whole scenario, learn
nothing and keep one controller state across all targets. The regression
gate holds `mpc_v2+prior480` as well.

[Results](#results) lists the three rows. The 1500 min prior costs
actuator wear above all: on the 480 min prior MPC v2 is level with PID,
on the 1500 min one it falls behind it. The learning moves the mean
little within a scenario, even in the scenarios that run for days:
`mpc_v2` and `mpc_v2+cold_start` cannot be told apart. The heat-loss
rate stays within a tenth of its starting value in 92 % of the runs, and
re-identification accepts a fit only in S15 (a 24 h daily cycle), in 9
of the 20 training rooms, 17 to 23 h into the scenario, at τ 1532 to
1649 min. Every other scenario either collects too few heat-up and
cool-down phases or never fills the buffer;
[Service runs](#service-runs-service_runner) follow the learning over two
weeks. No scenario moves by more than 0.03 against `mpc_v2+cold_start`
(mean over the rooms). The largest gains are S15 (+0.014, where fits are
accepted) and S23 (+0.010); the largest losses S20 (−0.026) and S01
(−0.023).

### Known flow temperature (`mpc_v2+flow_temperature`)

The `mpc_v2` row with its plant model set to the scenario plant's
`T_water`, as if it were given the nominal flow temperature. The plain
`mpc_v2` row models 65 °C, as the integration does.
`mpc_v2+prior480+flow_temperature` does the same for `mpc_v2+prior480`. A fit is stored with
the flow temperature of the model it started from and is only used under
that one. The two rows differ only on plants whose `T_water` is not
65 °C. On S39 and S40 the heating curve moves the real flow temperature
around the nominal 35 °C; no controller sees that movement except the
reference.

### Service runs (`service_runner`)

```sh
uv run python -m tests.benchmark.service_runner \
    --controller mpc_v2 --controller mpc_v2+prior480 --seeds 3
```

It runs in the training rooms unless `--rooms` or `--plant` says
otherwise. Its headline gives each controller's mean over the measured
rooms with a 95 % interval from a bootstrap over the rooms, compares
adjacent ranks, and takes `--compare A B` as the runner does.

A scenario run scores one event after a single day of holding the room.
A service run keeps one controller in one room for days, so what MPC v2 learns on
one day (the heat-loss rate, a re-identified plant, the state of each
target bucket) carries into the next. Each day is scored against the
reference's runs on the same day, as a run of its own (DESIGN.md §3). A
day is 86400 s in every room, and the run starts held at the first
setpoint, as a scenario does.

Two scenarios live in `service_scenarios.py`, outside the scenario
library. Both start at 18 °C and keep 21 °C from 06:00 to 22:00 and
18 °C otherwise:

* `setback_sine`: the outdoor temperature swings 0 ± 4 °C once a day.
* `winter_weather`: S37's synthetic winter weather with its sun, and a
  window open from 08:00 to 08:15 every day.

`--days` defaults to 14. A fit on a full buffer of 2016 samples takes
about 0.02 s, so a sweep runs in full: the 20 training rooms with three
requested controllers and three seeds, plus TPI, PID and the four
reference runs, take about a minute with one worker per CPU (`--jobs`)
on a 14-core machine. The tests run one or two days;
the sweep itself is not in CI.

The report prints, per controller and room:

* the overall score on day 1, days 2–3, days 4–7 and days 8–14
  (`--per-day` adds every day);
* the hours from 10:00 to 22:00: mean |room − setpoint|, the swing
  (largest minus smallest error) and the valve travel per 12 h;
* for MPC v2 as it ships: the day of the first accepted fit, the τ and
  gain the last accepted fit adopted (`clamped` on a bound of the fit
  range), how many fits were accepted, rejected or found too little
  data, and the heat-loss rate at the end of day 1 and of the last day
  with the prior τ it gives, clamped to 60–2000 min as the prior is
  (`--per-day` adds every day);
* the headline: the mean days 8–14 score over the measured rooms with
  equal weights and its 95 % interval from a bootstrap over the rooms,
  ranked by that mean, then each controller against the next one down. Each room's regret is the better of
  TPI and PID in that room minus the controller's score, and the room
  with the largest regret is named; `!` marks a regret above 0.05
  (`--regret-threshold`) and never changes the order. TPI and PID run in
  every service run for this, requested or not. Without `--plant` the
  rooms are the training rooms (`--rooms` picks another set); a room added
  with `--plant underfloor` follows in a block of its own marked
  "(assumed)", in the measured order, and ranks nothing.

`--ladder` adds MPC v2 one production element at a time:
`mpc_v2+prior480` and `mpc_v2+cold_start` keep a fixed prior,
`mpc_v2+bucketed` adds a state per target bucket, `mpc_v2+bucketed+heat_loss`
learns the heat-loss rate, and `mpc_v2` adds re-identification.
`--restart-at-day N` restarts every controller at day N from what it
persists; MPC v2 then loses its sample buffer and its fit timer.

`setback_sine`, 14 days, three seeds, mean over the training rooms:

| controller | days 8–14 [95 %] | day 1 | 10–22 h, days 8–14: mean \|error\| / swing / travel per 12 h |
|---|---|---|---|
| `mpc_v2+prior480` | 0.549 [0.531, 0.568] | 0.639 | 0.07 K / 0.38 K / 289 % |
| `tpi` | 0.525 [0.507, 0.543] | 0.644 | 0.34 K / 0.37 K / 235 % |
| `mpc_v2` | 0.450 [0.417, 0.482] | 0.584 | 0.10 K / 0.49 K / 586 % |
| `mpc_v2+cold_start` | 0.438 [0.402, 0.476] | 0.576 | 0.10 K / 0.51 K / 673 % |
| `pid` | 0.392 [0.366, 0.422] | 0.664 | 0.13 K / 0.59 K / 1107 % |

Every adjacent pair is `better` except `mpc_v2` against
`mpc_v2+cold_start` (+0.012 [−0.014, +0.043], not distinguishable). The
service scores sit below the scenario matrix because each day brings two
setpoint changes that the clairvoyant reference heats ahead of. PID
scores best on day 1 and worst after a week: its auto-tune raises its
valve travel from 595 % per 12 h on day 1 to 1107 %. TPI holds the room
0.34 K from the setpoint on average and moves the valve least; MPC v2
holds it within 0.10 K at twice to three times TPI's travel. On days
8–14 MPC v2 on the fixed prior scores best in 11 of the 20 rooms, TPI
in 8. On one seed the ladder scores 0.548, 0.440, 0.438, 0.432 and
0.449: bucketing and the learned heat-loss rate move the mean by less
than 0.01, re-identification lifts it by 0.017.

MPC v2 as it ships accepts a first fit in every training room, between
day 1.3 and day 5.0 (median day 2.0), and 59 of its 60 services end on
an adopted fit. 48 of them sit on a bound of the fit range: τ at its
upper bound of 2000 min, or the heater gain at its upper bound of 5.0.
MPC v2 fits a single time constant; the fitted rooms have two
(DESIGN.md §8).

The heat-loss rate does not learn the room's free cool-down. It is the
drop of an idle stretch over the time to its lowest reading, and while
MPC v2 holds the setback that lowest reading comes hours after the room
reached 18 °C. With the valve shut, the training rooms cool from 21 to
18 °C at 0 °C outdoor at 0.0017 to 0.034 K/min; the learned rate ends at
0.0034 to 0.0086 K/min, so the five fastest-cooling rooms learn half
their rate or less and the slowest up to twice theirs. The prior it
gives sits at 1663 to 2000 min in every room.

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
estimate. Between 0.05 and 0.2, PID stays first on every preset (on
Sonoff at 0.05 level with `heating_power`), and absolute scores move by
up to 0.03 (mean over the training rooms). The older `"heuristic"`
and `"inversion"` mappings remain selectable.

`reports_valve_position` decides what the inner controller gets as the
previous valve: off (the default for all four presets), its own
previous command; on, the opening the TRV actually chose, which Better
Thermostat reads from a `valve_position` attribute on the TRV's climate
entity. MPC v2 behind a setpoint gets no previous valve either way, as
in production; it records re-identification samples only when the
position is reported.

### Limitations

* **It's a simulation.** The room is a lumped-RC model (2 or 3
  states), fitted to measured rooms in one region with an assumed
  radiator. Real buildings have distributed wall mass, infiltration,
  multi-zone coupling, and occupant behaviour. Trust the *relative
  ranking* across controllers more than the absolute scores.
* **The actuator floor and the discomfort threshold move the ranking.**
  DESIGN.md §6 shows by how much.
* **The reference cheats.** It knows the simulator's plant, its full
  state and, in comfort, the scenario's whole future. That is not a
  real controller, just a definition of "what's achievable with perfect
  knowledge". In comfort it is an upper bound (within the tolerances of
  DESIGN.md §3, except overshoot in S21), so the distance to it
  includes what foresight buys, which no controller without a forecast
  can close.
* **Scoring weights are opinionated.** A controller can win
  `balanced` and lose `longevity_first`. The four profiles bracket
  reasonable user priorities, but if your application is asymmetric
  (e.g. comfort cost ≫ energy cost) the right answer may require
  reading the dimension columns, not the `overall`.
* **Energy scores over-heating only.** Heat below the reference's earns
  no extra credit: a missed setpoint shows up in comfort, and a saving
  where the reference heats more goes unrewarded. If you accept a cooler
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
calls it before the first step. An adapter whose state carries the valve
that holds the room, as a PID's integral does, offers
`adopt_holding_valve(valve_percent: float)`: every run starts with the
room held at its setpoint, and the runner hands the holding valve over
before the day of holding that precedes the scenario.

Register it in `runner.ADAPTER_FACTORIES`:

```python
ADAPTER_FACTORIES["my"] = MyAdapter
```

Existing wrappers under `adapters/` (`mpc_v2_adapter`, `mpc_adapter`,
`pid_adapter`, `tpi_adapter`) serve as templates;
`mpc_v2_production_adapter` shows one that runs the production learning
around its controller.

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
├── reporter.py           Score-matrix and headline rendering
├── bootstrap.py          Intervals and paired comparisons over rooms and scenarios
├── adapters/             Controller adapters; oracle.py is the reference
├── runner.py             CLI entry point
├── multi_trv_runner.py   Drives the multi-TRV plant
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
lists the fitted parameters of all 56; the five named measured rooms
reproduce one fifth of them each.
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
uv run pytest tests/benchmark/tests
```

`tests/test_regression_gate.py` runs `mpc`, `mpc_v2`, `mpc_v2+prior480`,
`pid`, `tpi` and `default` over five scenarios in each of the five gate
rooms (about a minute) and holds each controller's mean score per
dimension above a floor recorded in `_FLOORS`, about 0.02 below the
current value. A floor more than 0.04 below the measured mean
fails as well, and the message names the value to record. A change that
moves a controller therefore updates `_FLOORS` in the same pull request,
downward with a reason or upward to lock in the gain.
