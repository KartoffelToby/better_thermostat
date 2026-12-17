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
`night_setback` while the whole room gets no heat inside the learned night
setback, or `failure` while it gets no heat outside of one. Its attributes
`setback_start` and `setback_end` hold the learned night setback as local
`HH:MM`. It exists for every device.

All five stand on the device's **Sensors** card. While **Anomaly
Detection** is off they are unavailable.

### When Sustained heat loss starts, holds and pauses

- **Start.** The detector suspects a loss when the MPC v2 observer reads
  heat leaving the room, at least 0.007 K/min below what the room usually
  reads, and one of two signatures holds. The room must also be at most
  0.1 K above its target and must not have warmed up recently. The sensor
  reads `checking`, and after 15 minutes of this evidence it reads
  `detected`.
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
  at its passive rate: how fast it cools without heat at the current
  outdoor temperature. While a radiator gives off heat, the room is expected
  to hold. A radiator gives off heat when its TRV reads a temperature that
  rises by more than 0.02 K/min or stands more than 3 K above the room. This
  signature finds a loss the heating cannot cover.
- **Signature 2: the heating makes up for a loss.** The valve is open, the
  heating reference is learned, and the room is held at its target: it did
  not fall over the last 60 to 90 minutes by more than one 0.1 K sensor step
  (its slope is at least -0.002 K/min), and it stands no higher than its
  target. An open door or window that the heating makes up for shows this
  way. Such a loss falsifies what the controller learns, so it is found and
  holds learning too.
- **Learning phase.** The heating shortfall counts as learned after 6 hours
  of heating steps. Until then, signature 2 is off and the observer's
  reading is compared with the usual level alone. The shortfall learns from
  every heating step in that phase, also while a loss is found. After it,
  the shortfall learns only while the sensor reads `monitoring` and
  learning is not paused, and it moves by at most 0.01 K/min per fully open
  valve per hour of heating. A door that opens after the learning phase is
  so found before the shortfall can take it in. In both phases the
  shortfall learns nothing while a contact is open or while **No heat
  delivery**, a rapid loss or **Valve stuck open** is in question. The
  sensor attribute `heating_reference` reads `learning` or `learned`. The
  shortfall survives a restart; in the first hour after it the sensor reads
  `paused` and the shortfall does not move.
- **Why an hour.** Many room sensors report in steps of 0.1 K, up to an hour
  apart while the room cools slowly. Over a few minutes such a room reads
  flat between two steps and steep at each step. Over an hour the steps
  average out, so one step neither hides a steady fall nor fakes one.
- **Hold.** A found loss stays `detected` while the observer's reading and
  one of the two signatures agree. When they stop agreeing, the loss clears
  after 90 minutes without evidence: the room's cooling is read over up to
  90 minutes, so the evidence cannot say sooner that a loss is gone. A room
  that keeps falling faster than expected stays `detected`, and so does a
  held room while the heating makes up for the loss. One such loss gives
  one `detected`.
- **After the door closes.** A found loss holds learning, and the MPC v2
  controller then holds its observer's disturbance: it still reads the door.
  The heating that made up for the door lifts the room above its target,
  and a room above its target is no loss the heating makes up for. So
  `detected` and the hold on learning last at least 90 minutes after a door
  closes. In the benchmark room the loss had cleared 4 hours after the door
  closed.
- **No measured cooling, no loss.** The detector starts no loss in a room
  that Better Thermostat has not read for a full hour, for example in the
  first hour after a start or after a window closed. It starts none either
  while the room's passive rate is unknown: Better Thermostat needs an
  outdoor temperature and a learned heat loss rate of the room for it. The
  sensor reads `paused` in both cases, so it does not claim to watch a room
  it cannot judge.
- **An open valve on a room that falls at its passive rate is no loss.** The
  observer then reads the heat the radiator model expects as missing. The
  room is not held and cools no faster than without heat, so neither
  signature holds. A missing heat supply is the case of **No heat
  delivery**.
- **The first hour after the door opens.** The room dips while the valve
  opens further, and then recovers. Signature 2 holds only once the room no
  longer falls by more than one sensor step and no longer warms up quickly.
- **Pause.** The detector does not judge the room while the **No heat
  delivery** detector suspects a missing heat supply, has found one, or
  waits for its recovery. A radiator without heat, for example during a
  night setback of the boiler, is no loss of the room. The sensor reads
  `paused`, a suspected loss is dropped and a found loss clears. The pause
  follows that detector, so one TRV reading does not switch it on and off.
  That detector needs the room at least 0.5 K below its target. Above that,
  a room whose radiators stay cold is expected to cool at its passive rate,
  which is no loss.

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

[Entities](/setup/entities/#anomalies) describes the binary sensors and their
attributes, and [Sustained heat loss](/setup/entities/#sustained-heat-loss)
every state of the sensor.

## Repair issues

Each repair issue names the **Anomaly Detection** switch of its room: turn
that switch off to stop the room's repair issues.

### Heating supply failure (`heating_supply_failure`)

All radiator thermostats in the room have commanded significant heating for an
extended period while the room remains well below target temperature and fails
to warm.

The issue is not raised inside a learned night setback, nor in the 60 minutes
after its end, for a stretch without heat that began inside the night setback
or at most 60 minutes before its start. A failure that lasts longer than that
is raised, so an outage that starts at night is found in the morning. An
outage that began earlier, for example in the evening, stays a failure
through the night setback. An issue raised up to 60 minutes before the night
setback begins is withdrawn when it begins, without a "resolved" logbook
entry, because the heat is still missing. The **No heat delivery** sensor is
on in either case.

**What to check:**
- Verify that the central boiler, heat pump, or circulation pump is switched on
  and supplying hot water.
- Check for system-wide fault codes or low water pressure on the heat source.

### Night setback detected (`night_setback_detected`)

The whole room got no heat in the same hours on two nights in a row, and
Better Thermostat learned these hours as a night setback of the boiler or
heat pump. The two stretches without heat must start 12 to 36 hours apart
and share at least 30 minutes of the day, so a night setback that starts
around midnight is learned too. The night setback runs from the earlier start
to the later end and is at most 12 hours long. The issue names the room and
the hours. It is a warning that you can ignore; an ignored issue stays
ignored, also across a reload of the thermostat and a restart of Home
Assistant.

The issue stays while the night setback is learned. A later night in the
same hours confirms the night setback and raises the issue not again. A
night that widens the night setback updates the hours in the issue; an
ignored issue stays ignored. The issue is withdrawn when the night setback is forgotten: after seven days
without such a night, when you turn the **Anomaly Detection** switch off,
and when you remove the thermostat. Turning the switch off forgets the
night setback. After the switch is turned on again, Better Thermostat
learns it again over two days.

**What to do:**
- If the night setback is intended, lower the target temperature of the room
  for these hours, or ignore the issue.
- If it is not intended, change the schedule of the boiler or heat pump.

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

The three fault repair issues clear automatically once the room temperature
response returns to normal.
