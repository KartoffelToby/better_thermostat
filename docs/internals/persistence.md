---
title: Persistence
description: What survives a restart, what is rebuilt from live data, and how poisoned state is absorbed.
sidebar:
  order: 6
---

Of what Better Thermostat stores itself, only state with learning value
persists, and next to it the write log that bug reports draw on.
Everything that can be re-derived from live observations is
rebuilt after a restart instead of restored, because a persisted
conclusion could only pin stale knowledge whose inputs are gone. The
user inputs Home Assistant restores on its own sit outside that line.

| Data | Lifecycle | Home |
|---|---|---|
| Configuration (sensors, delays, tolerances) | set once at setup | config entry → `BtConfig` |
| Live operating values (temperatures, computed setpoints, flags) | rebuilt per observation | `BtRuntime` + the regions |
| Controller state (PID/MPC/TPI), thermal stats, filters | learned, persists | `StateManager` (HA Store) |
| Night setback (the setback window, its last confirmation, the supply episodes of the last two days) | learned, persists | `StateManager` (HA Store), section `night_setback` |
| Heating shortfall of the anomaly evidence tracker and the heating time it learned from | learned, persists | `StateManager` (HA Store), section `heating_shortfall` |
| PID parameters | persists | `StateManager` (HA Store), inside the PID controller state |
| Climate target and HVAC mode | persists | `RestoreEntity` (HA-owned) |
| Running boost (start, preset before it, whether the room was below the target) | persists | `RestoreEntity` of the climate entity, as its `boost_started_at`, `boost_preset_before` and `boost_was_below_target` attributes; a start that is no time or lies in the future counts as the startup |
| Release devices switch | persists | `RestoreEntity` of the climate entity, as its `devices_released` attribute, read before startup writes to any device |
| Release switch of each TRV | persists | `RestoreEntity` of the climate entity, as its `released_trvs` attribute (a list of entity ids), read before startup writes to any device; a TRV no longer configured drops out |
| Room switched off by a TRV without an off mode reporting its minimum | persists | `RestoreEntity` of the climate entity, as its `off_from_reported_minimum` attribute (that minimum, in the system unit), read only when the restored mode is off |
| Phase of a running absence, the user's hold and whether it is a boost that ends in the lowered room, the setting to return to, the *Learn return times* switch | persists | `RestoreEntity` of the climate entity, as extra data next to the state and not as an attribute; it belongs to the preset and target saved at the same moment |
| Times of the running absence, last answer of each presence source, past absences | persists | `StateManager` (HA Store), section `presence`; the past absences are private and are nowhere else |
| User inputs on the other helper entities (preset temperatures, valve max opening, child-lock switch) | persists | `RestoreEntity` (HA-owned) |
| Write log of each TRV | evidence for bug reports, persists | `RoomWriteLogs` (a HA Store of its own) |

The discrete mode flags (window open, startup, maintenance, degraded)
live in the kernel's regions and are exposed as derived read-only
properties. They have no second home. Of the regions only three are
persisted, as the table says: the night setback, because it learns over
days, and the running boost and the presence, because no observation
tells when they started. The others re-derive: lifecycle through the
startup sequence, window/maintenance/mode from the first events, the
ladder within one debounce window.

## One persistence axis

The `StateManager` is the single authority for learned state: one HA
Store per config entry, holding the per-key controller states
(PID/MPC/TPI), the thermal stats (heating power, heat loss), and the
runtime filters (temperature EMA, slope). The entity pushes its held
values into the store through one seam before every debounced save,
and hydrates from it at startup.

The filters describe the room only for as long as the downtime is short.
The EMA is stored with the wall-clock time of its last update, and the
first live reading after a restart is blended in over the real interval,
so a long stop hands the filter to that reading. The slope comes back
only when the stop was shorter than the EMA's time constant. A filter
stored without that time has an unknown age and is not restored; the
first live reading seeds it.

The night setback goes the other way round. A control cycle that changes
the setback window or the supply episodes hands the region to the
`StateManager` and schedules a save; the load puts it back into the
kernel state. The episode in progress is not stored, so a restart during
an episode starts a new one. A store without the section, or with a
section that does not parse, loads as nothing learned; an unreadable
section is named in the log. A window longer than 12 hours, one whose
start equals its end and one confirmed in the future load as nothing
learned too.

