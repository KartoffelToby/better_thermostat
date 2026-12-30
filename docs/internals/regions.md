---
title: The regions
description: Twelve orthogonal state machines around the control law; controllers compute, regions gate, and one region only informs.
sidebar:
  order: 2
---

Twelve small, orthogonal state machines built from `core/fsm/` hold the
discrete concerns: is a window open, is maintenance running, which
fail-soft rung applies, does the valve rest, has a thermal or valve
anomaly occurred, in which hours does the heat supply stop each night.
Together they form the **regions** of the `KernelState`, and the door
region is a second instance of the window machine. The
[presence region](#presence-a-region-of-its-own) stands outside of it.
Two rules hold everywhere:

1. **Regions gate, controllers compute.** A region decides *whether*
   heating may happen; the continuous controllers (PID/MPC/TPI) decide
   *how much*. The two never mix. The airing region is the exception that
   gates nothing: it only informs the user.
2. **Regions never read each other's internals.** They compose through
   their inputs and through the decision cascade's precedence: data
   influence is allowed, state peeking is not.

All regions are plain frozen dataclasses with pure transition
functions. Three are persisted across restarts: the night setback,
because it learns over days, and the boost and the presence, because no
observation tells when they started. The presence is no part of the
`KernelState`. The others re-derive from live observations: lifecycle
through the startup sequence,
window/door/airing/maintenance/mode from the first events, the ladder within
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

## Airing: when an open window has done its work

```mermaid
stateDiagram-v2
    CLOSED --> AIRING: contact open
    AIRING --> FINISHED: temperature drop, humidity or time
    AIRING --> CLOSED: contact closed
    FINISHED --> CLOSED: contact closed
```

The region follows the raw window contact, ahead of the debounce of the
window region, and knows nothing of the door or of the window detection
switch. A contact that stops answering reports no closing: the airing
then ends when the window region commits to CLOSED, so the close delay
covers a short dropout. `decide()` does not read it. It takes the room temperature, the
relative humidity, the outdoor temperature and whether the room would be
heated with the window closed. FINISHED needs that last one to be true
and carries its reason; it is left only by the contact.

The humidity is judged in g/m³. AIRING therefore keeps the highest value
of this airing and the values of the last eight minutes. The airing goes
on only while the fall grows by a quarter every eight minutes, which the
vapour that air can hold ends within three hours for a room up to 40 °C.
The shell steps the region on contact and room temperature events and on
the one-minute ladder tick, so it needs no timer of its own. A
temperature event judges the temperature drop alone. The vapour comes
from two sensors whose reports arrive one after the other, and a pair of
one new and one old value would show a peak or a dip the room never had,
so the humidity is judged on the tick. It counts only once its sensor
has reported since the window opened.
[When an airing is finished](/faq/window-sensor/#when-an-airing-is-finished)
has the rule as the user sees it.

## Contact recovery: what an airing leaves behind

`core/fsm/contact_recovery.py` follows the window and door regions and
answers one question for every learner: is a contact open, or does the
room still recover from it. It is built like a region, but it gates no
heating, so it lives on the entity and not in the `KernelState`. Every
change of a contact region steps it (`advance_contact_recovery` in
`events/contact.py`).

- The recovery lasts as long as the contacts were open, within 15 and 120
  minutes, and counts from the moment the last contact reported closed.
- An opening within a recovery adds to the openings before it.
- An opening whose open delay never ran out is no opening. While it is
  pending, learning waits.
- An opening whose start or end no contact reported has an unknown length
  and gets the longest recovery: a contact was open at its first
  reading, it was lost while open or within its open delay, or Home Assistant
  restarted meanwhile. Each contact of the room can make the length unknown,
  also while another one is seen to close. An attribute update of an open
  contact changes nothing.
  The restart is read off the thermostat's saved state.

What reads the answer is described under
[Paused learning](/internals/calibration/#after-an-airing).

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
out. The Sleep preset postpones a due run by an hour as well while it keeps the valve still, whether or
not the room is heated: `waits_for_sleep_since` remembers the first hour a
due run was held back, and after `MAX_WAIT_FOR_SLEEP`, one day, the run
starts anyway. A tick outside Sleep resets that hour, also while the next
check is not due yet. A run an anomaly asks for waits the
same way. The HVAC mode is not a postpone reason: a valve held shut through a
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

## Quiet valve: one setting for the night

```mermaid
stateDiagram-v2
    none --> resting: Sleep heats the room (setting)
    resting --> resting: new target, or an hour old and outside the tolerance (new setting)
    resting --> none: Sleep ends, or a tier above heating applies
```

While the Sleep preset heats the room, the valve takes one answer of the
calibration, a **setting**, and rests on it. The region steps inside
`decide()` after the cascade and says when a setting is made. A new target
makes one at once. A room outside the tolerance makes one when the last is
at least `SETTING_INTERVAL_SECONDS` old, and the setting then carries a
`correction`, `open` or `close`. A setting for a new target or a new night in
a room above the tolerance carries `shut`: the valve closes entirely,
whatever opening the calibration plans for later in the night. Every tier above the heating rung and every
rung of the ladder below OPTIMAL end the quiet, so heating that resumes
starts with a setting of its own. Without a working room sensor the last
reading would judge the room all night. Valve maintenance commits no
decision while it runs, so the TRVs go back to the setting they had. The
interval runs on the monotonic clock, which a clock change in the night does
not move.

The region holds no command. The shell keeps the answer per TRV
(`utils/quiet_valve.py`, `Trv.resting_command`) and offers it to the writers
again on every cycle, so a TRV that lost it or was offline gets it later:

- A TRV driven by its valve rests on the opening. Its setpoint goes on
  following the TRV's own reading, which keeps the TRV's regulator off the
  valve.
- Any other calibrated TRV rests on its setpoint and its offset. For a
  closed valve the setpoint is no higher than the target less the
  tolerance. The setpoint that closed it in a warm room is one the room
  cools below within the hour, and the TRV would open by itself.
- An answer that does not follow the correction is turned down, and the TRV
  keeps what it holds. So does a TRV whose reading already keeps its valve
  closed.

The controllers answer a new setting for the hours to come
(`awaits_setting()`), not for the minutes until the next cycle. MPC v2 looks
for the one constant opening that keeps the modelled room closest to the
target over `REST_HORIZON_S`, three hours. MPC v1 and PID answer without the
limits that spread a move over several cycles. Otherwise a valve that stood
wide open in the evening would rest halfway to its night position.

MPC v2 learns from the nights (`mpc_v2_internals/rest_lessons.py`). How far
the room is from its target under the resting opening becomes a disturbance
rate, half of which corrects the opening chosen before the next night. The
lesson is taken while the valve rests, because the controller of the Sleep
temperature is not run by day. It is part of the controller snapshot. An
opening chosen more than an hour into the night takes no correction and
teaches nothing: the observer sees the night by then. An airing, a restart or
a correction does not begin another night; four hours without a rest do. A
fault takes the lesson of its night back.

What would drift away from a resting valve rests with it:

- `hvac_action` follows the resting commands (`resting_valve_heats()`):
  heating while one of them is open, idle while all are closed. Closed
  valves do not speak for a TRV that does not rest, such as one on No
  Calibration: the tolerance band decides then.
- PID, TPI and MPC v1 are not run. PID follows the room as in standby. MPC
  v2 observes the room under the resting opening without planning.
- While a valve rests, heating teaches no heating power, whichever TRV heats.

The user's maximum opening applies to a resting valve on every cycle. The
command keeps the opening it was given, and everything that reads it gets the
smaller of the two: the write, the shown action and MPC v2.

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
  interior door (600 s dwell, 5400 s recovery, **24-hour liveness bound**).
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

With an open valve a loss is suspected only while heat arrives
(`_open_valve_brings_no_heat`): an outage under an open valve reads like a
loss. The opening is the one in effect, `commanded_valve_percent` of the
heating reference; while it is `None` the rule does not apply. Three signs
show heat. An addressed TRV that warms counts at once. An addressed TRV more
than 3 K above the room, and a room that falls slower than its passive rate
by `parasitic_heated_room_margin_kelvin_per_min` or has warmed, are standing
signs: they last for about an hour after the supply stopped, on stored heat and
on a slope that still spans the heated time. So a TRV whose radiator has cooled
down does not count as hot, and the room's slope does not count while every
TRV with a known drop reads such a radiator (`_radiators_may_hold_heat`). A
found loss is not asked for a sign of heat.

A radiator has cooled down (`_trv_has_cooled_down`) when its TRV stands
`parasitic_cooled_trv_drop_kelvin` (1 K, more than one 0.6 K step of a coarse
TRV sensor) below its highest reading of the last hour
(`TrvReported.raw_temperature_drop_kelvin`). A burner that cycles does that to
a hot radiator in every cycle. A TRV that stands at least
`parasitic_hot_trv_min_excess_kelvin` (6 K) above the room and has lost less
than `parasitic_hot_trv_max_lost_share` (40 %) of its excess has not cooled
down. Both limits come from recorded rooms: the valve opened onto an outage
with the TRV 1.5 to 4.4 K above the room, and while heat arrived a TRV that was
1 K down still stood 6 K above it.

`AnomalyState.missing_heat` remembers that an open valve brought no heat. It
starts on a cycle whose loss would count otherwise, when the signature holds
and none of the other onset guards holds the loss off, or when the no-heat
detector questions the supply. The room's slope moves across its limits with
each step of a 0.1 K sensor, so it neither ends the slot nor starts it again.
The slot clears when the valve shuts, or when heat has been back for
`parasitic_dwell_seconds`. After heat was missing, a slow fall alone does not
show that it is back: a thermostat that has not learned yet how fast its room
cools takes any slow fall for heat. An addressed TRV also has to stand
`parasitic_returning_heat_min_trv_excess_kelvin` (0.5 K) above the room. Some
TRVs read a hot radiator below that, so the condition does not apply before.

A TRV that reads the room, as a wall thermostat of floor heating does, or less
never meets that condition. For it the room itself has to show the heat
(`_room_has_warmed`): `cooling_window_slope_kelvin_per_min` is at least
`parasitic_warmed_room_min_slope_kelvin_per_min` (0.003 K/min, two to three 0.1 K
steps over the window). The window still holds the rise when the supply stops
soon after a warm-up. So the rise counts only while the room does not fall now
(`temperature_slope` is not negative) and while `_radiators_may_hold_heat`.
Without these two conditions 30 of 72 outages that began 30 or 60 minutes
after a warm-up read as a loss in the closed loop, with them none.

While the slot is out of `clear`, `parasitic_loss_watch` reads `paused`. A
heating start with a cold radiator and no loss in question reads `monitoring`.
The slot is no fault: it has no code and gates no learning.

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
read `monitoring` on the last committed cycle, that cycle was no open valve
without steady heat (`open_valve_without_steady_heat`) and learning is not held,
and it moves by at most 0.01 K/min per hour of heating
(`LEARNED_SHORTFALL_MAX_DRIFT_KELVIN_PER_MIN_PER_HOUR`). A door that opens
after the learning phase lets the room fall too slowly for either
signature at first; the limit keeps the shortfall from taking it in before
it is found, and the watch, which reads `paused` for the first hour after
a restart, keeps a restored shortfall from learning a door that is still
open. In both phases an open contact, the recovery after it and a slot of
another anomaly than the sustained loss out of `clear` stop it. The store keeps the shortfall
and its heating time, see [persistence](/internals/persistence/).

A radiator between two burner starts gives off heat, so a loss can be judged
next to it, but it gives off less than its opening promises. For the shortfall
every drop of 1 K therefore counts as no steady heat, however hot the TRV is.

One signature starts a loss and holds it, so a constant input cannot
make the slot alternate between `active` and `clear`. A found loss holds on
two softer conditions. Its disturbance is frozen while it holds learning, and
the heating reference still moves with the valve opening. The valve opens
further while the burner pauses, so while `open_valve_without_steady_heat` holds
the shift has to shrink below `parasitic_loss_release_kelvin_per_min` (0.004
K/min) to end the loss. Next to radiators that hold their heat it ends below the
0.007 K/min it started on. And a slope that is unknown after a target change is
no news about a found loss. Next to the observer, one of two room readings has
to hold:

1. The thermal evidence's `cooling_residual_kelvin_per_min` stands more
   than half the loss threshold below zero: the room cools faster than
   expected, a loss the heating does not cover. The anomaly evidence
   tracker forms it from the committed room readings of the last 60 to 90
   minutes: the room's change less the change expected over them. A cycle
   whose addressed TRVs read no radiator giving off heat expects the
   passive rate; a cycle in which one does expects the room to hold.
2. The heating makes up for the loss: the reference is learned, its
   valve opening in effect is above 0 %, the room shows that it gets heat,
   and it stands no more than `parasitic_held_room_max_excess_kelvin` (0 K)
   above its target. What it shows is read from the thermal evidence's
   `cooling_window_slope_kelvin_per_min`, the room's own change over the
   part of the same window since its target last changed. That slope is
   unknown until this part spans 60 minutes: a flat hour at the old target
   is no sign of heat after a step. Either the room is held, with a slope of
   at least `parasitic_held_room_min_slope_kelvin_per_min` (-0.002 K/min, one
   0.1 K sensor step over the shortest window), or it falls slower than its
   passive rate by at least `parasitic_heated_room_margin_kelvin_per_min`
   (0.005 K/min). A room whose passive rate is smaller than that margin never
   shows heat by falling: its own fall is within the sensor's steps. A found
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
before the room has been read for 60 minutes without a break, starts no
loss, and `parasitic_loss_watch` reads `paused` then. The tracker publishes whether the reference is learned,
and the **Sustained heat loss** sensor shows it as the attribute
`heating_reference` (`learning`, `learned`).

While the room-level `no_heat_delivery` slot is `suspect`, `active` or
`recovering`, the region does not read the room: the slot is forced
clear and `parasitic_loss_watch` reads `paused`. `step` advances the
no-heat slot first, so both read the same phase. A slot in `suspect` does
not count while the room falls slower than its passive rate by
`parasitic_heated_room_margin_kelvin_per_min`, or by
`parasitic_heated_room_release_margin_kelvin_per_min` (0.0025 K/min) once a
loss is found. Nor does it count while the cooling residual stands
`parasitic_heated_room_margin_kelvin_per_min` above zero next to a TRV 0.5 K
above the room: a room that rises to a new target shows its heat this way
before its slope at that target is known. Heat arrives in such rooms, although
their TRVs may read a radiator less than 3 K above them. A found no-heat fault
always counts.

`no_heat_delivery` needs a room that does not warm. A new one starts while the
filtered slope is at most `no_heat_max_room_slope_kelvin_per_min` (0.0015
K/min). A suspected or found one holds up to
`no_heat_release_room_slope_kelvin_per_min` (0.005 K/min): one 0.1 K step of the
room sensor leaves a slope of 0.007 K/min behind, which takes minutes to fade.
A suspicion that ended at the start limit began its dwell again after each step.

The passive rate comes from `compute_expected_passive_slope`. Both inputs
are learned by `HeatLossTracker`: `heat_loss_rate`, the fall of the idle
room in K/min, and `cooling_time_constant_minutes`. The time constant
divides the difference between room and outdoor temperature. The tracker
bounds its samples at 2000 minutes, so from 1700 minutes on
(`BOUNDED_TIME_CONSTANT_MIN_MINUTES`) the slower of both falls is taken. Up to
1250 minutes (`TRUSTED_TIME_CONSTANT_MAX_MINUTES`) the time constant decides
alone. Between them the slope moves from the one to the other in equal ratios,
so no minute of the time constant moves it by more than 1 %. The three-minute
residual of `unexpected_rapid_loss` and `valve_stuck_open` and the heat source
flags read the same rate.

These values reach the tracker through `read_room_evidence`
(`utils/room_evidence.py`) alone. `build_snapshot`, the benchmark runner and the
replay command all call it. Temperatures go onto the 0.01 grid there. A value
in K/min never does: that grid makes 0 of every rate below 0.005, which is
every rate a tight room teaches.

The heat source flags of the tracker read the cooling only from the moment the
radiator came to rest, 90 minutes after its valve shut. The residual of the
loss detector still reaches back into the heating.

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
* An active episode is **explained** while the local time stands between
  60 minutes before the window's start and 60 minutes after its end, and
  only if it began in that span. An outage that begins just before the
  window is so explained from its first moment. An outage from the evening
  stays a failure through the night, and an episode still active after the
  window's reach is not explained by its next occurrence.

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
