---
title: The regions
description: Eight orthogonal state machines around the control law; controllers compute, regions gate.
sidebar:
  order: 2
---

Eight small, orthogonal state machines built from `core/fsm/` hold the
discrete concerns: is a window open, is maintenance running, which
fail-soft rung applies. Together they form the **regions** of the
`KernelState`, and the door region is a second instance of the window
machine. The [presence region](#presence-a-region-of-its-own) stands
outside of it. Two rules hold everywhere:

1. **Regions gate, controllers compute.** A region decides *whether*
   heating may happen; the continuous controllers (PID/MPC/TPI) decide
   *how much*. The two never mix.
2. **Regions never read each other's internals.** They compose through
   their inputs and through the decision cascade's precedence: data
   influence is allowed, state peeking is not.

All regions are plain frozen dataclasses with pure transition
functions. Two are persisted across restarts, because no observation
tells when they started: the boost, and the presence, which is no part
of the `KernelState`. The others re-derive from live
observations: lifecycle through the startup sequence,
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

## Presence: a region of its own

`core/fsm/presence.py` decides whether a room is `present`, `away` or
`preheating`. It gates nothing, and `decide()` does not read it: its
phases become preset selections, which reach the cascade as any other
preset does. It gets the answers of the sources, the delays, the time and
the expected return as arguments.

The region is **not** a field of the `KernelState`. The flight recorder
exports that state with every decision into a file users attach to public
issues, and the region names the persons of a home. The entity keeps it in
`absence.region` instead, so an export cannot contain it. The preset an
absence selects is in the recording, next to its time, like any other.
[Persistence](/internals/persistence/) says where the region is kept over a
restart.

Before an absence only live answers count, so a source that fails starts
none. A running absence keeps the last answer of a silent source.

`observe()` takes the answers and never changes the phase, `advance()`
starts and ends an absence, `warm_up()` starts and ends the warm-up. The
shell (`utils/absence.py`) observes on every source event and on the
one-minute tick. It advances only while no TRV holds an unread report,
since such a report can be a turn by the user, which outranks a preset the
thermostat selects on its own.

`core/expected_return.py` estimates the return from past absences. It is
pure as well and compares in local wall time.

## Boost: a preset that ends

The region holds a running boost: when it started, the preset it
replaced, and whether the room was below the boost target since. It
gates nothing, and `decide()` does not read it. The shell asks it on
every accepted room temperature and on the one-minute tick whether the
boost is over. It is once the duration has passed since the start, or
once a room that was below the target has reached it. The target is the
one the heating compares with, target offset included. The room
temperature counts only on the OPTIMAL rung of the ladder below: on the
others it may be the internal temperature of a TRV on a hot radiator.

The shell then takes the path a preset selection takes, back to the
preset before, with two differences: the end never switches a room on,
and it is no user change, so the next writes keep their normal pace. A
report that a control cycle holds back can be a turn at a TRV, which
outranks the end. The boost runs on until the cycle has read the report,
and the end of the cycle asks again.

A boost selected while nobody is there interrupts the absence. The preset
before it is then the one the absence returns to, because the boost can
outlast the absence. If it ends earlier, the shell lowers the room again.

Duration and target are settings that can change during the boost, so
the region receives them with each question and stores neither. A start
ahead of the clock, after the clock was set back, becomes the present.
No boost is `None`, so a running one always has a start. Any other way
out of the Boost preset clears the region.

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
