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
[Rooms, holdout and intervals](#rooms-holdout-and-intervals)) and prints a
controller × dimension score matrix, the mean over the rooms, followed by
each controller's overall mean with its 95 % interval and a comparison of
each controller with the one ranked next below it. The example below is
from the five named measured rooms (`--rooms quintiles --per-room`):

```text
[single-TRV, mean over the 5 measured rooms]
============================================================================================
Score matrix — user profile: balanced (w_c=0.5, w_a=0.3, w_e=0.2)
Scores are 0..1, oracle-normalised; 1.0 = oracle-equivalent.
σ = population stdev across scenarios (lower = steadier per dimension).
============================================================================================
  controller          overall      σ  comfort      σ  actuator      σ   energy      σ    n
 *ideal_oracle          1.000  0.000    1.000  0.000     1.000  0.000    1.000  0.000  190
  mpc_v2+prior480       0.858  0.077    0.966  0.052     0.592  0.248    0.986  0.034  190
  mpc_v2                0.761  0.116    0.955  0.052     0.286  0.348    0.986  0.034  190
  pid                   0.721  0.134    0.900  0.111     0.246  0.365    0.984  0.034  190
  tpi                   0.720  0.111    0.879  0.170     0.270  0.230    0.999  0.003  190
  mpc                   0.662  0.053    0.923  0.110     0.006  0.042    0.992  0.027  190
  bangbang              0.614  0.062    0.834  0.127     0.003  0.032    0.981  0.036  190

Per room — profile: balanced  (5 plants × 38 scenarios)
  controller          measured_p10  measured_p30  measured_p50  measured_p70  measured_p90      mean      ±σ     cov
  mpc_v2+prior480            0.839         0.841         0.854         0.873         0.882     0.858   0.017     5/5
  mpc_v2                     0.723         0.695         0.711         0.834         0.840     0.761   0.063     5/5
  pid                        0.690         0.682         0.683         0.777         0.772     0.721   0.044     5/5
  tpi                        0.704         0.756         0.749         0.686         0.706     0.720   0.027     5/5
  mpc                        0.659         0.665         0.661         0.661         0.663     0.662   0.002     5/5
  bangbang                   0.602         0.594         0.601         0.638         0.634     0.614   0.018     5/5
```

Higher is better. Each dimension is **normalised against a reference**
on the same scenario (DESIGN.md §3), `0.0` is catastrophic. In comfort
the reference is a bound: `1.0` matches the best a controller that knows
the plant and the scenario's whole future can do in each comfort
component. In actuator and energy, `1.0` matches the valve travel and
heat of the same controller without foresight (`ideal_oracle`). The
`overall` column is a weighted sum under the selected user profile.

Each metric column is followed by its **σ** — the population stdev of
that dimension across the room × scenario runs. The mean alone hides bimodal behaviour
(e.g. a controller that's great on most scenarios but catastrophic on a
few). A high σ on `actuator` typically means the controller's valve
discipline is plant-dependent; a high σ on `comfort` means setpoint
tracking is scenario-dependent.

**n** is the number of runs aggregated into the row: 38 scenarios in
each room of the set. Every room holds the same 38 runs, so the row is
the mean over the rooms of each room's mean; `--per-room` prints those
room means. The 29 scenarios without a plant of their own run in every
room; the nine that pin one (underfloor heating, a low-temperature
supply, a pipe delay, a radiator for −15 °C, a heat pump) run once on it
and count in every room. A `*+indirect_trv` row aggregates the four
vendor presets, so its n is four times as large.

The single-TRV runs spread over one worker process per CPU (`--jobs`);
the full default run takes about eight minutes on 14 cores.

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

Each scenario draws its sensor noise from a fixed seed, so every run is
reproducible. A single seed is one realisation, though: across five
seeds the means of `mpc_v2`, `tpi`, `pid`, `mpc` and `heating_power`
move by at most 0.010, but a single room × scenario cell moves by up to
0.43 (`heating_power` on S16 in `measured_p50`), and the better of two
controllers changes in 214 of 1540 cell × pair comparisons. Read the
matrix from one seed; read `--per-scenario` with `--seeds`, and a
difference between two controllers from its interval (below).

## Rooms, holdout and intervals

The rooms are fitted to the IDEAL dataset (`rooms.py`, DESIGN.md §8):
56 rooms, of which 16 are excluded because their radiator, as assumed,
cannot hold every scenario. The other 40 are split by home into 20
training and 20 holdout rooms, with four rooms of each fifth by response
time on each side. The split is fixed.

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

Under the matrix each controller's overall mean carries a 95 % interval
from a bootstrap that resamples rooms and scenarios (seeds averaged in
each cell, 4000 draws, fixed seed), and each controller is compared with
the next one down: the difference of the means, its interval, and
`better`, `worse` or `not distinguishable` (the interval holds zero).
The comparison is paired, so a room or scenario that is hard for both
cancels out. `--compare A B` adds any pair, and without `--controller`
runs only the compared controllers. DESIGN.md §9 gives the method.

Run `uv run python -m tests.benchmark.runner --help` for the full flag list.

## How to read the results

### What each dimension measures

**comfort** — how close the room temperature stays to the setpoint.
Internally a weighted sum: 0.5·discomfort-excess + 0.25·overshoot-excess
+ 0.25·settling-time ratio, each measured against the best a clairvoyant
reference run reaches in it on the same scenario. Discomfort is the deviation beyond ±0.2 K of the setpoint,
integrated in K·h over the scored phase, so a controller that oscillates
after it settled, or holds an offset, pays for every hour of it.

| Score | What it means in practice |
|---|---|
| 1.00 | Matches the clairvoyant bound. |
| 0.90–0.99 | Excursions and settling times within a comfort margin a user wouldn't notice. |
| 0.70–0.90 | Noticeable temperature swings or a slow setpoint follow-through. |
| 0.50–0.70 | Clear comfort violations on the harder scenarios. |
| < 0.50 | Significant deviations, often a scenario the controller never converges on. |

**actuator** — `1 − (excess valve travel per day) / (4 × max(Oracle travel per day, 200 %))`,
where the Oracle is the reference's run without foresight,
and travel is `Σ|Δu_pct|` over the run, divided by the run's length in
days. A run in a slow room lasts longer, but the same daily valve
behaviour scores the same. The floor of 200 % a day is about what the
Oracle moves the valve on an ordinary day of use (DESIGN.md §6); it keeps
the score continuous on scenarios where the Oracle barely moves it.

| Score | What it means in practice |
|---|---|
| 1.00 | As little actuator activity as the Oracle. |
| 0.70–1.00 | Healthy modulation. |
| 0.40–0.70 | Detectable wear / battery drain on Zigbee TRVs. |
| 0.20–0.40 | High wear; expect motor lifetime and battery hits. |
| < 0.20 | Pathological cycling (BangBang territory). |

**energy** — heat the radiator delivered to the room beyond the heat of
the Oracle, the reference's run without foresight. Heat below the
Oracle's earns no extra credit: mostly it means the room missed its
setpoint, which comfort already scores, and only where the Oracle heats
more, as under sun, is it a saving. It follows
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

* **`ideal_oracle`** — the reference's run without foresight. It scores
  1.0 in actuator and energy by construction; in comfort it is measured
  against the clairvoyant bound like every candidate, and stays below 1.0
  wherever foresight helps.
* **BangBang ≈ 0.61** — noise floor. A deliberately naive on/off
  controller; anything close to BangBang has a problem. `heating_power`
  (0.611), `default` (0.592) and `linear_p` (0.572) sit there or below:
  they leave the room below its setpoint, and the discomfort score counts
  every hour of that.
* **Production controllers (`mpc_v2`, `tpi`, `pid`, `mpc`,
  `heating_power`) ≈ 0.61–0.76.** MPC v2 on the fixed 480 min prior
  (`mpc_v2+prior480`) scores 0.858 above them, a start a new installation
  does not get (see [MPC v2 as it ships](#mpc-v2-as-it-ships-mpc_v2)).
  Near the BangBang floor means a clear weakness in at least one
  dimension.
* **Read the columns, not the overall alone.** `no_calibration` (0.672)
  scores above `mpc` (0.662) on a still valve (actuator 0.99) while it
  leaves the room cold (comfort 0.35); `aggressive` (0.684) gets there
  the other way round, with comfort 0.97 and actuator 0.00.

Rule of thumb: when a controller scores well below the reference, look at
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
each of the five measured rooms):

| σ | threshold | mpc_v2 | mpc_v2 learned | mpc_v2+prior480 | tpi | pid | mpc | heating_power | bangbang |
|---|---|---|---|---|---|---|---|---|---|
| 0.00 K | 0.1 K | 0.769 | 0.769 | 0.886 | 0.852 | 0.724 | 0.666 | 0.738 | 0.615 |
| **0.02 K** | **0.1 K** | **0.761** | **0.760** | **0.858** | **0.720** | **0.721** | **0.662** | **0.611** | **0.614** |
| 0.05 K | 0.1 K | 0.771 | 0.773 | 0.811 | 0.643 | 0.681 | 0.665 | 0.532 | 0.617 |
| 0.00 K | 0.5 K | 0.742 | 0.774 | 0.886 | 0.866 | 0.620 | 0.620 | 0.715 | 0.577 |
| 0.02 K | 0.5 K | 0.737 | 0.762 | 0.874 | 0.859 | 0.618 | 0.619 | 0.706 | 0.574 |
| 0.05 K | 0.5 K | 0.722 | 0.739 | 0.858 | 0.823 | 0.610 | 0.627 | 0.683 | 0.567 |

Bold is the default; the 0.5 K rows add an hourly report. TPI depends on
the sensor most: on a noise-free 0.1 K sensor it scores 0.852, ahead of
MPC v2 as it ships; at the default 0.02 K it falls to 0.720, level with
PID, and at 0.05 K to 0.643, behind PID and MPC v1. On a 0.5 K sensor
it scores 0.82–0.87 at every noise level, ahead of MPC v2 as it ships
in every 0.5 K row.
Read the ranking of TPI, PID, `heating_power` and MPC v2 as dependent on
the sensor. MPC v2 learns the sensor's reporting threshold from the steps
between readings, treats a repeated value as "still within that
threshold" rather than as a fresh measurement, and weighs valve moves
more heavily the coarser the threshold is. A noisy 0.1 K sensor reports
uneven steps and so counts as somewhat coarser, which is why 0.05 K of
noise costs MPC v2 no score here (it gains 0.010) while it costs TPI
0.077. MPC v2 on the fixed 480 min prior leads in every row.

The `mpc_v2` column is MPC v2 after a single day of holding the room
before each scenario, with nothing else learned, and until MPC v2 has
seen three steps it treats the
sensor as a 0.1 K one. A 0.5 K sensor in a steady room takes hours to
show three. The `mpc_v2 learned` column starts every target bucket with
the threshold already learned (`--learned-sensor`), which is where it
stands once enough steps are stored; they survive restarts. On a 0.1 K
sensor the two columns agree; on a 0.5 K sensor the learned threshold
gains MPC v2 0.017–0.032, not enough to reach TPI. On a 1.0 K sensor with
an hourly report, MPC v2 scores 0.722 on its first day and 0.758
learned, TPI 0.851 (mean of three seeds). On the fixed 480 min prior
MPC v2 scores 0.859 and 0.884 there. S05, a 1 K setpoint step on
underfloor heating, which the sensor cannot show, scores 0.89 and 0.91
on the prior, 0.80 and 0.85 as MPC v2 ships, and 0.73 for TPI.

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

On the default scenarios, mean over the measured rooms, the three rows
score:

| row | overall | comfort | actuator | energy |
|---|---|---|---|---|
| `mpc_v2` | 0.761 | 0.955 | 0.286 | 0.986 |
| `mpc_v2+cold_start` | 0.760 | 0.955 | 0.284 | 0.986 |
| `mpc_v2+prior480` | 0.858 | 0.966 | 0.592 | 0.986 |

The 1500 min prior costs actuator wear above all. The learning moves the
mean little within a scenario, even in the scenarios that run for days:
the heat-loss rate stays within a tenth of its starting
value, and re-identification accepts a fit only in S15 (a 24 h daily
cycle; in all five rooms, after 14 to 35 h, at τ 751 to 2000 min) and S21
(three randomised window openings; in p10, p70 and p90, after 12 to
17 h, at τ 625 to 1435 min). Every other scenario either collects too
few heat-up and cool-down phases or never fills the buffer;
[Service runs](#service-runs-service_runner) follow the learning over two
weeks. No scenario moves by more than 0.03 against `mpc_v2+cold_start`
(mean over the rooms). The largest gains are S30 (+0.030) and S15
(+0.028, where fits are accepted); the largest losses S05 (−0.027) and
the winter week S37 (−0.017), which holds one setpoint.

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

A scenario run starts every controller fresh and lasts hours. A service
run keeps one controller in one room for days, so what MPC v2 learns on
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
about 0.02 s and a run of 14 days about 1.4 s of CPU, so a sweep runs
in full: the five measured rooms with three requested controllers and
three seeds, plus TPI, PID and the oracle, took 11 s with one worker per
CPU (`--jobs`) on a 14-core machine. The tests run one or two days;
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

`setback_sine`, 14 days, three seeds, mean over the measured rooms:

| controller | days 8–14 | worst regret (room) | day 1 |
|---|---|---|---|
| `tpi` | 0.855 | 0.000 (measured_p10) | 0.883 |
| `mpc_v2+prior480` | 0.848 | +0.053 (measured_p50) ! | 0.820 |
| `mpc_v2` | 0.789 | +0.128 (measured_p50) ! | 0.747 |
| `mpc_v2+cold_start` | 0.750 | +0.207 (measured_p10) ! | 0.747 |
| `pid` | 0.705 | +0.196 (measured_p50) ! | 0.761 |

TPI scores highest in p30, p50 and p70; in p10 both MPC v2 as it ships
(0.796) and on the fixed prior (0.812) score above it (0.756), and in
p90 the fixed prior does (0.889 against 0.883). On one
seed the ladder scores 0.849, 0.750, 0.749, 0.732 and 0.788: bucketing
moves the mean by less than 0.01, the heat-loss rate costs 0.017 and
re-identification lifts it by 0.056. The fits:

| room | first accepted fit | adopted τ / gain | fits accepted / rejected / insufficient data |
|---|---|---|---|
| measured_p10 | day 1.31–1.50 | 706–729 / 5.00 (clamped) | 5 / 46 / 4–5 |
| measured_p30 | day 1.50 | 1569–1650 / 5.00 (clamped) | 1–3 / 47–49 / 5 |
| measured_p50 | day 2.49–2.51 | 1439–1450 / 5.00 (clamped) | 2–4 / 46–49 / 5 |
| measured_p70 | day 1.85–1.86 | 2000 (clamped) / 1.49–1.51 | 4 / 47 / 3 |
| measured_p90 | day 1.77–2.26 | 2000 (clamped) / 2.52–2.73 | 2–7 / 43–49 / 4 |

Every fit MPC v2 adopts in a measured room sits on a bound of its fit
range: the heater gain at its upper bound of 5.0, or τ at its upper bound
of 2000 min. MPC v2 fits a single time constant; the measured rooms
show two, about 1 to 2.5 h and 32 to 86 h apart.

In the 10–22 h view MPC v2 in `measured_p50` goes from a swing of 0.79 K
and 439 points of travel on day 1 to 0.17 K and 552 on days 8–14;
`mpc_v2+cold_start` ends at 0.17 K and 480, PID at 0.47 K and 2066. TPI
moves the valve least or about as little as the fixed prior (160–335
points), but holds the room 0.24–0.81 K away from the setpoint on
average, where MPC v2 as it ships stays within 0.03–0.37 K. In
`measured_p70` and `measured_p90` MPC v2 and PID are still about 1.15 K
below the setpoint in the first day's 10–22 h and do not move the valve
there; TPI is 1.3 K below and moves it about 100 points.

The heat-loss rate does not learn the room's free cool-down. It is the
drop of an idle stretch over the time to its lowest reading, and while
MPC v2 holds the setback that lowest reading comes hours after the room
reached 18 °C. With the valve shut after a week of service, the measured
rooms cool from 21 to 18 °C at 0.029 (p10), 0.010, 0.011, 0.008 and
0.006 K/min (p90); the learned rate ends at 0.0083–0.0088 in p10 and
0.0052–0.0084 K/min elsewhere, so the prior it gives sits at 1700 to
2000 min in every room.

### Indirect TRVs (`pid+indirect_trv`, `tpi+indirect_trv`, `mpc+indirect_trv`, `mpc_v2+indirect_trv`)

A wrapper that mediates the controller's valve-% intent through an
offset-mode TRV (Tado, Bosch BTH-RA, Sonoff TRVZB offset-mode, Tuya
TS0601). The TRV runs its own internal P-loop and only accepts a
quantised setpoint; the score reflects what physically reaches the room,
not what the controller intended. While a window is open, or when the
controller stands down, the wrapper closes the valve instead of mapping
a zero intent onto a setpoint, as BT turns the TRV off.

Each row aggregates the four vendor presets × all single-TRV scenarios
in the five measured rooms; `--controller tpi+indirect_tado` and the like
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
estimate. Between 0.05 and 0.2, TPI stays first on the Bosch and Tuya
presets and `heating_power` on Sonoff; on Tado TPI leads at 0.05 and 0.1,
MPC v2 at 0.2. Absolute scores move by up to 0.04. The older `"heuristic"`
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
* **The actuator floor moves the ranking.** Between a floor of 100 and
  500 % valve travel a day TPI goes from below PID to second place
  (DESIGN.md §6).
* **The reference cheats.** It knows the simulator's plant, its full
  state and, in comfort, the scenario's whole future. That is not a
  real controller, just a definition of "what's achievable with perfect
  knowledge". In comfort it is an upper bound (within the tolerances of
  DESIGN.md §3), so the distance to it includes what foresight buys,
  which no controller without a forecast can close.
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
