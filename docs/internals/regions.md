---
title: The regions
description: Nine orthogonal state machines gate the control law; controllers compute, regions gate.
sidebar:
  order: 2
---

Nine small, orthogonal state machines built from `core/fsm/` hold the
discrete concerns: is a window open, is maintenance running, which
fail-soft rung applies, has a thermal or valve anomaly occurred, in
which hours does the heat supply stop each night.
Together they form the **regions** of the `KernelState`, and the door
region is a second instance of the window machine. Two rules hold
everywhere:

1. **Regions gate, controllers compute.** A region decides *whether*
   heating may happen; the continuous controllers (PID/MPC/TPI) decide
   *how much*. The two never mix.
2. **Regions never read each other's internals.** They compose through
   their inputs and through the decision cascade's precedence: data
   influence is allowed, state peeking is not.

All regions are plain frozen dataclasses with pure transition
functions. Only the night setback is persisted across restarts, because
it learns over days. The others re-derive from live observations: lifecycle through the startup sequence,
window/door/maintenance/mode from the first events, the ladder within
one debounce window, and reachability from the first snapshot (it
debounces nothing).

## Window: debounced open/closed

```mermaid
stateDiagram-v2
    CLOSED --> OPENING: sensor open
    OPENING --> OPEN: delay elapsed
    OPENING --> CLOSED: sensor closed again (false positive)
    OPEN --> CLOSING: sensor closed
    CLOSING --> CLOSED: delay elapsed
    CLOSING --> OPEN: sensor open again (false positive)
```

The *committed* phase rules the control law while a change is pending
(`effective_open` is true in OPEN and CLOSING). The region owns the
debounce timing: the queue handler sleeps exactly the remaining delay
the region asks for, re-reads the sensor, and re-steps until no
transition is pending. A delay reconfigured mid-flight changes the next
sleep, and a sensor that reverted cancels the transition. With a delay
of zero, the transition commits at the event itself.

## Door: a second window machine

The `door` region is a second instance of the window state machine,
fed by the door sensors with its own open/close delays. Window and
door gate independently: either region being effectively open turns
every TRV off without touching the mode. When both are open, the
window suppression reason wins the annunciation.

## Window detection: a mask over both

`KernelState.window_detection` is the user's **Window Detection**
switch, not a region. `decide()` reads the window and door regions only
while it is true; false, the cascade falls through to the heat demand.
The regions keep running with the switch off, so learning still sees an
open window, but they step with zero delays: there is no switching to
debounce. Turning the switch off therefore commits every pending
transition at once, a close delay included. Turning it on restarts each
region from CLOSED with the configured delays and the sensor's current
reading, so an open window waits out the open delay first. The flag is
restored from the switch's saved state before the thermostat's startup.

## Maintenance: valve exercise with a liveness bound

```mermaid
stateDiagram-v2
    IDLE --> DUE: schedule reached
    DUE --> RUNNING: run starts
    RUNNING --> IDLE: finished (reschedules)
```

The region exists to guarantee one invariant: a maintenance run must
never block control permanently. `is_blocking()` stops honoring a RUNNING
phase once it exceeds the maximum runtime (one hour), and finishing a
run always returns to IDLE. An open window postpones the schedule by an
hour; without any maintenance-enabled TRV the next check moves a week
out. The HVAC mode is not a postpone reason: a valve held shut through a
summer with the heating off is the one that seizes, so the exercise
runs with the thermostat set to OFF as well.

## Lifecycle: startup, running, stopped

INITIALISING → STARTING (grace) → RUNNING → STOPPING. While startup
runs, `decide()` addresses no TRVs; the initial device sync happens
right after the startup-finished transition. The grace window also
defers the degraded-mode warning so slow cloud integrations get time to
come online before the user sees a repair issue.

## Mode: the user's HVAC mode

A validated mirror of the user's selected mode (off / heat / cool /
heat-cool / auto), with the preset axis orthogonal to it. The mode tier
of the cascade reads it; setting the mode on the entity advances the
region.

## Control mode: the fail-soft ladder

OPTIMAL → SENSOR_FALLBACK → HOLD. Downgrades commit after ~2 minutes of
sustained capability loss; upgrades only after ~5 minutes of sustained
recovery. The asymmetry is hysteresis against flapping sensors. What
each rung does is described under
[Safety and degradation](/internals/safety-and-degradation/).

## Reachability: per-TRV online/offline

```mermaid
stateDiagram-v2
    online --> offline: reported unavailable (retry_at = now + 30 s)
    offline --> offline: retry_at reached, still offline (backoff doubles, max 600 s)
    offline --> online: reported available (record cleared)
```

Tracks per TRV since when it is offline (`offline_since`), how many
retries have elapsed (`retry_count`), and when the next one is due
(`retry_at`). The region steps inside `decide()` on every snapshot and
debounces nothing. The backoff starts at 30 seconds and doubles up to
ten minutes (`RETRY_INITIAL_S`, `RETRY_MAX_S`).

