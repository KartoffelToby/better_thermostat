---
title: Actions, triggers and conditions
sidebar:
    order: 8
description: The actions, triggers and conditions Better Thermostat adds to Home Assistant, their fields, and the device conditions it offers in automations.
---

Better Thermostat adds three actions, five triggers, five conditions and two device conditions of its own. Everything else, such as setting a target or a preset, goes through Home Assistant's `climate` actions, which every Better Thermostat accepts. The same goes for Home Assistant's climate triggers and conditions: *Thermostat started heating* or *Thermostat mode changed* work with a Better Thermostat as with any other thermostat.

## Actions

Each action targets one or more Better Thermostat climate entities. You find them under **Developer tools → Actions** and in the automation editor under **Add action → Better Thermostat**.

### `better_thermostat.reset_heating_power`

Sets the heating power the thermostat has learned back to its starting value. The thermostat then learns it again from the next heating cycles; the current value is published in the `heating_power` attribute and the heating power sensor.

Use it after a change that makes the learned value wrong, such as a new radiator or a room sensor in a new place.

This action takes no fields.

```yaml
action: better_thermostat.reset_heating_power
target:
  entity_id: climate.living_room
```

### `better_thermostat.run_valve_maintenance`

Runs the valve maintenance cycle now instead of at its next scheduled time: each valve is opened and closed so it does not get stuck. Only valves with valve maintenance enabled in the thermostat's settings take part.

The action fails with a message when no valve of the thermostat has maintenance enabled, or when a maintenance run is already in progress.

The action returns once the run has finished. If the thermostat is reloaded, disabled or deleted meanwhile, the run stops, puts each TRV back as it was before, and the action returns without an error.

This action takes no fields.

```yaml
action: better_thermostat.run_valve_maintenance
target:
  entity_id: climate.living_room
```

### `better_thermostat.reset_pid_learnings`

Clears the PID controller's state for this thermostat, on every TRV, including gains set by hand. Without further fields the controller starts again from its built-in gains.

| Field | Required | Description |
| --- | --- | --- |
| `apply_pid_defaults` | no | When `true`, sets the gains on every TRV. They apply at every target temperature. Default `false`. |
| `defaults_kp` | no | Proportional gain to write, 0 to 1000. Without it the built-in 60 is used. |
| `defaults_ki` | no | Integral gain to write, 0 to 100. Without it the built-in 0.01 is used. |
| `defaults_kd` | no | Derivative gain to write, 0 to 10000. Without it the built-in 2000 is used. |

The three gain fields only take effect together with `apply_pid_defaults`. The PID numbers on the device show the new gains as soon as the action has run.

```yaml
action: better_thermostat.reset_pid_learnings
target:
  entity_id: climate.living_room
data:
  apply_pid_defaults: true
  defaults_kp: 40
```

### `better_thermostat.reset_sleep_learnings`

