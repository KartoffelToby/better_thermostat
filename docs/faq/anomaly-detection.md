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

All four stand on the device's **Sensors** card. While **Anomaly
Detection** is off they are unavailable.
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

All anomaly repair issues clear automatically once the room temperature
response returns to normal.