The shell consumes `retry_at`. Each cycle that skips an offline TRV
queues one control cycle for the region's `retry_at`
(`_schedule_reachability_retry` in `utils/controlling.py`, at most one
pending per TRV). That cycle writes nothing to the offline TRV; it
re-observes it, and while the TRV stays offline the region advances the
backoff and the next retry is queued. A TRV coming back normally queues
a cycle through its own state event; the retry cycles cover a return
that did not, so an offline TRV is re-checked at least every ten
minutes.

The effect on control is an address filter rather than a cascade tier:
unreachable TRVs are dropped from the commanded set and receive no
intent (except while boost heating is active, which keeps commanding so
the TRV catches up the moment it returns). The record also lands in the
flight recorder, where it serves outage analysis.

## Anomaly: sensorless fault detection with liveness bounds

```mermaid
stateDiagram-v2
    CLEAR --> SUSPECT: evidence on (since = now)
    SUSPECT --> CLEAR: evidence off
    SUSPECT --> ACTIVE: dwell elapsed
    ACTIVE --> RECOVERING: evidence off (since = now)
    RECOVERING --> ACTIVE: evidence on again
    RECOVERING --> CLEAR: recovery dwell elapsed
    ACTIVE --> EXPIRED: liveness bound reached
    EXPIRED --> CLEAR: recovery dwell elapsed
```

Evaluates four thermal and actuator fault classes inside `decide()`
whenever `KernelState.anomaly_detection` is enabled:

* `unexpected_rapid_loss` — unmonitored open window (180 s dwell, 300 s
  recovery, **60-minute liveness bound**).
* `sustained_parasitic_loss` — steady extra heat loss such as an open
  interior door (900 s dwell, 5400 s recovery, **24-hour liveness bound**).
* `no_heat_delivery` — room-wide supply outage when every addressed TRV
  stays cold across `valve_command_delay + 0.5 * tau_room`, or per-TRV
  failure when a sibling warms up.
* `valve_stuck_open` — per-TRV valve leak while heating is suppressed or
  commanded to zero (1800 s dwell, 900 s recovery, solar-excluded).

Continuous residuals and observer innovations are computed in the shell
and enter through `WorldSnapshot.thermal_evidence`; the region holds
only thresholds, dwell timers, hysteresis, and liveness bounds. Once a
liveness-bounded fault reaches `EXPIRED`, it stops gating learning or
heating while remaining visible in `DesiredState.anomalies` for
diagnostics. An open contact sensor resets `unexpected_rapid_loss` and
`sustained_parasitic_loss` immediately because the cause is already
known.

A new `sustained_parasitic_loss` is suspected only in a room no more
than 0.1 K above its target. Further above it the room is not short of
heat: what the observer sees as a loss is the room cooling toward its
target, or a wall taking up heat, a store the model of room air and
radiator does not carry. The 0.1 K keep a room held at its target,
whose reading stands a little above it now and then, from restarting
the dwell. A loss already found holds on the signature alone: the
onset guards cannot end it.

Nor is a loss suspected in a room more than 0.3 K above its average of
the last six hours, which the shell reports as
`ThermalEvidence.room_rise_kelvin`. After a warm-up the walls take up
heat for hours; a door opened in a held room cools it below that
average instead. The guard holds off a new suspicion only, as the
target guard does.

The signature also needs the observer to read heat leaving the room: a
negative disturbance, not only one below the baseline. The baseline
follows the room over twelve hours, so a gain that fades faster, as the
observer converges after a start, falls below it while heat still
enters the room.

The disturbance shift is read against the heating reference that the
observer reading carries (`ObserverReading.heating_reference`), at rest
and while heating. While a room heats, the observer disturbance carries
the error of the radiator model. The anomaly evidence tracker learns it as
the heating shortfall: the least-squares slope of the disturbance less the
baseline over the valve opening, averaged over the heating steps with a
time constant of 6 hours and kept inside the observer's narrowest bound
of 0.05 K/min. The disturbance of an observer step describes the interval
that just ended, so it is paired with the opening in effect over it: the
one commanded at the step before, which the reference carries as
`commanded_valve_percent`. The heating reference is the baseline plus the
shortfall times that opening, kept inside the same bound; at rest, and
while the shortfall is not learned, it is the baseline. A reading recorded
without a reference is read against the baseline. The baseline learns
from every observer step, the heating steps included.

The shortfall counts as learned after 6 hours of heating steps. In that
phase it learns from every heating step, also while the sustained loss is
suspected or found and while that finding holds learning: in a room where
each heating cycle reads as a loss, a shortfall that waited would never
learn. After it, the shortfall learns only while `parasitic_loss_watch`
read `monitoring` on the last committed cycle and learning is not held,
and it moves by at most 0.01 K/min per hour of heating
(`LEARNED_SHORTFALL_MAX_DRIFT_KELVIN_PER_MIN_PER_HOUR`). A door that opens
after the learning phase lets the room fall too slowly for either
signature at first; the limit keeps the shortfall from taking it in before
it is found, and the watch, which reads `paused` for the first hour after
a restart, keeps a restored shortfall from learning a door that is still
open. In both phases an open contact and a slot of another anomaly than
the sustained loss out of `clear` stop it. The store keeps the shortfall
and its heating time, see [persistence](persistence.md).