Forgets what past nights taught [MPC v2](/calibration_algorithms/) about the valve opening for Sleep, at every Sleep temperature. Everything else the controller learned stays. The next night starts from what the controller works out on its own, see [Sleep keeps the valve still](/setup/presets/#sleep-keeps-the-valve-still). In the other calibration modes there is nothing to forget and the action changes nothing.

This action takes no fields.

```yaml
action: better_thermostat.reset_sleep_learnings
target:
  entity_id: climate.living_room
```

## Triggers

These triggers take a target: one thermostat, several, or every Better Thermostat in an area, on a floor or with a label. Other climate entities in the target, such as the TRVs in the same room, are ignored. You find them in the automation editor under **Add trigger → Better Thermostat**.

| Trigger | Fires when |
| --- | --- |
| `better_thermostat.target_temperature_reached` | The room gets from below its target temperature to the target or above it, because it warmed up or because the target was lowered. With a cooler, the lower end of the target range counts as the target. |
| `better_thermostat.device_error_detected` | The thermostat had no TRV in error and now has one: a TRV that is unavailable or does not take the setpoint written to it. A second TRV in error does not fire it again. |
| `better_thermostat.degraded_mode_entered` | A sensor of the thermostat drops out and Better Thermostat carries on without it. See [Degraded mode](/faq/degraded-mode/). |
| `better_thermostat.heating_blocked` | Something starts to keep the room from being heated. |
| `better_thermostat.airing_finished` | A window has been open long enough and only costs heat from then on. See [When an airing is finished](/faq/window-sensor/#when-an-airing-is-finished). |

Every trigger takes these options:

| Option | Values | Default |
| --- | --- | --- |
| `behavior` | `each`: every thermostat of the target fires on its own. `first`: only the first one fires. `all`: it fires once the last one follows. | `each` |
| `for` | How long the new state has to last before the trigger fires. | none |

`better_thermostat.heating_blocked` also takes `reason`, one or several of `devices_released`, `valve_maintenance`, `hvac_off`, `window`, `door` and `no_call_for_heat`. Without it, every reason counts. [Why the room is not heated](/setup/entities/#why-the-room-is-not-heated) says what each one means. A block that passes from one chosen reason to another does not fire again.

Better Thermostat names one reason at a time: the first of them that applies, in the order above. A chosen reason counts as ended while one you did not choose is named. Once the chosen reason is named again, the trigger fires again and `for` starts over. A valve maintenance run interrupts every reason except `devices_released` in this way: with `reason: hvac_off`, the trigger fires again after each run, although the thermostat was off all along. Choose `valve_maintenance` as well to bridge the run. The trigger then also fires when a run starts while nothing else blocks the heating. The condition `better_thermostat.is_heating_blocked` reads the reasons the same way.

This automation sends a message when a window has kept any room upstairs from being heated for half an hour:

```yaml
triggers:
  - trigger: better_thermostat.heating_blocked
    target:
      floor_id: upstairs
    options:
      reason:
        - window
      for:
        minutes: 30
actions:
  - action: notify.notify
    data:
      message: "{{ trigger.to_state.name }}: a window is still open."
```

`better_thermostat.airing_finished` fires once per airing. A restart or a reload with the window open starts a new airing, and so does a window contact that drops out for longer than the close delay; the trigger can then fire a second time. A thermostat without a window sensor never fires it and does not count for `behavior: all`. This automation names the rooms on the upper floor whose window can be closed:

```yaml
triggers:
  - trigger: better_thermostat.airing_finished
    target:
      floor_id: upstairs
actions:
  - action: notify.notify
    data:
      message: "{{ trigger.to_state.name }}: you can close the window."
```

The *Airing finished message* [blueprint](/setup/automation-blueprints/#10--airing-finished-message) does the same for phones you pick from a list. No trigger tells you to open a window: Better Thermostat gives no advice on when to air a room.

A thermostat that comes back from `unavailable`, for example after a restart of Home Assistant, does not fire a trigger for a state that is already there. Use the matching condition to test for it.

The exception is `better_thermostat.device_error_detected`. The list of TRVs in error is empty after a restart or a reload, and an unavailable TRV gets a few minutes to come back before it is listed. A TRV that turns out to be still in error fires the trigger again.

A room in which every TRV is unavailable is unavailable itself. It then reports no device error, so watch the thermostat for `unavailable` as well if a room with a single TRV matters to you.

## Conditions

These conditions take the same targets as the triggers. You find them under **Add condition → Better Thermostat**.

| Condition | True while |
| --- | --- |
| `better_thermostat.is_target_temperature_reached` | The room is at or above its target temperature. With a cooler, the lower end of the target range counts as the target. |
| `better_thermostat.has_device_error` | At least one TRV of the thermostat is in error. |
| `better_thermostat.is_degraded` | The thermostat runs without one of its sensors. |
| `better_thermostat.is_heating_blocked` | Something keeps the room from being heated. Takes `reason` like the trigger. |
| `better_thermostat.is_airing_finished` | A window is still open although the airing is finished. A thermostat without a window sensor is left out. |

Every condition takes `behavior` (`any`, the default, or `all` thermostats of the target) and `for` (how long the state must have lasted). Thermostats that are unavailable are left out. If none is left, a condition with `any` fails and one with `all` passes, as with every condition of this kind in Home Assistant.

This condition passes once every room on the ground floor is warm:

```yaml
conditions:
  - condition: better_thermostat.is_target_temperature_reached
    target:
      floor_id: ground_floor
    options:
      behavior: all
```

The temperatures count whether or not the thermostat is on: one that is off still has a target.

## Device conditions

In the automation editor, **Add condition → Device**, a Better Thermostat device offers two conditions.

| Condition type | True while | Values |
| --- | --- | --- |
| `is_hvac_mode` | The thermostat is in the chosen HVAC mode. | `off`, `heat`, `heat_cool` |
| `is_hvac_action` | The thermostat's current action is the chosen one. | `off`, `heating`, `cooling`, `idle` |

The mode is what the thermostat is set to; the action is what it is doing right now. A thermostat set to `heat` reports `idle` while the room is warm enough. A thermostat reports `cooling` only when a cooler is configured.

```yaml
condition: device
device_id: 0123456789abcdef0123456789abcdef
domain: better_thermostat
entity_id: climate.living_room
type: is_hvac_action
hvac_action: heating
```

## Triggers

In the automation editor, **Add trigger → Better Thermostat** (or when choosing a Better Thermostat device, an area or a floor as the trigger target), Better Thermostat offers purpose-specific triggers. Each trigger matches only Better Thermostat entities and works with `entity_id`, `device_id`, `area_id`, `floor_id` and `label_id` targets.

| Trigger | Fires when | Offered on a device |
| --- | --- | --- |
| `better_thermostat.heat_loss_detected` | The **Insulation** sensor enters `additional_loss`. | When at least one TRV uses **MPC v2** |
| `better_thermostat.suspected_open_window_detected` | `unexpected_rapid_loss` enters the thermostat's `anomalies` attribute. | Always |
| `better_thermostat.window_opened` | The **Window/door** binary sensor confirms opening (`on`). | When a window or door sensor is configured |
| `better_thermostat.window_closed` | The **Window/door** binary sensor confirms closing (`off`). | When a window or door sensor is configured |
| `better_thermostat.additional_heat_source_detected` | The **Additional heat source** sensor enters the configured strength. | When at least one TRV uses **MPC v2** |
| `better_thermostat.no_heat_delivery_detected` | `no_heat_delivery` enters the thermostat's `anomalies` attribute. | Always |
| `better_thermostat.sustained_heat_loss_detected` | The **Sustained heat loss** sensor enters `detected`. | When at least one TRV uses **MPC v2** |

All seven triggers accept two options under `options`:

- `behavior` (`each`, `first` or `all`, default `each`): how multiple targeted Better Thermostat devices or rooms combine. For `better_thermostat.suspected_open_window_detected` and `better_thermostat.no_heat_delivery_detected`, rooms with **Anomaly Detection** turned off are skipped when counting `first` and `all`.
- `for`: how long the state must hold before firing (default `00:00:00`).

`better_thermostat.additional_heat_source_detected` takes one more option:

- `strength` (`any`, `weak` or `strong`, default `any`): `any` fires when the sensor enters `weak` or `strong` from `none`; `weak` fires only when it enters `weak`; `strong` fires when it enters `strong` (also from `weak`).

```yaml
alias: Notify on sustained heat loss upstairs
triggers:
  - trigger: better_thermostat.sustained_heat_loss_detected
    target:
      area_id: upstairs
    options:
      behavior: each
      for:
        minutes: 5
actions:
  - action: notify.notify
    data:
      message: "Sustained heat loss detected on {{ trigger.entity_id }}."
```

The legacy `device` triggers used by the bundled blueprints are described in [How device triggers work](/setup/automation-blueprints/#how-device-triggers-work).
