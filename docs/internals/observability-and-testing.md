---
title: Observability and testing
description: The flight recorder, the write log, the diagnostics download, the annunciation attributes, and the test strategy.
sidebar:
  order: 7
---

## Mode annunciation

Degradation is never silent. The climate entity exposes:

- `control_mode` — the fail-soft rung (`optimal`, `sensor_fallback`,
  `hold`),
- `degraded_for_seconds` and `unavailable_sensors` — what is degraded, since
  when,
- `calibrator_health` — per TRV, whether its calibration controller is
  healthy, has self-healed, or shows oscillating output.

Entering degraded mode raises a repair issue (suppressed during the
five-minute startup grace window so slow cloud integrations do not
alarm) which clears itself on recovery.

## The flight recorder

Because `decide()` is pure, recording the tuple
`(snapshot, pre-decide state, desired)` per control cycle is enough to
reproduce any decision offline. `core/recorder.py` keeps a bounded ring
of the last 50 decision tuples; the **diagnostics download**
(Settings → Devices & services → Better Thermostat → Download
diagnostics) exports it alongside the configuration and device states.

`replay()` feeds an exported tuple back through the kernel and compares
the result, so a bug report's diagnostics file answers *why* Better
Thermostat did what it did, deterministically, on the developer's
machine. A
completeness test forces every new field of the recorded types through
the export/reconstruct round-trip, so the replay side cannot silently
drift from the dataclasses.

## The write log

The flight recorder says what was decided; the write log says what went
out. `core/write_log.py` keeps one log per TRV, with a separate list of
entries for each write channel, and the diagnostics download exports it as
`write_log`. An entry is one of:

- `sent`, `failed` or `cancelled` — a write with its value, its attempts and,
  for a failure, the type of the error. The message of the error is left out
  because it can name hosts and accounts. `confirmed_at` is when the TRV
  first reported the value after the write. `last_confirmed_at` is when it
  last did so after the value was written again, and is missing until then.
- `reported` — the TRV moved to another setpoint or mode than the one last
  written, or came back to it afterwards. This is where a late wake-up
  setpoint or a turn at the TRV shows up between two writes.
- `pending` — the write was still under way.

The TRV can confirm four things: the setpoint, the mode, the offset and the
valve position. An external temperature is never confirmed. An offset or a
valve position counts as confirmed when the control loop would count it as
held, with the same tolerance. A value further off confirms nothing, and a
change smaller than the tolerance is confirmed by the old value too. A
position that a quirk writes into several numbers needs each of them to show
its value within the tolerance.
Some writes stay without a confirmation although the TRV took them: a TRV may
not report its valve position at all, an entity with an assumed state only
repeats what was sent to it, and an integration may pass on no report when a
TRV repeats the value it already holds, as MQTT does. A released TRV confirms nothing. An offset or a
valve position that differs from the written one gets no `reported` entry.

Equal entries in a row share one with a `count`. A channel keeps its last 100
entries. A loop that alternates between two values would push out its own
cause, so once 30 write entries fall within an hour, the entries of that hour
and the five before it are kept apart as `burst_start`. `days` counts writes, attempts
and failures per local day and channel, for the seven latest days with a
write. An attempt is one call of the adapter or quirk, which can send more
than one radio message.

The value is the one commanded: an adapter that clamps an offset or snaps it
to an option the TRV offers logs the result, and a quirk that opens the valve
a little further before closing it logs both positions. An external
temperature is logged as the device's input takes it, in degrees Celsius. A
write an adapter or quirk answers without sending a command is not in the log.

The log holds the writes of the delegate, the setpoint, mode and
external-temperature writes of the model quirks, and nothing else: child
lock, initial tweaks, preset and sensor selectors and the cooler are not in
it. When a quirk's own setpoint or mode write fails and it leaves the value to
the adapter, only the adapter's write is logged. A refused valve position or
external temperature is logged as `failed`, without the type of the error.

`utils/write_log.py` stores the logs in a store of their own, at most five
minutes after a change and when the entry unloads or Home Assistant stops.
Nothing of the log becomes an entity state or an attribute, so the recorder
database does not grow with it.

## Test strategy

Four nets with distinct failure modes they catch:

1. **Pure unit tests** (`tests/unit/` holds the bulk, and further unit
   test files sit directly in `tests/`) — the core is HA-free,
   so the kernel, the regions, the safety hull, and the recorder are
   tested without mocks; the shell is tested against `MagicMock`
   entities. The core is covered exhaustively: every branch of the
   decision path and every region transition has a test.
2. **Integration tests** (`tests/integration/`) — a config entry driving
   a simulated climate entity inside a running Home Assistant
   instance. They exist because a control path that silently writes
   nothing keeps every unit test green: the assertions are the service
   calls that arrive at the device. Covered end to end: startup sync,
   window → OFF, restore after restart, unload/reload, and the
   reconciler healing a dropped write.
3. **The calibration benchmark** (`tests/benchmark/`) — a pure thermal
   simulation comparing all controllers across 38 scenarios. Seeded
   and deterministic, so two runs are byte-identical: refactorings of
   the calibration code are proven behavior-preserving by diffing the
   benchmark output before and after.
4. **Golden replays** (`tests/fixtures/replay_corpus/`) — committed
   decision tuples for startup, maintenance, mode OFF, an open window,
   an open door, no call for heat, heating, the SENSOR_FALLBACK and HOLD
   rungs, and an unreachable TRV, pinned byte-stable. An intentional
   kernel change regenerates them
   (`BT_REGEN_GOLDENS=1`) and the diff shows exactly which decisions
   changed.

The standby contract, the no-raw-dict-access guard, and the controller
state-threading contract each live in their own file, so a regression
reads as a broken contract rather than an incidental unit failure.
