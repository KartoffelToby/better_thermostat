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
  mpc_v2+prior480       0.852  0.102    0.975  0.026     0.557  0.333    0.988  0.030   38
  tpi                   0.770  0.177    0.779  0.215     0.603  0.348    1.000  0.002   38
  pid                   0.763  0.139    0.865  0.130     0.442  0.375    0.989  0.026   38
  mpc_v2                0.755  0.099    0.952  0.049     0.272  0.289    0.987  0.030   38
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
| `uv run python -m tests.benchmark.service_runner --plant-set rooms` | Two weeks of service per room, scored day by day ([Service runs](#service-runs-service_runner)) |
| `uv run python -m tests.benchmark.runner --report-threshold 0.5 --heartbeat-s 3600 --learned-sensor` | A sensor that reports on a 0.5 K change or hourly, with MPC v2 past its first day |

Each scenario draws its sensor noise from a fixed seed, so every run is
reproducible. A single seed is one realisation, though: across five
seeds the means of `mpc_v2`, `tpi`, `pid`, `mpc` and `heating_power`
move by at most 0.008, but a single scenario cell moves by up to 0.25
(MPC v2 on S08), and the better of two controllers changes in 47 of 380
scenario × pair cells. Read the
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
* **Production controllers (`mpc_v2`, `pid`, `tpi`, `mpc`,
  `heating_power`) ≈ 0.69–0.77.** That band is the realistic operating
  range. MPC v2 on the fixed 480 min prior (`mpc_v2+prior480`) scores
  0.85 above it, a start a new installation does not get (see
  [MPC v2 as it ships](#mpc-v2-as-it-ships-mpc_v2)). Near the BangBang
  floor means a clear weakness in at least one dimension.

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
score by noise and reporting threshold (balanced profile, 38 scenarios):

| σ | threshold | mpc_v2 | mpc_v2 learned | mpc_v2+prior480 | tpi | pid | mpc | heating_power | bangbang |
|---|---|---|---|---|---|---|---|---|---|
| 0.00 K | 0.1 K | 0.754 | 0.753 | 0.859 | 0.827 | 0.765 | 0.713 | 0.742 | 0.660 |
| **0.02 K** | **0.1 K** | **0.755** | **0.753** | **0.852** | **0.770** | **0.763** | **0.714** | **0.690** | **0.662** |
| 0.05 K | 0.1 K | 0.789 | 0.787 | 0.861 | 0.685 | 0.765 | 0.703 | 0.587 | 0.663 |
| 0.00 K | 0.5 K | 0.773 | 0.833 | 0.865 | 0.807 | 0.693 | 0.670 | 0.737 | 0.635 |
| 0.02 K | 0.5 K | 0.755 | 0.816 | 0.858 | 0.800 | 0.698 | 0.671 | 0.728 | 0.635 |
| 0.05 K | 0.5 K | 0.746 | 0.806 | 0.851 | 0.797 | 0.703 | 0.674 | 0.717 | 0.635 |

Bold is the default; the 0.5 K rows add an hourly report. At the 0.1 K
threshold TPI leads PID up to about 0.02 K of noise and falls behind it
at 0.05 K; at 0.5 K it leads at every noise level. Read the ranking of
TPI, PID, `heating_power` and MPC v2 as dependent on the sensor. MPC v2
learns the sensor's reporting threshold from the steps between readings,
treats a repeated value as "still within that threshold" rather than as
a fresh measurement, and weighs valve moves more heavily the coarser the
threshold is. A noisy 0.1 K sensor reports uneven steps and so counts as
somewhat coarser, which is why 0.05 K of noise costs MPC v2 no score here
(it gains 0.03) while it costs TPI 0.09. MPC v2 on the fixed 480 min
prior leads in every row.

The `mpc_v2` column is MPC v2's first day. Every scenario starts with
nothing learned, and until MPC v2 has seen three steps it treats the
sensor as a 0.1 K one. A 0.5 K sensor in a steady room takes hours to
show three. The `mpc_v2 learned` column starts every target bucket with
the threshold already learned (`--learned-sensor`), which is where it
stands once enough steps are stored; they survive restarts. On a 0.1 K
sensor the two columns agree; on a 0.5 K sensor the learned threshold
puts MPC v2 ahead of TPI. On a 1.0 K sensor with an hourly report, MPC v2
scores 0.697 on its first day and 0.785 learned, TPI 0.773 (mean of
three seeds). On the fixed 480 min prior MPC v2 scores 0.829 and 0.887
there, and one scenario drops: S05, a 1 K setpoint step on underfloor
heating, falls from 0.92 to 0.58 learned, about where TPI lands (0.61).
The sensor cannot show a step that small, and the first day scores
higher only because treating the sensor as fine happens to be right in
this scenario. As it ships, MPC v2 keeps S05 at 0.88 learned.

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

On the default scenarios the three rows score:

| row | overall | comfort | actuator | energy |
|---|---|---|---|---|
| `mpc_v2` | 0.755 | 0.952 | 0.272 | 0.987 |
| `mpc_v2+cold_start` | 0.753 | 0.948 | 0.272 | 0.985 |
| `mpc_v2+prior480` | 0.852 | 0.975 | 0.557 | 0.988 |

The 1500 min prior costs actuator wear above all. The learning moves
the mean little within the 3 h to 7 days a scenario lasts: the heat-loss
rate moves τ by up to about a quarter, and only S15 (a 24 h daily cycle)
accepts a fit, after 18 h, at τ 760 min. Every other scenario either
collects too few heat-up and cool-down phases or never fills the
buffer; [Service runs](#service-runs-service_runner) follow the
learning over two weeks. Four scenarios move by more than 0.03 against
`mpc_v2+cold_start`, all through the target buckets:

| scenario | cold start | as shipped | why |
|---|---|---|---|
| S02, 19 → 23 °C | 0.799 | 0.847 | the cold 23 °C controller settles with half the valve travel in hour 4 |
| S05, 20 → 21 °C underfloor | 0.885 | 0.829 | the cold 21 °C controller moves the valve about 60 % more while it settles |
| S06, 20 → 22 → 21 °C | 0.644 | 0.714 | three cold controllers settle closer to each target with less valve travel |
| S15, daily cycle | 0.644 | 0.675 | buckets +0.027, the accepted fit +0.004 |

The setback scenarios S14 and S16 move by at most 0.010: after each
setback the comfort bucket resumes the state it left. S37 and S38 hold a
constant setpoint; they lose 0.006 and 0.011 because the learned
heat-loss rate raises τ to about 1890 min.

### Known flow temperature (`mpc_v2+flow_temperature`)

The `mpc_v2` row with its plant model set to the scenario plant's
`T_water`, as if it were given the nominal flow temperature. The plain
`mpc_v2` row models 65 °C, as the integration does.
`mpc_v2+prior480+flow_temperature` does the same for `mpc_v2+prior480`. A fit is stored with
the flow temperature of the model it started from and is only used under
that one. The two rows differ only on plants whose `T_water` is not
65 °C. On S39 and S40 the heating curve moves the real flow temperature
around the nominal 35 °C; no controller sees that movement except the
oracle.

### Service runs (`service_runner`)

```sh
uv run python -m tests.benchmark.service_runner --plant-set rooms \
    --controller mpc_v2 --controller mpc_v2+prior480 --seeds 3
```

A scenario run starts every controller fresh and lasts hours. A service
run keeps one controller in one room for days, so what MPC v2 learns on
one day (the heat-loss rate, a re-identified plant, the state of each
target bucket) carries into the next. Each day is scored against the
oracle on the same day, as a run of its own. A day is 86400 s in every
room: the duration is never stretched for a slow room.

Two scenarios live in `service_scenarios.py`, outside the scenario
library. Both start at 18 °C and keep 21 °C from 06:00 to 22:00 and
18 °C otherwise:

* `setback_sine`: the outdoor temperature swings 0 ± 4 °C once a day.
* `winter_weather`: S37's synthetic winter weather with its sun, and a
  window open from 08:00 to 08:15 every day.

`--days` defaults to 14. A fit on a full buffer of 2016 samples takes
about 0.02 s and a run of 14 days about 1.4 s of CPU, so a sweep runs
in full: the seven rooms with three requested controllers and three
seeds, plus TPI, PID and the oracle, took 14 s with one worker per CPU
(`--jobs`) on a 14-core machine. The tests run one or two days;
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
* the headline: the mean days 8–14 score over the RC2 rooms with equal
  weights, ranked by that mean. Each room's regret is the better of TPI
  and PID in that room minus the controller's score, and the room with
  the largest regret is named; `!` marks a regret above 0.05
  (`--regret-threshold`) and never changes the order. TPI and PID run in
  every service run for this, requested or not. The RC3 rooms follow
  in a block of their own marked "(assumed)", in the RC2 order (the
  requested order when no RC2 room ran), because their wall layers are
  assumptions.

`--ladder` adds MPC v2 one production element at a time:
`mpc_v2+prior480` and `mpc_v2+cold_start` keep a fixed prior,
`mpc_v2+bucketed` adds a state per target bucket, `mpc_v2+bucketed+heat_loss`
learns the heat-loss rate, and `mpc_v2` adds re-identification.
`--restart-at-day N` restarts every controller at day N from what it
persists; MPC v2 then loses its sample buffer and its fit timer.

`setback_sine`, 14 days, three seeds, days 8–14:

| controller | RC2 mean | worst regret (room) | RC3 mean (assumed) | RC2 mean, day 1 |
|---|---|---|---|---|
| `mpc_v2` | 0.843 | −0.057 (real_kitchen) | 0.184 | 0.708 |
| `mpc_v2+prior480` | 0.814 | +0.120 (fast_small) ! | 0.237 | 0.833 |
| `tpi` | 0.700 | 0.000 (standard) | 0.536 | 0.741 |
| `pid` | 0.591 | +0.142 (real_kitchen) ! | 0.653 | 0.642 |
| `mpc_v2+cold_start` | 0.587 | +0.269 (fast_small) ! | 0.182 | 0.701 |

On one seed the ladder scores 0.815, 0.590, 0.584, 0.583 and 0.827 over
the RC2 rooms. Bucketing and the heat-loss rate move the mean by less
than 0.01; re-identification lifts it by 0.24. The fits:

| room (plant τ) | first accepted fit | adopted τ / gain | fits accepted / rejected / insufficient data |
|---|---|---|---|
| standard (480 min) | day 1.37–1.46 | 650–725 / 2.85–3.33 | 1 / 50 / 4 |
| real_living_room (570 min) | day 1.44–1.49 | 795–819 / 3.00–3.18 | 1 / 50 / 4 |
| real_kitchen (1011 min) | day 1.33–1.56 | 1195–1220 / 2.49–2.57 | 1 / 49–50 / 3–4 |
| fast_small (120 min) | day 0.45–0.96 | 118–130 / 1.53–1.57 | 3–6 / 37–52 / 1–16 |
| the three RC3 rooms | none | none | 0 / 0 / 56 |

In fast_small the first fit, at day 0.45, starts from the prior the
learned heat-loss rate has already moved to τ ≈ 1290 min and adopts
230 / 2.42; without heat-loss learning it starts from 1500 min and lands
on 387 / 5.0, clamped.

In the 10–22 h view MPC v2 in `standard` goes from a swing of 0.26 K
and 917 points of travel on day 1 to 0.14 K and 275 on days 8–14;
`mpc_v2+cold_start` stays at 0.25 K and about 790. In fast_small the
swing falls from 1.90 K to 0.14 K. The RC3 rooms keep a swing of about
5 K, since no fit is ever accepted there.

The heat-loss rate does not learn the room's free cool-down. It is the
drop of an idle stretch over the time to its lowest reading, and while
MPC v2 holds the setback that lowest reading comes hours after the
room reached 18 °C. With the valve shut, `standard` cools from 21 to
18 °C at 0.035 K/min (τ 433 min); the learned rate ends at 0.011 K/min
(τ 1377 min) without re-identification and at 0.016–0.021 K/min with
it, because the better plant changes how the controller holds the
room. In the RC3 rooms the rate falls to 0.003–0.005 K/min, so the
prior from it sits at the 2000 min upper bound, while
real_living_room_rc3, its wall at about 11 °C at 22:00 in steady
service, cools freely from 21 to 18 °C at 0.065–0.09 K/min.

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
estimate. Between 0.05 and 0.2, TPI stays first on the Bosch, Tuya and
Sonoff presets; on Tado it leads at 0.05, and MPC v2 at 0.1 and 0.2.
Absolute scores move by up to 0.13. The older `"heuristic"`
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
`pid_adapter`, `tpi_adapter`) serve as templates;
`mpc_v2_production_adapter` shows one that runs the production learning
around its controller.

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
├── service_scenarios.py  Multi-day scenarios for the service runs
├── service_runner.py     Keeps one controller for days and scores each day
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

`tests/test_regression_gate.py` runs `mpc`, `mpc_v2`, `mpc_v2+prior480`,
`pid`, `tpi` and `default` over five scenarios and holds each controller's mean
score per dimension above a floor recorded in `_FLOORS`, about 0.02
below the current value. A floor more than 0.04 below the measured mean
fails as well, and the message names the value to record. A change that
moves a controller therefore updates `_FLOORS` in the same pull request,
downward with a reason or upward to lock in the gain.
