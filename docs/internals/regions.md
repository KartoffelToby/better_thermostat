---
title: The regions
description: Eight orthogonal state machines gate the control law; controllers compute, regions gate.
sidebar:
  order: 2
---

Eight small, orthogonal state machines built from `core/fsm/` hold the
discrete concerns: is a window open, is maintenance running, which
fail-soft rung applies, has a thermal or valve anomaly occurred.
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
functions; none of them is persisted across restarts. They re-derive
from live observations: lifecycle through the startup sequence,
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
  interior door (900 s dwell, 900 s recovery, **24-hour liveness bound**).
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
the dwell. A loss already found stays until the observer's evidence
ends it, so an open door the heating makes up for keeps holding
learning.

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
