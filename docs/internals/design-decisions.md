---
title: Design decisions
description: The structural decisions and the chosen constants, with the anchor and revisit trigger for each value.
sidebar:
  order: 8
---

Two kinds of decisions live in this codebase, and the two need
different scrutiny. **Anchored thresholds** derive from a physical or
device-given limit; challenging them means challenging the anchor.
**Chosen constants** are engineering trade-offs between two named
pressures. They are legitimate to revisit, and this page names the
pressures so a revisit argues against the right thing.

## Structural decisions

**The snapshot is pulled, not maintained.** A per-cycle observation
guarantees every decision sees one coherent world and makes replay
deterministic. An event-maintained snapshot would buy nothing (the
write path is serialized anyway) and cost torn reads.

**Regions are not persisted.** Window, maintenance, lifecycle, mode,
ladder, reachability all re-derive from live observations, at the
latest within one debounce window. A persisted region could only pin
stale conclusions whose inputs are gone after a restart. Only state
with learning value (controller models, thermal stats, filters)
persists.

**Standby is tracking, never learning.** Entity-level estimates keep
converging while heating is suppressed; controllers neither integrate
error (windup) nor learn parameters from disturbance-flagged samples
(model poisoning: a window-open interval would teach the model that
heating does not work). Re-entry from held controller state plus fresh
estimates is what makes the transfer bumpless.

**Self-healing only for unambiguous pathologies; oscillation is
annunciation-only.** Non-finite state, runaway gains, and wound-up
integrators have crisp definitions and safe resets. An oscillation
detector with an automatic gain backoff would thrash the controller on
a false positive, which is worse than the oscillation it reacts to.
Backoff stays manual until the detector is validated against the
benchmark.

**No external readiness gate in front of actuation.** Closed-loop
learners bootstrap *through* actuation; an external "only actuate when
ready" gate would prevent them from ever warming up. The controllers
gate themselves (standby skips, gap resets), and capability/health is
annunciation.

**Reachability filters addresses and paces re-checks; it does not
retry writes.** An unreachable TRV is dropped from the addressed set
(boost excepted), because in Home Assistant writing to an unavailable
entity does nothing. Availability is push-based: a returning device
normally queues a control cycle through its own state event. The
region adds a re-check for the return that queues none: each cycle that
skips an offline TRV queues one cycle for the region's `retry_at`, 30 s
after the TRV went offline and doubling up to 600 s. That cycle only
re-observes; it sends nothing to the offline TRV. The doubling keeps a
long outage from queuing a cycle every 30 s, and the cap bounds how
long a silent return can go unnoticed to ten minutes. Flapping write
churn stays bounded by the write budget, and `offline_since` /
`retry_count` in the flight recorder serve outage analysis.

**HOLD keeps the last commanded state instead of handing over to the
TRV.** With no usable temperature anywhere, both options are blind;
keeping the last commanded state is the predictable one, and the frost
floor stays enforced. For a *single* dead TRV the hand-over happens
naturally: it receives no intent and its native thermostat continues.

**`unknown`/`unavailable` window readings count as closed.** Windows are
usually closed, and a lost sensor (e.g. a dead battery) must not stop
heating and leave the room cold; the frost floor still applies, and the
unavailability is surfaced separately. The reverse, treating an absent
reading as open, heats the street only when a window is actually open
but freezes the occupant on every dead battery.

**MPC v2 takes a flow temperature sensor, relative to its own mean, and no
fixed value.** The valve opening that holds a room depends on the radiator's
size relative to the flow temperature: a 65 °C model with a boiler-sized
radiator and a 35 °C model with a radiator about three times as large need
the same opening at every outdoor temperature. The radiator size is unknown,
so a reading is taken relative to its running mean, and water at the mean
counts as the 65 °C source. The mean weights every second equally until it
covers three days of heating. From then on it has a time constant of three
days. A constant flow temperature is therefore 65 °C by construction, and a
configured value would either be 65 °C too or, taken literally, be wrong: on
S39 and S40 it scores 0.903 and 0.916, against 0.953 and 0.924 for the
default and 0.973 and 0.939 for the sensor. Readings below 25 °C are water
standing in the pipe of a heat source that is off. They do not enter the
mean, so against an existing mean they are modelled as colder than the
source. Before the first warmer reading there is no mean, and the 65 °C
source applies. S29 and S33 run at a constant flow temperature and score the
same with and without the sensor.

The reading passes two smoothing stages of 15 min each. With a burner that
cycles by 20 K every 20 min, a controller that followed the raw reading moved
the valve by 10000 %/day, one behind the smoothing by 470 and one without a
sensor by 410. A burner that cycles every 40 min still costs valve travel, 1170
against 840 %/day. One stage of 30 min lets more of a 20 min cycle through
(670 %/day) at the same lag. The hot water pauses in S40 cost every controller
the same, the oracle included. To revisit the scores, run
`uv run python -m tests.benchmark.runner --controller mpc_v2 --controller mpc_v2+flow_sensor --controller mpc_v2+flow_temperature --per-scenario --scenario S29_heatpump_steady_state --scenario S33_ufh_asymmetric --scenario S39_heat_pump_heating_curve --scenario S40_heat_pump_hot_water`.
The burner-cycle figures come from a separate simulation that is not part of
the benchmark. It ran without MPC v2's 3 % write threshold.

## Chosen constants

