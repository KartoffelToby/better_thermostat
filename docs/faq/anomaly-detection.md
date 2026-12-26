---
title: Heating fault & anomaly detection
description: How sensorless heating fault and anomaly detection works and what its repair issues mean.
slug: faq/anomaly-detection
---

Better Thermostat can monitor the room temperature response against the
expected heating and cooling dynamics to detect heating faults and
environmental anomalies without additional hardware sensors.

## Configuration switches

- **Anomaly Detection** — enables sensorless fault and anomaly detection for
  the thermostat. It is on for a new thermostat and for one that is upgraded
  from a version without the switch; a switch you turned off stays off. Turn
  it off to stop the repair issues and the findings of a room. When active,
  confirmed faults appear in the
  `anomalies` attribute on the climate entity and on the binary sensors
  described below, pause thermal model learning so fault data does not
  corrupt learned parameters, and raise Home Assistant repair issues for
  hardware faults.
- **Suspected Window Suppression** — when both **Anomaly Detection** and
  **Suspected Window Suppression** are enabled, a confirmed rapid heat loss
  (`unexpected_rapid_loss`) temporarily pauses heating as `suspected_window` for up
  to 60 minutes or until room temperature stops falling.

## Sensors

Three anomalies have a binary sensor on the device: **Suspected open
window**, **No heat delivery** and **Valve stuck open**. A sensor is on while
its anomaly is reported, so an automation can act on it.

The **Sustained heat loss** sensor shows the fourth anomaly as its state
`detected`. While it reports nothing it says why: whether the detector is
monitoring, paused, or reading a loss it does not count because the room is
above its target. It exists only while at least one TRV of the device uses
the MPC v2 calibration mode: only its observer can tell such a loss, so in
another room it would never report.

The **Heat supply** sensor says whether the radiators get heat: `normal`,
`night_setback` while the whole room gets no heat in the learned night
setback or up to 60 minutes before or after it, or `failure` while it gets no
heat outside of these hours. Its attributes
`setback_start` and `setback_end` hold the learned night setback as local
`HH:MM`. It exists for every device.

All five stand on the device's **Sensors** card. While **Anomaly
Detection** is off they are unavailable.

### When the boiler has a night setback