One signature starts a loss and holds it, so a constant input cannot
make the slot alternate between `active` and `clear`. Next to the
observer, one of two room readings has to hold:

1. The thermal evidence's `cooling_residual_kelvin_per_min` stands more
   than half the loss threshold below zero: the room cools faster than
   expected, a loss the heating does not cover. The anomaly evidence
   tracker forms it from the committed room readings of the last 60 to 90
   minutes: the room's change less the change expected over them. A cycle
   whose addressed TRVs read no radiator giving off heat expects the
   passive rate; a cycle in which one does expects the room to hold.
2. The heating makes up for the loss: the reference is learned, its
   valve opening in effect is above 0 %, the thermal evidence's
   `cooling_window_slope_kelvin_per_min`, the room's own change over the
   same 60 to 90 minutes, is at least
   `parasitic_held_room_min_slope_kelvin_per_min` (-0.002 K/min, one 0.1 K
   sensor step over the shortest window), and the room stands no more than
   `parasitic_held_room_max_excess_kelvin` (0 K) above its target. A found
   loss holds learning, and MPC v2 then holds its disturbance estimate, so
   the observer keeps reading a door after it closed. The heating that made
   up for the door lifts the room above its target; the last condition
   ends the evidence then.

A found loss recovers over 5400 s, the span of the cooling window: the
evidence cannot say a loss is gone faster than the window it is read over,
and a shorter recovery let the window's samples from before the valve
opened end a finding that was found again minutes later.

A room that falls at its passive rate with an open valve meets neither:
no heat arrives, which is the no-heat detector's case. The window spans
the steps of a 0.1 K room sensor, which the 3-minute
`slope_residual_kelvin_per_min` does not. A residual that is unknown, as
before the room has been read for 60 minutes without a break or while the
passive rate is unknown, starts no loss, and `parasitic_loss_watch` reads
`paused` then. The tracker publishes whether the reference is learned,
and the **Sustained heat loss** sensor shows it as the attribute
`heating_reference` (`learning`, `learned`).

While the room-level `no_heat_delivery` slot is `suspect`, `active` or
`recovering`, the region does not read the room: the slot is forced
clear and `parasitic_loss_watch` reads `paused`. `step` advances the
no-heat slot first, so both read the same phase.

A detector that reports nothing is reading a room without a loss, not
reading the room, or reading a loss it does not count. `parasitic_loss_watch`
tells the three apart from the state `step` returned, and the shell
publishes its value as the **Sustained heat loss** sensor.

The shell reads the room's slope under every block that only shuts the
valves (`hvac_off`, `no_call_for_heat`, `suspected_window`), so a
suspected window keeps the evidence it stands on while it suppresses
heating. Under an open contact, and while the devices are released,
starting up or in valve maintenance, the room is not read: the residual
then stands on a zero slope and `thermal_evidence.slope_measured` is
false. That residual keeps a loss from being suspected and is no
evidence of a `valve_stuck_open`. The valve exercise a stuck-open
finding asks for does not start under an open contact either: it
becomes due on the maintenance schedule, which postpones it until the
contact has closed.

## Night setback: the hours without heat supply

A boiler with a night setback delivers no heat in the same hours every
night, and the room-level `no_heat_delivery` anomaly reports each of
those nights. The `night_setback` region steps inside `decide()` right
after the anomaly region and reads two inputs: whether that anomaly is
visible in this step, and the local wall clock of the snapshot.

* A **supply episode** is one stretch of visible `no_heat_delivery`.
  The region records it, with its local start and end, when the anomaly
  clears. It keeps the episodes of the last two local days.
* Two episodes whose starts lie 12 to 36 hours apart and that share at
  least 30 minutes of the day learn the **setback window**: the span of the day from the earlier start to the later end.
  Times of day are compared on a 24-hour circle, so an episode and a
  window can cross midnight. A window longer than 12 hours is not
  learned.
* A later episode that overlaps the window confirms it and widens it to
  cover the episode. A widening past 12 hours is not applied; the
  episode still confirms.
* The window is forgotten 7 days after its last confirmation.
* An active episode is **explained** while the local time stands inside
  the window or less than 60 minutes after its end, and only if it began
  inside the window or at most 60 minutes before its start. An outage
  from the evening stays a failure through the night, and an episode
  still active after the window's reach is not explained by its next
  occurrence.

`NightSetbackParams` holds the limits. The region is read through
`learned`, `window.start` and `window.end` (local times of day),
`explained`, and `change`, which names a window `learned` or `forgotten`
in this step and is `None` otherwise.

The region steps only while anomaly detection is on. With the switch
off it stands empty, as the anomaly region does, so turning the switch
off forgets a learned window. It is the one region the stored runtime
state keeps: the window with its last confirmation and the episodes, not
the episode in progress. The flight recorder exports the whole region;
`night_setback_from_mapping` in `core/recorder.py` reads it back for both,
and refuses a window longer than 12 hours or without length.