| Value | What | The two pressures | Anchor / revisit trigger |
|---|---|---|---|
| **30 s** | write budget per TRV and channel | battery & radio load ↔ worst-case latency of a fine-tuning write | TRVs are battery devices on contended radio; write bursts are a real failure cause. 30 s caps a channel at ~120 writes/h while keeping deferred writes promptly delivered (safety writes bypass entirely). Faster budgets mainly buy more radio traffic rather than better control; room dynamics are far slower. |
| **10 min** | write budget per channel with the HomematicIP option enabled | radio duty cycle ↔ latency of following the user | Anchored: a HomematicIP head shares its access point's 1 % duty cycle (36 s of airtime an hour) with every other HomematicIP device, and it reads its own temperature every ten minutes. The first setpoint write after a user change of target or mode goes out at the 30 s pace. |
| **5 min** | periodic tick (Default, controller and balance modes) | control freshness without events ↔ pointless wake-ups | Room thermal time constants are tens of minutes; 5 min samples the plant several times per time constant. A faster tick could not act faster anyway, since actuation is bounded by the 30 s budget. |
| **5 min** | reconciler tick | healing latency for lost writes ↔ cost of observe+decide per tick | Lost writes are rare and not safety-relevant (those bypass and confirm); healing within minutes suffices. |
| **2 min / 5 min** | ladder down-debounce / up-stability | reacting to real outages ↔ flapping on sensor blips | Asymmetric on purpose: degrade quickly enough to matter, re-promote only after sustained recovery, which is classic reversionary-mode hysteresis. |
| **15 min** | watchdog stall threshold | catching a silent hang ↔ false alarms | Anchored: the 5-minute ticks guarantee a cycle at least every 5 minutes, so 15 minutes = three missed ticks = a real hang, not jitter. |
| **1 h** | maintenance max runtime | letting a slow valve exercise finish ↔ a dead run blocking control forever | A valve exercise takes minutes per TRV; an hour means the run died. The bound exists so maintenance can never block control permanently. |
| **3 s** | post-write propagation wait | reading the device echo as confirmation ↔ misreading it as an external change | Typical Zigbee/MQTT echo latency; without the wait, BT would treat its own write's echo as a user action. |
| **30 s** | wake-up window after BT switches a TRV on from off | adopting the maximum a TRV wakes with ↔ losing a real turn to the maximum | A TRVZB under ZHA moved the room target to its maximum 21 s after a window closed (#2979). Only the maximum, and on SwitchBot TRVs values within 0.15 °C of 26 °C (see below), are written over. Every other new setpoint reported in the window is a turn at the knob. A value recognised in the window stays ignored for as long as the TRV keeps reporting it; any other value after that is a turn. Lengthen it if a debug log shows a later wake-up report. |
| **60 s** | wake-up window for a reported 26 °C, SwitchBot TRVs under Matter only | adopting the 26 °C a TRV wakes with ↔ losing a real turn to 26 °C (± 0.15 °C) | SwitchBot TRVs under Matter reported 26 °C between 2 and 37 s after each switch-on, which was neither their maximum nor a setpoint they held before (#3128). The 0.15 °C tolerance covers a TRV with a fine step that reports the value a little off. People do choose 26 °C as a setpoint, so no other TRV is held to it. The TRV is identified by its manufacturer in the device registry, because Home Assistant gives a bridged Matter device no model id. |
| **max(0.05 K, half device step)** | reconcile setpoint tolerance | detecting lost writes ↔ fighting device quantization | Anchored: a device snapping a value onto its own grid moves it at most half a step; below that is float noise. Fighting quantization would re-send every 5 minutes and drain batteries. |
| **5 % of the entity's range, at least one step below** | reconcile valve tolerance | detecting lost valve writes ↔ fighting device-side modulation and quantization | Real lost writes look like 0 vs 80, not 77 vs 80. Measured in the valve entity's own units, so a 0–255 entity gets the same 5 points of opening as a 0–100 one. The step below covers ZHA truncating a number onto its grid; nothing rounds a value already on the grid upwards. |
| **4 reversals / ≥20-point swings / 10 samples** | oscillation detector | catching thrash ↔ false positives | Biased toward quiet (annunciation-only makes a miss cheap and a false alarm noisy). To be tightened against benchmark data. |
| **Per-gain plausibility bands** | runaway-gain reset (PID) | accepting any gain a user may set ↔ catching a corrupt stored value | Each gain has a fixed min–max band (`PID_GAIN_LIMITS` in `utils/calibration/pid.py`), the same range its number entity accepts, so a value set by hand cannot leave it; a stored gain outside its band resets the gains to defaults. |
| **5 min** | startup degraded-mode grace | alarming on real outages ↔ alarming on slow cloud integrations at boot | Weather/cloud entities routinely need minutes to come online after a restart. |
| **3 %, or a smaller change for 1 h** | valve opening MPC v2 sends | motor starts and radio messages ↔ following the plan | Shares the 3 % with PID. In the measured rooms the hour changes no score. In a noise-free simulated room the 3 % alone lets the valve jump back and forth around the right opening, 31 motor starts in 18 h against 2 with the hour and 8 without a threshold. A held change can add about 0.05 K of overshoot. |
| **24 h** | smoothing of the outdoor temperature MPC v2 plans with | reacting to weather ↔ reacting before the room does | The room model has no wall that stores heat, so an unsmoothed reading moves the valve hours too early. In the training rooms 12 h and 24 h score the same and 3 h slightly lower; 24 h is the value summer mode already keeps and refills from the recorder. Revisit if the model gains a wall. |
| **50 entries** | flight-recorder ring | covering the window around an incident ↔ diagnostics download size | With background ticks every 5 minutes, 50 tuples span hours around the moment a user hits "download diagnostics". |

When one of these constants changes, the table entry is the review
checklist: name which pressure moved and what evidence moved it.
