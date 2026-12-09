# Calibration Controller Benchmark

Pure-simulation comparison framework for Better Thermostat's calibration
controllers (`mpc_v2`, `mpc`, `pid`, `tpi`) against reproducible thermal-dynamics
scenarios in rooms fitted to measured homes. No Home Assistant runtime and
no hardware; the rooms are parameter sets fitted to 36 rooms of 19 homes,
and every result is a deterministic function of code + seeds.

This README covers *running* the benchmark and *reading* its output. For
*why* it is designed this way — the simulation approach, the oracle
normalisation, the scenario taxonomy, and the metric/scoring rationale —
see [`DESIGN.md`](DESIGN.md).

## Quick start

```sh
uv run python -m tests.benchmark.runner
```

runs the 29 scenarios that run in every room in each of the 18 training
rooms (see [Rooms, holdout and intervals](#rooms-holdout-and-intervals))
and prints a controller × dimension score matrix, the mean over the
rooms, followed by each controller's overall mean with its 95 % interval
and a comparison of each controller with the one ranked next below it.
Under it a separate matrix scores the nine scenarios that pin a plant of
their own; it ranks nothing. [Results](#results) gives the current
numbers.

The single-TRV runs spread over one worker process per CPU (`--jobs`);
the full default run, all 35 controllers, takes about twelve minutes on
14 cores, the same in the holdout rooms. The reference's four runs take
most of that, so `--compare` with a few controllers still takes about
six minutes.

## Common runs

| Command | What it shows |
|---|---|
| `uv run python -m tests.benchmark.runner` | All controllers × all scenarios × the 18 training rooms (default) |
| `uv run python -m tests.benchmark.runner --compare mpc_v2 pid` | Only the two controllers, with their difference, its interval and a verdict, overall and per dimension |
| `uv run python -m tests.benchmark.runner --rooms holdout` | The 18 holdout rooms, with their own noise, windows and weather, to confirm a change decided on the training rooms; never tune against them |
| `uv run python -m tests.benchmark.runner --rooms quintiles --per-room` | The five named measured rooms, one column each |
| `uv run python -m tests.benchmark.runner --controller mpc --scenario S01_setpoint_step_small` | One controller × one scenario |
| `uv run python -m tests.benchmark.runner --profile longevity_first` | Re-weight toward actuator wear |
| `uv run python -m tests.benchmark.runner --per-scenario` | Add per-scenario detail table |
| `uv run python -m tests.benchmark.runner --per-scenario --seeds 5` | Average every cell over five sensor-noise seeds, plus each cell's spread |
| `uv run python -m tests.benchmark.runner --multi-trv` | Add multi-TRV matrices (parallel radiators sharing one room) |
| `uv run python -m tests.benchmark.runner --plant measured_p90` | Every scenario on one plant (`measured_p10` … `measured_p90`, `underfloor`, a fitted room such as `ideal_62_bedroom708`; `all` for every named one) |
| `uv run python -m tests.benchmark.runner --plant-sweep --rooms quintiles` | The rooms of the set with the default sensor in every scenario and an equal-percentage valve, one matrix per room |
| `uv run python -m tests.benchmark.service_runner` | Two weeks of service in each training room, scored day by day ([Service runs](#service-runs-service_runner)) |
| `uv run python -m tests.benchmark.runner --report-threshold 0.5 --heartbeat-s 3600 --learned-sensor` | A sensor that reports on a 0.5 K change or hourly, with MPC v2 past its first days |

## Results

The default run and `--rooms holdout`, balanced profile, one noise seed.
Each score is the mean over 18 rooms × the 29 scenarios that run in every
room; the intervals are the runner's 95 % intervals from the bootstrap
over the rooms' homes and the scenarios. Comfort is measured against the
clairvoyant bound, actuator and energy against the reference's run
without foresight, `ideal_oracle`, which therefore scores 1.0 there
except where it moves the valve more than the actuator ceiling
(DESIGN.md §3, §6).

| controller | overall, training [95 %] | comfort | actuator | energy | overall, holdout [95 %] |
|---|---|---|---|---|---|
| `ideal_oracle` | 0.892 [0.841, 0.936] | 0.806 | 0.962 | 1.000 | 0.893 [0.843, 0.938] |
| `mpc_v2+prior480` | 0.802 [0.756, 0.847] | 0.789 | 0.694 | 0.996 | 0.801 [0.758, 0.845] |
| `pid` | 0.765 [0.700, 0.831] | 0.739 | 0.661 | 0.988 | 0.778 [0.713, 0.847] |
| `tpi` | 0.677 [0.635, 0.718] | 0.693 | 0.455 | 0.971 | 0.691 [0.652, 0.727] |
| `mpc_v2+cold_start` | 0.676 [0.622, 0.746] | 0.735 | 0.371 | 0.985 | 0.693 [0.628, 0.774] |
| `mpc_v2` | 0.676 [0.621, 0.746] | 0.734 | 0.372 | 0.986 | 0.693 [0.627, 0.773] |
| `no_calibration` | 0.668 [0.644, 0.700] | 0.357 | 0.966 | 0.997 | 0.665 [0.644, 0.691] |
| `default` | 0.648 [0.605, 0.698] | 0.455 | 0.736 | 1.000 | 0.638 [0.598, 0.676] |
| `linear_p` | 0.634 [0.585, 0.687] | 0.546 | 0.539 | 1.000 | 0.630 [0.580, 0.673] |
| `pid+indirect_trv` | 0.628 [0.573, 0.689] | 0.699 | 0.279 | 0.973 | 0.648 [0.587, 0.723] |
| `heating_power` | 0.620 [0.573, 0.665] | 0.657 | 0.305 | 1.000 | 0.620 [0.578, 0.660] |
| `tpi+indirect_trv` | 0.613 [0.567, 0.656] | 0.705 | 0.241 | 0.939 | 0.634 [0.594, 0.680] |
| `heating_power+indirect_trv` | 0.598 [0.562, 0.637] | 0.731 | 0.110 | 0.997 | 0.606 [0.570, 0.646] |
| `mpc` | 0.594 [0.556, 0.634] | 0.688 | 0.169 | 0.994 | 0.593 [0.556, 0.630] |
| `aggressive` | 0.584 [0.548, 0.621] | 0.750 | 0.040 | 0.986 | 0.594 [0.557, 0.636] |
| `mpc_v2+indirect_trv` | 0.576 [0.530, 0.630] | 0.694 | 0.117 | 0.969 | 0.597 [0.546, 0.660] |
| `mpc+indirect_trv` | 0.566 [0.531, 0.602] | 0.684 | 0.087 | 0.987 | 0.565 [0.529, 0.601] |
| `bangbang` | 0.508 [0.462, 0.557] | 0.563 | 0.124 | 0.948 | 0.522 [0.478, 0.576] |

A `*+indirect_trv` row is the mean over the four vendor presets (see
[Indirect TRVs](#indirect-trvs-pidindirect_trv-tpiindirect_trv-mpcindirect_trv-mpc_v2indirect_trv)).
The `+flow_temperature` rows score exactly as the rows without it: the
flow temperature moves only in the scenarios on their own plants, below.

Differences between neighbours and between the production modes, with
the interval of the difference (paired over homes and scenarios) and the
verdict; `--compare A B` prints each, per dimension as well. The holdout
difference is in the last column; one verdict differs there.

| comparison | training: difference [95 %] | verdict | holdout: difference, verdict |
|---|---|---|---|
| `mpc_v2+prior480` − `pid` | +0.037 [−0.013, +0.089] | not distinguishable | +0.023, not distinguishable |
| `pid` − `mpc_v2` | +0.090 [+0.039, +0.137] | better | +0.086, better |
| `pid` − `tpi` | +0.088 [+0.031, +0.151] | better | +0.088, better |
| `mpc_v2` − `tpi` | −0.002 [−0.054, +0.068] | not distinguishable | +0.002, not distinguishable |
| `mpc_v2` − `mpc_v2+cold_start` | −0.000 [−0.003, +0.003] | not distinguishable | −0.001, not distinguishable |
| `tpi` − `default` | +0.029 [−0.009, +0.063] | not distinguishable | +0.052, **better** |
| `tpi` − `mpc` | +0.084 [+0.056, +0.110] | better | +0.098, better |
| `default` − `mpc` | +0.055 [+0.022, +0.087] | better | +0.045, better |
| `mpc` − `heating_power` | −0.027 [−0.049, −0.000] | worse | −0.027, worse |
| `heating_power` − `bangbang` | +0.112 [+0.058, +0.167] | better | +0.098, better |

Per dimension (training; every verdict the same in the holdout rooms),
PID moves the valve less than TPI (actuator +0.206 [+0.090, +0.325]) and
than MPC v2 as it ships (+0.289 [+0.147, +0.414]); TPI and MPC v2
cannot be told apart there (−0.083 [−0.201, +0.067]). In comfort PID,
MPC v2 and TPI cannot be told apart from one another (PID − MPC v2
+0.005 [−0.017, +0.028], PID − TPI +0.045 [−0.015, +0.120]). MPC v2 on
the fixed prior is ahead of PID in comfort (+0.050 [+0.017, +0.090]),
not in actuator (+0.033 [−0.087, +0.157]). Energy scores 0.93 or more
for every controller; no difference among PID, TPI and MPC v2 is
distinguishable there.

**Scenarios on their own plants.** The nine scenarios that pin a plant
(underfloor, a 42 °C supply, a pipe delay, the heat pumps, the
cold-climate weeks) run apart and rank nothing (DESIGN.md §8). Their
mean, training realisation (holdout realisation in brackets):
`mpc_v2+prior480` 0.829 (0.828), `pid` 0.758 (0.767), `mpc_v2` 0.733
(0.724), `tpi` 0.679 (0.686), `mpc` 0.609 (0.604), `heating_power` 0.583
(0.609), `bangbang` 0.544 (0.542). A known flow temperature costs MPC
v2 there: `mpc_v2+prior480+flow_temperature` 0.748 against 0.829,
`mpc_v2+flow_temperature` 0.673 against 0.733.

A run draws its sensor noise and random events from a fixed seed, so
every run is reproducible. A single seed is one realisation, though.
Across five seeds (`--seeds 5`) the means of `mpc_v2`, `mpc_v2+prior480`,
`tpi`, `pid`, `mpc`, `heating_power` and `bangbang` move by at most 0.007
(`heating_power`), but a single room × scenario cell moves by up to 0.96
(`bangbang` on S11 in `ideal_242_bedroom2255`), and the better of two of
them changes between seeds in 1395 of 10962 cell × pair comparisons.
Averaged over the five seeds, every verdict among these seven stays the
same but one: `heating_power` − `mpc` is `better` on one seed and not
distinguishable on five (+0.026 [−0.000, +0.048]). Read the matrix from
one seed; read `--per-scenario` with `--seeds`, and a difference between
two controllers from its interval.

### Anchor points

* **`ideal_oracle`** — the reference's run without foresight. It scores
  1.0 in actuator and energy by construction, except in the cells where
  it moves the valve beyond the actuator ceiling (S21, S36 and a few runs
  of S20, S25 and S31); in comfort it is measured against the
  clairvoyant bound like every candidate, and stays below 1.0 wherever
  foresight helps.
* **`bangbang`** — the noise floor, a deliberately naive on/off
  controller. `aggressive` and the vendor wrappers of MPC v1 and MPC v2
  sit within 0.08 above it; anything there has a clear weakness in at
  least one dimension.
* **Production controllers.** PID leads the modes a new installation
  gets; MPC v2 as it ships and TPI follow and cannot be told apart from
  each other. MPC v2 on the fixed 480 min prior (`mpc_v2+prior480`), a
  start a new installation does not get, is level with PID overall and
  ahead of it in comfort (see [MPC v2 as it ships](#mpc-v2-as-it-ships-mpc_v2)).
* **Read the columns, not the overall alone.** `no_calibration` scores
  level with TPI on a still valve (actuator 0.97) while it leaves the
  room cold (comfort 0.36); `aggressive` gets near `bangbang` the other
  way round, with comfort 0.75 and actuator 0.04.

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
  confirm anything. The report repeats the rule. They run their own
  realisations of sensor noise, window openings and weather, so they
  confirm a change on rooms and events the training runs never saw.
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
the scenario opens with a setpoint step, the time until the room enters
the band to stay, each measured against the best a clairvoyant reference
run reaches in it on the same scenario. A controller that oscillates
after it settled, or holds an offset, pays for every hour of it, and a
room that leaves the band again has not settled.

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
barely moves the valve and a ceiling of 1000 % a day where it moves it a
lot.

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
losses by only a few per cent, so every controller lands between 0.93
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
score by noise and reporting threshold (balanced profile, the 29
scenarios that run in every room, in each of the 18 training rooms):

| σ | threshold | mpc_v2 | mpc_v2 learned | mpc_v2+prior480 | tpi | pid | mpc | heating_power | bangbang |
|---|---|---|---|---|---|---|---|---|---|
| 0.00 K | 0.1 K | 0.683 | 0.683 | 0.820 | 0.766 | 0.770 | 0.596 | 0.676 | 0.510 |
| **0.02 K** | **0.1 K** | **0.676** | **0.676** | **0.802** | **0.677** | **0.765** | **0.594** | **0.620** | **0.508** |
| 0.05 K | 0.1 K | 0.726 | 0.726 | 0.757 | 0.589 | 0.716 | 0.584 | 0.557 | 0.510 |
| 0.00 K | 0.5 K | 0.668 | 0.682 | 0.803 | 0.728 | 0.611 | 0.529 | 0.623 | 0.474 |
| 0.02 K | 0.5 K | 0.660 | 0.674 | 0.795 | 0.723 | 0.574 | 0.527 | 0.616 | 0.469 |
| 0.05 K | 0.5 K | 0.636 | 0.645 | 0.770 | 0.701 | 0.518 | 0.534 | 0.607 | 0.466 |

Bold is the default; the 0.5 K rows add an hourly report. TPI depends on
the noise most: on a noise-free 0.1 K sensor it scores 0.766, level with
PID and ahead of MPC v2 as it ships; at the default 0.02 K it falls to
0.677, and at 0.05 K to 0.589, behind PID, MPC v2 and MPC v1. Its
actuator score falls from 0.75 to 0.16 over those three rows. On a 0.5 K
sensor it scores 0.70–0.73 at every noise level, ahead of PID and of MPC
v2 as it ships in every 0.5 K row. PID depends on the threshold: 0.77
on a 0.1 K sensor without noise or with the default, 0.52–0.61 on a
0.5 K sensor, where its actuator score falls to 0.17–0.39.
Read the ranking of TPI, PID, `heating_power` and MPC v2 as dependent on
the sensor. MPC v2 learns the sensor's reporting threshold from the steps
between readings, treats a repeated value as "still within that
threshold" rather than as a fresh measurement, and weighs valve moves
more heavily the coarser the threshold is. A noisy 0.1 K sensor reports
uneven steps and so counts as somewhat coarser, which is why 0.05 K of
noise gains MPC v2 0.050 here while it costs TPI 0.088. MPC v2 on the
fixed 480 min prior leads in every row.

The `mpc_v2` column is MPC v2 after a single day of holding the room
before each scenario, with nothing else learned, and until MPC v2 has
seen three steps it treats the
sensor as a 0.1 K one. A 0.5 K sensor in a steady room takes hours to
show three. The `mpc_v2 learned` column starts every target bucket with
the threshold already learned (`--learned-sensor`), which is where it
stands once enough steps are stored; they survive restarts. On a 0.1 K
sensor the two columns agree; on a 0.5 K sensor the learned threshold
gains MPC v2 0.009–0.014, not enough to reach TPI. On a 1.0 K sensor with
an hourly report, MPC v2 scores 0.646 on its first day and 0.671
learned, TPI 0.700 (mean of three seeds). On the fixed 480 min prior
MPC v2 scores 0.780 and 0.787 there. S05, a 1 K setpoint step on
underfloor heating, which the sensor cannot show, scores 0.92 and 0.83
on the prior, 0.82 and 0.88 as MPC v2 ships, and 0.71 for TPI (on its
own plant, apart from the headline).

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
ranking. TPI leads all three variants (0.68–0.75) and `heating_power`
follows (0.66–0.70); MPC v2 on the fixed prior (0.60–0.67), PID
(0.58–0.63) and MPC v1 (0.60–0.61) come next, and MPC v2 as it ships
falls to 0.38, above `bangbang` only (0.27–0.29). These matrices are scored against the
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
rate stays within a tenth of its starting value in 91 % of the runs, and
re-identification accepts a fit in S15 (a 24 h daily cycle), in 10 of
the 18 training rooms, 17 to 21 h into the scenario, at τ 1485 to
1650 min, and once in S30 (`ideal_168_hall1531`, 9 days in). Every
other scenario either collects too few heat-up and cool-down phases or
never fills the buffer; [Service runs](#service-runs-service_runner)
follow the learning over two weeks. No scenario moves by more than 0.02
against `mpc_v2+cold_start` (mean over the rooms). The largest gains are
S15 (+0.014, where fits are accepted) and S28 (+0.012); the largest
losses S01 (−0.017), S20 and S35 (−0.011).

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
about 0.02 s, so a sweep runs in full: the 18 training rooms with three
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
  ranked by that mean, then each controller against the next one down;
  the bootstrap draws the rooms' homes. Each room's regret is the better of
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

`setback_sine`, 14 days, three seeds, mean over the training rooms. A
service day scores no settling: it opens at midnight, between the
setpoint's moves.

| controller | days 8–14 [95 %] | day 1 | 10–22 h, days 8–14: mean \|error\| / swing / travel per 12 h |
|---|---|---|---|
| `mpc_v2+prior480` | 0.581 [0.567, 0.600] | 0.583 | 0.06 K / 0.27 K / 293 % |
| `tpi` | 0.532 [0.506, 0.551] | 0.552 | 0.33 K / 0.29 K / 278 % |
| `mpc_v2` | 0.483 [0.456, 0.515] | 0.492 | 0.08 K / 0.35 K / 537 % |
| `mpc_v2+cold_start` | 0.459 [0.421, 0.509] | 0.486 | 0.10 K / 0.41 K / 708 % |
| `pid` | 0.415 [0.371, 0.462] | 0.581 | 0.14 K / 0.54 K / 1294 % |

Every adjacent pair is `better` except `mpc_v2` against
`mpc_v2+cold_start` (+0.024 [−0.006, +0.050], not distinguishable). The
service scores sit below the scenario matrix because each day brings two
setpoint changes that the clairvoyant reference heats ahead of. PID
scores second on day 1 and worst after a week: its auto-tune raises its
valve travel from 665 % per 12 h on day 1 to 1294 %. TPI holds the room
0.33 K from the setpoint on average and moves the valve least; MPC v2
holds it within 0.08 K at about twice TPI's travel. On days 8–14 MPC v2
on the fixed prior scores best in 14 of the 18 rooms, TPI in 3. On one
seed the ladder scores 0.581, 0.458, 0.456, 0.447 and 0.486: bucketing
and the learned heat-loss rate move the mean by about 0.01,
re-identification lifts it by 0.039.

MPC v2 as it ships accepts a first fit in every training room, between
day 1.0 and day 5.0 (median day 1.8), and all 54 of its services end on
an adopted fit. 38 of them sit on a bound of the fit range: τ at its
upper bound of 2000 min, or the heater gain at its upper bound of 5.0.
MPC v2 fits a single time constant; the fitted rooms have two
(DESIGN.md §8).

The heat-loss rate does not learn the room's free cool-down. It is the
drop of an idle stretch over the time to its lowest reading, and while
MPC v2 holds the setback that lowest reading comes hours after the room
reached 18 °C. The learned rate ends at 0.0032 to 0.0121 K/min, and the
prior it gives sits at 1236 to 2000 min.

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
estimate. Between 0.05 and 0.2, PID stays first on Tado and Bosch;
on Sonoff `heating_power` leads at every fraction, and on Tuya TPI
overtakes PID at 0.05. Absolute scores move by up to 0.025 (mean over
the training rooms). The older `"heuristic"`
and `"inversion"` mappings remain selectable.

`reports_valve_position` decides what the inner controller gets as the
previous valve: off (the default for all four presets), its own
previous command; on, the opening the TRV actually chose, which Better
Thermostat reads from a `valve_position` attribute on the TRV's climate
entity. MPC v2 behind a setpoint gets no previous valve either way, as
in production; it records re-identification samples only when the
position is reported.

### Limitations

[DESIGN.md §10](DESIGN.md#10--what-not-to-conclude) lists what a result
does not say: it is a simulation, the reference cheats, the weights are
opinionated, energy scores over-heating only, and a tuned controller has
seen the training rooms. Beyond those:

* **The actuator floor and the discomfort threshold move the ranking.**
  DESIGN.md §6 shows by how much.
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