The heating shortfall of the anomaly evidence tracker rides on the
debounced save: the entity records it in the same seam as the thermal
stats, and the load hands it back to the tracker next to the night
setback. The store keeps the shortfall in K/min per full valve opening and
the heating time in seconds, not the weight of the openings it learned
from: a restored shortfall weighs as one learned at 50 % for its heating
time. A learned shortfall moves by at most 0.01 K/min per hour of heating
from the first heating step after the restore, and not at all in the first
hour, while the sustained loss watch reads `paused`. A store without the
section loads as a shortfall still learning. A
section of the wrong shape, a shortfall past the observer's 0.05 K/min
bound, or a heating time that is not a finite, non-negative number loads
the same way and is named. The tracker's baseline is not stored and
starts again at 0 after a restart.

The PID parameter numbers read their value from the PID controller state
in the store and write changes back through it; they do not restore Home
Assistant's last state, so their values come back once the climate entity
has loaded the store.

`RestoreEntity` remains only for data Home Assistant owns itself:
the climate entity's target/mode and the user inputs on the preset,
valve max opening and child-lock helpers. The legacy attribute fallback in the
restore path stays as a migration window for installations that predate
the store. It works per field: each old entity attribute (heating power,
heat loss) is read only when the store holds no value for that field. The
temperature EMA and slope are not read from attributes, since an
attribute carries no time to judge their age by.

## Keys follow the thermostat

Controller state is keyed `<unique_id>:<segment>:t<bucket>`: the entry's
unique id, the thermostat's entity id (or `group` for state the room's
thermostats share), and the 0.5 °C target bucket. A key without a bucket
whose last part is an entity id, `<unique_id>:<entity_id>`, names that
thermostat too; a key that names no thermostat is left alone by both
rules below. Because the entity id is part of the key, these rules keep the state attached to the device rather
than to the id:

- When the user gives a configured thermostat a new entity id, every key
  that names the old id moves to the new one, in each section (PID, MPC,
  MPC v2, TPI), before the entry
  reloads under the new id. A running thermostat moves the state it holds
  in memory, which its unload then saves. Otherwise the move is recorded
  and applied by whichever loads the stored state next under the entry's
  lock: the rename itself, after the final save of a thermostat being
  removed, or a thermostat being set up. The setup holds the lock from
  reading the store until it holds the state in memory, so neither reads a
  store the other is about to replace. The thermostat's own entities move
  their registry rows to unique ids built from the new id as well.
- The write log is keyed by the entity id alone. It moves along when the
  thermostat is running during the rename; otherwise the log of the renamed
  TRV starts empty.
- At load, after the legacy-store import, every key whose segment is
  neither a configured thermostat nor `group` is dropped. State learned
  for a removed thermostat would otherwise come back for whichever device
  is given its entity id next.

## Poison resistance

Persisted state is treated as untrusted input, absorbed at three
layers:

1. **Per field at load:** deserialization skips a wrong-typed field
   individually: it keeps its default and a warning names it. A
   non-finite value, or a stored null where the field's type has no
   `None`, poisons the whole stored entry, which then falls back to its
   defaults; a section or entry of the wrong shape is discarded the same
   way. A section this release no longer keeps is not read, and the next
   save leaves it out.
2. **Per store at load:** if deserialization itself breaks on an
   unexpected shape, the store starts fresh with a warning instead of
   killing the startup task, since relearning replaces anything a
   poisoned store could offer.

   The stored payload is copied aside only when load discards stored
   values as a whole: an unreadable store, or an entry or section reset
   by a poisoned value or a wrong shape. A field skipped for its type
   triggers no copy, so its default replaces the stored value on the
   next save. The copy goes into a `.corrupt` store next to the live one
   (up to `QUARANTINE_COPIES`, three copies per config entry, one per
   distinct payload; with all three taken, the newest is replaced).

   The copy is an attempt, not a guarantee. It counts once it loads back
   from disk as the payload. When the write fails or does not read back,
   whatever load discarded still falls back to defaults, the rest of the
   store keeps its loaded values, but the payload is held and every
   save is skipped, so the live store keeps it. The copy is tried again
   before each explicit save and, from the delayed save, after a backoff
   that starts at 60 seconds and doubles up to one hour. While Home
   Assistant stops, the Store only queues writes, so the retry waits for
   the final write, where the entity saves any held-back state after the
   copy is confirmed.
3. **Per cycle at compute:** the sanitize step heals whatever still
   reaches a controller (non-finite state, runaway gains, wound-up
   integrators) and annunciates the verdict as
   [calibrator health](/internals/safety-and-degradation/).