A boiler or heat pump with a night setback delivers no heat in the same hours
every night. That is no fault, so Better Thermostat raises no repair issue for
it. When the whole room got no heat in the same hours on two nights in a row,
it learns these hours, and the **Heat supply** sensor shows them. An automation
can act on its state `night_setback`.
[Heat supply](/setup/entities/#heat-supply) describes how the hours are learned,
widened and forgotten.

If the night setback is intended, you can lower the target temperature of the
room for these hours. If it is not intended, change the schedule of the boiler
or heat pump.

### When Sustained heat loss starts, holds and pauses

- **Start.** The detector suspects a loss when the MPC v2 observer reads
  heat leaving the room, at least 0.007 K/min below what the room usually
  reads, and one of two signatures holds. The room must also be at most
  0.1 K above its target and must not have warmed up recently. The sensor
  reads `checking`, and after 10 minutes of this evidence it reads
  `detected`.
- **The passive rate.** How fast the room cools without heat. Better
  Thermostat learns it from the hours in which the room is idle. With a
  learned time constant it is the difference between room and outdoor
  temperature divided by that time constant. Better Thermostat takes no
  sample above 2000 minutes, so a time constant of 1700 minutes or more only
  says that the room cools no faster than that. The passive rate of such a
  room is the slower of that value and the learned heat loss rate. Between
  1250 and 1700 minutes the passive rate moves smoothly from the one to the
  other. The heat loss rate also stands alone while no time constant is
  learned or no outdoor temperature is known. It starts at 0.01 K/min and moves toward the room by a
  tenth with each idle period, so in a room that holds its heat well it is too
  fast for the first weeks.
- **What the room usually reads.** While a room heats, the observer reads
  the error of its radiator model as a disturbance. In a measured room with
  two TRVs it was about -0.03 K/min per fully open valve. Better Thermostat
  learns this heating shortfall and compares the observer's reading with the
  heating reference: the usual level plus the shortfall times the valve
  opening. The opening is the one that stood over the minutes the reading
  describes, not the one commanded with it. With the valve shut, the
  heating reference is the usual level.
- **Signature 1: the room cools faster than expected.** The room cooled over
  the last 60 to 90 minutes faster than expected, by more than
  0.0035 K/min. While the radiators are cold, the room is expected to cool
  at its passive rate. While a radiator gives off heat, the room is expected
  to hold. A radiator gives off heat when its TRV reads a temperature that
  rises by more than 0.02 K/min or stands more than 3 K above the room. This
  signature finds a loss the heating cannot cover.
- **Signature 2: the heating makes up for a loss.** The valve is open, the
  heating reference is learned, the room stands no higher than its target,
  and one of two readings of the last 60 to 90 minutes shows that the room
  gets heat. Either the room is held: it did not fall by more than one 0.1 K
  sensor step (its slope is at least -0.002 K/min). Or it falls slower than
  its passive rate by at least 0.005 K/min. An open door or window that the
  heating makes up for shows this way. Such a loss falsifies what the
  controller learns, so it is found and holds learning too.
- **After a target change.** The slope of signature 2 reads only the time
  since the target last changed, and it is unknown for the first 60 minutes.
  A room held at its old target says nothing about how the heating holds the
  new one, and the observer reads the heat that has not arrived yet as a loss.
- **Learning phase.** The heating shortfall counts as learned after 6 hours
  of heating steps. Until then, signature 2 is off and the observer's
  reading is compared with the usual level alone. The shortfall learns from
  every heating step in that phase, also while a loss is found. After it,
  the shortfall learns only while the sensor reads `monitoring`, the radiators
  hold their heat and learning is not paused, and it moves by at most
  0.01 K/min per fully open valve per hour of heating. A radiator that reads
  1 K or more below its highest reading of the last hour does not hold its
  heat, also not between two starts of the burner. A door that opens after the
  learning phase is so found before the shortfall can take it in. In both phases the
  shortfall learns nothing while a contact is open, while the room
  [recovers from it](/setup/pause-learning/#after-airing-the-room), or while **No heat
  delivery**, a rapid loss or **Valve stuck open** is in question. The
  sensor attribute `heating_reference` reads `learning` or `learned`. The
  shortfall survives a restart; in the first hour after it the sensor reads
  `paused` and the shortfall does not move.
- **With an open valve, heat has to arrive.** When the valve opens and the
  boiler delivers nothing, as at the start of a night setback, the observer
  reads the missing heat as a loss. So with an open valve neither signature
  starts a loss unless one of these signs shows heat:
  - a TRV warms by more than 0.02 K/min,
  - a TRV stands more than 3 K above the room,
  - the room falls slower than its passive rate by at least 0.005 K/min over
    the last 60 to 90 minutes.

  The last two signs can also come from heat the radiator stored before the
  supply stopped. The second one does not count for a TRV whose radiator has
  cooled down, and the third one does not count when every TRV reads such a
  radiator. A radiator has cooled down when its TRV reads 1 K or more below
  its highest reading of the last hour. A burner that cycles does that to a
  hot radiator too. So a TRV that still stands at least 6 K above the room and
  has lost less than 40 % of what it stood above the room counts as hot.
  The rule holds off a new loss only: a found one ends as described under
  "Hold" and "Pause". With the valve shut, or while its opening is not known
  yet, the rule does not apply.
- **One pause for one outage.** The sensor reads `paused` once this rule holds
  back a loss that would count otherwise. It then stays `paused` until the
  valve shuts, or until heat has arrived for 10 minutes. Because heat was
  missing before, the third sign counts then only next to a TRV that reads at
  least 0.5 K above the room. While the detector reads no loss, the sensor
  reads `monitoring`, also in the minutes after the valve opened and before
  the radiator warms.
- **A room that has warmed needs no TRV to show it.** A wall thermostat reads
  the room, and some TRVs read less than the room. Next to them the pause ends
  once the room rose by at least 0.003 K/min over the last 60 to 90 minutes,
  about 0.3 K, and does not fall now. After a warm-up that is about 70 minutes
  after the target rose. This sign does not count while every TRV reads a
  radiator that has cooled down: the rise is then older than the outage.
- **What this rule costs.** It costs most next to a TRV that shows little of
  its radiator:
  - *A TRV that reads its hot radiator less than 3 K above the room, in a room
    that cools slower than 0.005 K/min by itself.* Once the room is held, nothing
    can show the heat. A loss with an open valve is not found there, and the
    sensor reads `paused` until the valve shuts or the room warms. A loss with the
    valve shut is still found.
  - *A TRV that reads the room, or at most about 1 K above it, as with floor
    heating and a wall thermostat.* When the supply stops in a room that was
    held, nothing shows it at first. In the benchmark most of these outages read
    `detected` for 6 to 56 minutes, until **No heat delivery** suspects the
    supply. Next to a TRV that shows more of its radiator, no outage did.
  - *Floor heating with such a TRV.* The room falls by 0.5 K before the floor
    makes up for an open door. Next to a TRV that shows no heat, that reads as a
    missing heat supply. In the benchmark every open door raised **No heat
    delivery** there after 2 to 5 hours and none was found as a loss.
  - *Changing targets.* A door that opens shortly after a warm-up can be found
    later or not at all.
  - *A supply in bursts.* A TRV that stands less than 6 K above the room reads
    each pause of the burner as a radiator that has cooled down. A door can be
    found later there, or be found a second time.
- **Why an hour.** Many room sensors report in steps of 0.1 K, up to an hour
  apart while the room cools slowly. Over a few minutes such a room reads
  flat between two steps and steep at each step. Over an hour the steps
  average out, so one step neither hides a steady fall nor fakes one.
- **Hold.** A found loss stays `detected` while the observer's reading and
  one of the two signatures agree. While an open valve brings no steady heat, as
  between two starts of the burner, it holds down to 0.004 K/min below the usual
  reading: the valve opens further then, which moves the usual reading. With
  steady heat it ends below the 0.007 K/min it started on. A target change does
  not end it either, although the slope of signature 2 is unknown then. When
  they stop agreeing, the loss clears after 90 minutes without evidence: the
  room's cooling is read over up to 90 minutes, so the evidence cannot say
  sooner that a loss is gone. A room that keeps falling faster than expected
  stays `detected`, and so does a held room while the heating makes up for the
  loss. One such loss gives one `detected`.
- **After the door closes.** A found loss holds learning, and the MPC v2
  controller then holds its observer's disturbance: it still reads the door.
  The heating that made up for the door lifts the room above its target,
  and a room above its target is no loss the heating makes up for. So
  `detected` and the hold on learning last at least 90 minutes after a door
  closes. In the benchmark room the loss had cleared 4 hours after the door
  closed.
- **When a closed door stays found for longer.** After a small door the room
  can stand at or just below its target for hours, and nothing shows then that
  the door is closed. In a room that cools as slowly as the slowest measured
  one, a door of 0.01 K/min that was open for 6 hours mostly stayed `detected`
  for 8 to 20 hours after it closed. A larger door can do the same there.
  Learning is held for that time, but for no more than 24 hours from the first
  `detected`. A target that keeps changing has the same effect in every room:
  with a change every 45 minutes a closed door can stay `detected` until the
  target rests.
- **No measured cooling, no loss.** The detector starts no loss in a room
  that Better Thermostat has not read for a full hour, for example in the
  first hour after a start or after a window closed. The sensor then reads
  `paused`, so it does not claim to watch a room it cannot judge.
- **An open valve on a room that falls at its passive rate is no loss.** The
  room is not held and cools no faster than without heat, so neither
  signature holds. A missing heat supply is the case of **No heat
  delivery**.
- **The first hour after the door opens.** The room dips while the valve
  opens further, and then recovers. In a room with a passive rate of
  0.005 K/min or more, signature 2 already holds during a dip that is slow
  enough. In a room that cools slower than that by itself, a slow fall proves
  no heat: signature 2 holds there once the room no longer falls by more than
  one sensor step.
- **Pause.** The detector does not judge the room while the **No heat
  delivery** detector suspects a missing heat supply, has found one, or
  waits for its recovery. A radiator without heat, for example during a
  night setback of the boiler, is no loss of the room. The sensor reads
  `paused`, a suspected loss is dropped and a found loss clears. The pause
  follows that detector, so one TRV reading does not switch it on and off.
  A mere suspicion does not pause the detector while the room itself shows
  that it gets heat: it falls slower than its passive rate by at least
  0.005 K/min, or by at least 0.0025 K/min once a loss is found. A room that
  warms up to a new target shows it as well, next to a TRV that reads at least
  0.5 K above the room. A TRV that reads its hot radiator as lukewarm raises
  such a suspicion. A suspicion that does pause it counts as the one pause of
  an outage above.
  That detector needs the room at least 0.5 K below its target. Above that,
  a room whose radiators stay cold is expected to cool at its passive rate,
  which is no loss.

### When Additional heat source starts and ends

The **Additional heat source** sensor is no anomaly and pauses nothing. It
reads the same observer and the cooling of the room, with the radiator at
rest. The radiator comes to rest 90 minutes after the valve shut. The cooling
is read only from then on, so a source can start 150 minutes after the valve
shut at the earliest:

- **Start.** The observer reads at least 0.005 K/min more heat than the room
  usually gains, smoothed over about an hour, and over the last 60 to
  90 minutes the room rose by at least 0.0015 K/min and moved at least
  0.0055 K/min above its passive rate.
- **End.** The gain falls below 0.002 K/min. Or the room falls again: faster
  than 0.3 times its passive rate, or with less than 0.003 K/min between its
  slope and its passive rate.
- **Strong.** The gain is at least 0.015 K/min, and the room warms as fast as
  it would otherwise cool and moves at least 0.0135 K/min above its passive
  rate. It is weak again once the gain falls below 0.010 K/min, or the room
  warms at less than half that speed or moves less than 0.0095 K/min above
  its passive rate.
- **Why the room has to rise.** Hours into a night the walls still give their
  heat back, and a room falls slower than the passive rate its whole idle
  periods taught. In a room that cools fast this alone is more than a weak
  source. And a room that cools slowly stands still between two steps of its
  sensor.
- **In the first weeks.** The passive rate starts too fast for a room that
  holds its heat well. Until the idle periods have taught it, the sensor can
  read `weak` for hours in such a room without a source.
- **Why the room has to confirm it.** The usual level also learns while the
  room heats, and it then stands too low for a room at rest. Read alone, the
  observer would report a source for hours in a room that only cools down.
- **The radiator's own last heat.** A radiator warms the room for an hour or
  more after its valve shut. In a measured room the temperature rose by 0.4 K
  in that time. A window that reaches back into it would show a source after
  every heating cycle.
- **Unknown cooling.** In the first hour at rest, in the first hour after a
  start, while a window or door is open and in the hour after it closed, no
  source starts, and the sensor's attribute `reading` is `held`.

### Which losses Sustained heat loss finds

In the closed-loop benchmark room, with a room sensor in 0.1 K steps, a
door that the heating makes up for and that opens after the learning phase
is found once, within 3 hours, for every loss from 0.008 to 0.03 K/min.
That holds for 8 draws of sensor noise and two placements of the TRV's
sensor. From the first `detected` until the door closes, learning is held
at least 90 % of the time. After a restart of Home Assistant the open door
is found again within 2 hours and stays found.

The detector does not find, by design:

- **A door that opens in the learning phase**, the first 6 hours of heating
  after anomaly detection was turned on: the shortfall then learns the door
  as the room's usual reading.
- **A door that opens while the room warms up**, until the room no longer
  stands above its average of the last hours by more than 0.3 K and no
  longer rises faster than 0.005 K/min.
- **A loss below 0.007 K/min.**
- **A loss with an open valve in a room that shows no heat**, see "What this
  rule costs" above.

The detector can report a loss that is not there in one known case: a room
that cools very slowly, in the hours after its target was raised by 0.3 to
1 K. Its walls take up heat then, and the observer reads that like a door that
stands open. In the slowest benchmark room most such steps gave a `detected`
of some hours; in the two faster rooms none did.

[Entities](/setup/entities/#anomalies) describes the binary sensors and their
attributes, and [Sustained heat loss](/setup/entities/#sustained-heat-loss)
every state of the sensor.

## Repair issues

Each repair issue names the **Anomaly Detection** switch of its room: turn
that switch off to stop the room's repair issues.

### Heating supply failure (`heating_supply_failure`)

All radiator thermostats in the room have commanded significant heating for an
extended period while the room remains well below target temperature and fails
to warm. A room fails to warm while it rises by at most 0.0015 K/min. Once the
failure is suspected it holds up to 0.005 K/min, because one 0.1 K step of the
room sensor looks like a warming room for a few minutes.

The issue is not raised inside a learned night setback, nor in the 60 minutes
before its start and the 60 minutes after its end, for a stretch without heat
that began in that span. A boiler that stops a few minutes early is so no
failure. A failure that lasts longer than that is raised, so an outage that
starts at night is found in the morning. An outage that began earlier, for
example in the evening, stays a failure through the night setback. The **No
heat delivery** sensor is on in either case.

**What to check:**
- Verify that the central boiler, heat pump, or circulation pump is switched on
  and supplying hot water.
- Check for system-wide fault codes or low water pressure on the heat source.

### Radiator thermostat not producing heat (`trv_no_heat_response`)

A single radiator thermostat in a multi-TRV room has commanded heating for an
extended period without delivering heat, while another thermostat in the room
responds normally.

**What to check:**
- Bleed air from the affected radiator.
- Inspect the mechanical valve pin beneath the thermostat head to ensure it is
  not seized closed.
- Verify that the thermostat head is firmly mounted on the valve body.

### Leaking or stuck-open radiator valve (`valve_leak_detected`)

The room continues to warm significantly above the target temperature even
though the radiator thermostat has been commanded closed (`0 %`) and residual
radiator heat has already dissipated.

When **Valve maintenance** is enabled for the affected thermostat, Better
Thermostat automatically triggers a one-shot valve exercise cycle (at most once
every 24 hours) to help dislodge scale or debris on the valve seat.
The exercise opens the valve fully, so it waits while a window or door
contact is open and runs once the contact has closed.

**What to check:**
- Inspect the thermostat head mounting and adapter ring to make sure the pin is
  pushed all the way closed.
- Remove the thermostat head and check whether the valve pin moves freely and
  seals when depressed.

The repair issues clear automatically once the room temperature
response returns to normal.
