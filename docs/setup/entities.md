---
title: Entities
description: Every entity a Better Thermostat device creates, what its value means and when it exists.
---

Each Better Thermostat you set up is one device in Home Assistant. Besides the thermostat itself, the device carries number, switch and sensor entities. Some of them exist for every device; others only exist while a preset is enabled, a cooler is configured or a TRV uses a particular calibration mode. Better Thermostat creates and removes those as you change the settings.

The names below are the ones shown in the frontend. Where a device controls more than one TRV, the entities that belong to one TRV carry that TRV's name in front, for example *Living room left PID Kp (Proportional)*; with a single TRV the name is left out.

## Climate

The thermostat entity carries the name of the device. You set the target temperature, the HVAC mode and the preset on it, and it shows the room temperature from your temperature sensor and, if you configured one, the humidity.

You can change the thermostat's entity ID in the entity settings. Better Thermostat carries on under the new ID with the same targets, preset and learned state, without a reload.

### Which TRVs it controls

The thermostat's `trv_entity_ids` attribute lists the entity ids of its TRVs, so an automation or a template can use them without naming each one. TRVs you have released are listed too: `released_trvs` names the ones released one by one, and `devices_released` is `true` while all devices of the room are released. This template lists the TRVs of the living room whose `hvac_action` is `heating`. A TRV that does not publish `hvac_action` is left out, whether it heats or not:

```jinja
{{ expand(state_attr('climate.living_room', 'trv_entity_ids'))
   | selectattr('attributes.hvac_action', 'defined')
   | selectattr('attributes.hvac_action', 'eq', 'heating')
   | map(attribute='entity_id') | list }}
```

The `trv_entities` attribute lists the entity IDs of the TRVs the thermostat controls. With a single TRV, the device page also shows that TRV's device under *Connected via*. Home Assistant links a device through one other device only, so a device with more than one TRV shows no *Connected via*, and the attribute is the place to see its TRVs. The attribute is not recorded in the history.

### Why the room is not heated

The thermostat's `heating_blocked_by` attribute names what keeps Better Thermostat from heating the room. It comes from the same decision that sets the TRVs, so it changes when the TRVs are told to, and it holds one of these values:

| Value | The room is not heated because |
| --- | --- |
| `devices_released` | The **Release devices** switch is on, or the **Release** switch of every TRV is, and the TRVs are yours. See [Releasing the devices](/setup/releasing-devices/). |
| `startup` | Better Thermostat is starting. The thermostat is unavailable until the startup ends and shows no attributes meanwhile, so the value is listed for completeness. |
| `valve_maintenance` | A valve maintenance run is exercising the valves. |
| `hvac_off` | The thermostat's mode is off. |
| `window` | A window is open and window detection is on. With a window and a door open, the window is named. |
| `door` | A door is open and window detection is on. |
| `no_call_for_heat` | The outdoor temperature or the weather forecast is above the *outdoor temperature when the thermostat should turn off*. See [Summer mode](/deep-explanations/summer-mode/). |

The trigger `better_thermostat.heating_blocked` and the condition `better_thermostat.is_heating_blocked` use these values; see [Triggers](/setup/actions-and-conditions/#triggers).

The attribute is empty (`null`) while Better Thermostat heats the room towards its target. That does not mean a valve is open: once the room is warm enough, the TRVs close on their own. The HVAC action shows whether the room is heating at the moment.

The `active_overrides` attribute lists the switches that are away from their default, whether or not they block the heating at the moment, and a hold on learning that comes and goes on its own. It is an empty list when nothing applies:

| Value | Meaning |
| --- | --- |
| `devices_released` | **Release devices** is on. |
| `trvs_released` | The **Release** switch of at least one TRV is on. The `released_trvs` attribute lists those TRVs. |
| `learning_paused` | **Pause Learning** is on. |
| `learning_held_by_airing` | A window or door is open, or the room still recovers from it. No switch: it ends by itself. See [After airing the room](/setup/pause-learning/#after-airing-the-room). |
| `window_detection_off` | **Window Detection** is off. |

Pause Learning and a window detection that is off never stop the heating, so they show here and not in `heating_blocked_by`. The list lets an automation notice a switch that another automation turned and never turned back. This one sends a notification when any of the switches has been held for twelve hours. It leaves out `learning_held_by_airing`, which is no switch:

```yaml
alias: Living room switch left on
triggers:
  - trigger: template
    value_template: >-
      {{ state_attr('climate.living_room', 'active_overrides') | default([], true)
         | reject('eq', 'learning_held_by_airing') | list | length > 0 }}
    for:
      hours: 12
actions:
  - action: notify.notify
    data:
      message: >-
        The living room thermostat still holds
        {{ state_attr('climate.living_room', 'active_overrides')
           | reject('eq', 'learning_held_by_airing') | join(', ') }}.
```

A template reads the block the same way, for example `{{ state_attr('climate.living_room', 'heating_blocked_by') == 'window' }}` to show a card only while an open window holds the heating off. Automations compare against the values in both tables, so the values stay as they are; a later version may add a value but does not rename one.

### When a boost ends

The thermostat's `boost_ends_at` attribute holds the time at which the running boost ends at the latest, for example `2026-01-10T18:30:00+00:00`. The boost ends earlier when the room reaches the boost temperature first. The attribute is empty (`null`) without a boost and while **Boost duration** is `0`. This template shows the minutes that are left:

```jinja
{% set end = state_attr('climate.living_room', 'boost_ends_at') %}
{{ ((as_datetime(end) - now()).total_seconds() / 60) | round(0) if end else 'no boost' }}
```

The attributes `boost_started_at`, `boost_preset_before` and `boost_was_below_target` hold when the boost started, the preset it returns to, and whether the room has been colder than the boost temperature since then. Better Thermostat reads them back after a restart, so a boost keeps its end.

## Numbers

All numbers are in the *Configuration* section of the device page.

### Preset temperatures

Every preset you enable under **Enabled Presets** gets a number that holds its temperature: **Eco**, **Away**, **Boost**, **Comfort**, **Home**, **Sleep** and **Activity**. A preset that is not enabled has no number, and disabling a preset removes its number. The value is shown in your system's temperature unit. See [Presets](/setup/presets/) for what each preset does.

With a cooler configured, each enabled preset has two numbers instead of one:

| Number | Holds |
| --- | --- |
| Eco Min, Away Min, Boost Min, Comfort Min, Home Min, Sleep Min, Activity Min | The heating target of the preset |
| Eco Max, Away Max, Boost Max, Comfort Max, Home Max, Sleep Max, Activity Max | The cooling target of the preset |

The Min number replaces the plain preset number, so a device with a cooler has *Eco Min* and *Eco Max* but no *Eco*. While a preset is active, a Max value at or below the heating target is raised to one step above it.

### Boost duration

**Boost duration** exists while the Boost preset is enabled. It sets how many minutes a boost lasts before it ends by itself, from 0 to 1440, which is one day. With `0` a boost lasts until you end it. A change takes effect at once, also for a boost that is running, and it needs no restart of the device. A new thermostat starts with 120 minutes; one that existed before this setting was added starts with `0`. See [How long a boost lasts](/setup/presets/#how-long-a-boost-lasts).

To give a single boost a duration of its own, let an automation set this number before it selects Boost:

```yaml
actions:
  - action: number.set_value
    target:
      entity_id: number.bathroom_boost_duration
    data:
      value: 45
  - action: climate.set_preset_mode
    target:
      entity_id: climate.bathroom
    data:
      preset_mode: boost
```

The number keeps the new value for later boosts.

### Sleep valve tolerance

**Sleep valve tolerance** exists while the Sleep preset is enabled. It sets how far the room may drift from its target during Sleep before the valve is set again, in steps of 0.5 °C (0.9 °F) up to 3 °C (5.4 °F). It is a temperature difference in your system's temperature unit and starts at 1 °C. With `0` Sleep controls the valve like any other preset. A change takes effect at once. See [Sleep keeps the valve still](/setup/presets/#sleep-keeps-the-valve-still).

### PID gains

**PID Kp (Proportional)**, **PID Ki (Integral)** and **PID Kd (Derivative)** exist for each TRV that uses the PID Controller calibration mode. They show the gains the controller currently uses and let you set them. A value you set applies to the TRV at every target temperature. Switching the TRV to another calibration mode removes them. See [Tuning](/calibration_algorithms/#tuning).

### Valve Max Opening

**Valve Max Opening** exists for each TRV whose calibration type is *Direct Valve Based*. It caps the valve opening Better Thermostat writes to that TRV, from 0 to 100 %. The default is 100 %.

### Outdoor Temperature Threshold and Tolerance

**Outdoor Temperature Threshold** exists while an outdoor sensor or a weather entity is configured, and **Tolerance** exists for every device. They hold the *outdoor temperature when the thermostat should turn off* and the *tolerance* from the device's settings: the number and the settings show the same value, and a change in either shows in the other and takes effect at once, without restarting the device. Both are in your system's temperature unit; the tolerance is a temperature difference. The threshold is stored in whole degrees, as the settings store it, so a value between two degrees is rounded. The tolerance goes from 0 to 10 °C (18 °F).

Set them from an automation to change several devices at once, for example to follow an `input_number` helper. See [Configuration](/configuration/#first-step) for what the two values do and [Summer mode](/deep-explanations/summer-mode/#changing-the-threshold) for an example.

### Airing Temperature Drop

**Airing Temperature Drop** exists while a window sensor is configured. It holds how far the room may cool while a window is open before the airing counts as finished, from 1 to 10 K in steps of 0.5 K, or the same difference in °F. The default is 4 K. A new value applies at once, also to a window that is open at the moment. It changes nothing about the heating; see [When an airing is finished](/faq/window-sensor/#when-an-airing-is-finished).

## Switches

**Release devices** exists for every device. Turned on, it hands the room's TRVs and cooler to you: Better Thermostat writes nothing to them, takes over nothing they report and learns nothing until it is turned off, which brings them back onto the thermostat's own settings with one control cycle. It keeps its state over a restart. See [Releasing the devices](/setup/releasing-devices/).

**Release** exists for every TRV, as *Living room left Release*. Turned on, it hands that TRV alone to you: Better Thermostat writes nothing to it and takes over nothing it reports, controls the room's other TRVs and its cooler as before, and learns nothing while any TRV is released. Turned off, one control cycle brings the TRV back onto the thermostat's settings. The thermostat lists the released TRVs in its `released_trvs` attribute, and the switch keeps its state over a restart. See [Releasing a single TRV](/setup/releasing-devices/#releasing-a-single-trv).

**Pause Learning** exists for every device. While it is on, Better Thermostat keeps regulating but learns nothing from the room: the heating power, the heat loss and the state of every calibration controller stay as they are. Turn it on from an automation while the room behaves in a way that would teach the controllers something wrong, such as a boiler heating hot water or a lit fireplace. See [Pausing learning](/setup/pause-learning/).

**Child Lock** exists for every TRV. It turns the *Ignore all inputs on the TRV like a child lock* option on and off and, where the TRV has a child lock entity of its own, that one too. While the devices or the TRV are released it cannot be changed. Better Thermostat looks for a switch or lock on the TRV's device named for the child lock first; only when there is none does it use one whose name merely contains "lock". The switch and the startup sync of the option pick the same entity.

**Learn return times** exists for every device with a [presence source](/setup/presence/). It is off by default. Turned on, the thermostat records when absences begin and end, shows the expected return, and warms the room up in time for it; see [Warming up before you are back](/setup/presence/#warming-up-before-you-are-back).

**Window Detection** exists for every device with a window or door sensor. It is on by default, and then an open window or door turns the heating off as described in [Window sensor](/faq/window-sensor/). Turned off, the window and door sensors no longer affect the heating, and a close delay that is still running is dropped, so heating resumes at once. The thermostat shows the setting in its `window_detection` attribute, and the switch keeps its state across restarts. See [Turning window detection off](/faq/window-sensor/#turning-window-detection-off).

## Sensors

The device page lists what a user reads of the room on its **Sensors** card: the anomaly binary sensors, **Sustained heat loss**, **Insulation**, **Additional heat source**, **Heat supply** and **TRV status**. Every other sensor stands on the **Diagnostic** card.

These sensors exist for every device.

| Sensor | Unit | What it shows |
| --- | --- | --- |
| Temperature EMA | system temperature unit | The room temperature after smoothing: an exponential moving average of your temperature sensor with a time constant of five minutes, updated with every accepted reading and once a minute; a new value shows when it moves by at least 0.01 °C. |
| Temperature EMA 1h | system temperature unit | The same room temperature smoothed again with a time constant of one hour. The sensor computes it itself and starts over from the current temperature after a restart. |
| Temperature Slope | K/min | How fast the smoothed room temperature changes, in kelvin per minute. Positive while the room warms up, negative while it cools down. |
| Learned heating rate | K/min | How fast the room warms up while it heats, as learned from past heating cycles. |
| Learned cooling rate | K/min | How fast the room cools down while it does not heat, as learned from past idle periods. |
| Last target change | none | What last moved the thermostat's target temperature. See [Why the target changed](#why-the-target-changed). |
| Last mode change | none | What last switched the thermostat's HVAC mode or preset. See [Why the mode changed](#why-the-mode-changed). |
| TRV status | none | Whether the TRVs take what Better Thermostat writes to them. See [Whether the TRVs follow](#whether-the-trvs-follow). |
| Presence | none | What the thermostat counts the room as: `present`, `away`, or `preheating` while it warms up before a return. Exists for every device with a [presence source](/setup/presence/). |
| Expected return | none | When somebody is expected back from the running absence, `unknown` without an expectation. Exists for every device with a presence source, also while **Learn return times** is off. |
| Heat supply | none | Whether the radiators get heat, miss it in the learned night setback, or miss it outside of one. See [Heat supply](#heat-supply). |

These diagnostic sensors exist for each TRV, as *Living room left Action* and *Living room left Battery*. With a single TRV, the names are *TRV Action* and *TRV Battery*.

| Sensor | Unit | Exists | What it shows |
| --- | --- | --- | --- |
| Action | none | for each TRV | What this TRV reports it is doing right now, such as heating, idle or off, read from its HVAC action or valve position. Unavailable while the TRV itself is unavailable. |
| Battery | % | for each TRV | The battery level Better Thermostat last read from the battery entity on the TRV's device. It is unavailable while Better Thermostat knows no battery entity for the TRV: for a TRV without one, and for about 15 seconds after a startup. It is unknown until the first reading, and for a battery entity that reports no number. |

### Whether the room is still airing

**Airing** exists while a window sensor is configured. It follows the window contact at once, whatever open and close delays you set; only a contact that drops out is [covered by the close delay](/faq/window-sensor/#when-an-airing-is-finished). It shows one of these values:

| Value | Meaning |
| --- | --- |
| `closed` | The window is closed. |
| `airing` | The window is open and airing the room. |
| `finished` | The window is still open, has done its work and only costs heat. The value stays until the window closes. |

Its attributes are empty while they do not apply:

| Attribute | What it holds |
| --- | --- |
| `started_at` | When the window opened. A window that is already open when Better Thermostat starts counts from the start. |
| `finished_at` | When the airing was finished. |
| `reason` | What finished it: `temperature_drop`, `humidity` or `time`. |

[When an airing is finished](/faq/window-sensor/#when-an-airing-is-finished) explains the three reasons. The thermostat publishes the same value in its `airing` attribute and the time the window opened in `airing_started_at`. The `airing` attribute is what the trigger `better_thermostat.airing_finished` and the condition `better_thermostat.is_airing_finished` read; see [Triggers](/setup/actions-and-conditions/#triggers). The sensor covers only the time a window is open. Better Thermostat gives no advice on when to open one.

### Why the target changed

**Last target change** shows what last moved the heating or the cooling target, and who stood behind it. It changes only when a target moves, and it keeps its value across a restart. Its state is one of these values:

| Value | The target moved because |
| --- | --- |
| `set_temperature` | Someone set the thermostat's target, from a dashboard, an automation, a script or another integration. |
| `set_hvac_mode` | Someone switched the thermostat's mode. This value shows up on **Last mode change**. |
| `preset` | A preset was selected or left. |
| `absence` | Nobody is there, and the room went to Away. See [Presence](/setup/presence/). |
| `return` | Somebody came back, and the setting from before with them. |
| `preheating` | Somebody is expected back, and the room warms up. |
| `boost_ended` | A boost ended by itself, and the preset or target from before it came back. |
| `preset_temperature` | The number of the active preset was changed. |
| `trv` | A TRV reported a new setpoint and the room took it over. That is a turn at the TRV, the TRV's own schedule, or a call made on the TRV entity rather than on the thermostat. |
| `cooler` | The cooler reported a new setpoint and the room took it over. |
| `control_thermostat` | The [control thermostat](/configuration/#control-thermostat-optional) reported a new setpoint and the room took it over. That is a turn at it, its own schedule, or a call made on its entity. |
| `range` | A TRV reported a narrower range and the target had to move into it. |
| `other` | Better Thermostat moved the target on a path that names no other cause. |

The attribute `actor` says who stood behind the cause:

| Value | Who |
| --- | --- |
| `user` | A user, from the frontend or with an access token. `user_id` names the user. |
| `automation` | An automation, a script or anything else Home Assistant traces back to another event. |
| `service` | A call that names neither a user nor an automation, typically another integration. |
| `device` | The TRV, cooler or control thermostat on its own: a turn at the device, its own schedule, or its integration. |
| `better_thermostat` | Better Thermostat itself. |

A TRV that reports a setpoint a few seconds after an automation or a user set it on the TRV entity carries that call along, so `trv` together with `automation` points at an automation that targets the TRV instead of the thermostat. The attributes `heat_target_before` and `heat_target_after`, and `cool_target_before` and `cool_target_after` with a cooler, hold both targets around the change, in your system's temperature unit, which `temperature_unit` names. `source_entity_id` names the device whose report caused the change and `changed_at` says when it happened. `context_id` is the Home Assistant context of the call or report, which the logbook and the automation traces show as well. It is empty when no call or report stands behind the change. It is also empty when a TRV reports a turn within a few seconds of a write from Better Thermostat: Home Assistant stamps that report with the context of the write, which says nothing about who turned the TRV, so the logbook cannot trace such a change by its context. The [diagnostics download](https://www.home-assistant.io/docs/configuration/troubleshooting/#download-diagnostics) lists up to 20 changes since Home Assistant started or the entry was reloaded, oldest first, so a report about a target that moved by itself can carry them.

Each change also appears in the logbook, for example *Living room changed the target temperature: 20 °C → 18.5 °C (Thermostat valve, Device)*, and Better Thermostat fires the event `better_thermostat_target_changed`. Its data holds `entity_id`, the thermostat, and `cause`, the state above, followed by the attributes of the sensor, `temperature_unit` among them. The event carries the context of the call or report that caused the change, so the logbook names the user or the automation behind it. This automation sends a notification whenever a TRV moves the living room's target on its own:

```yaml
alias: Living room target moved at the TRV
triggers:
  - trigger: event
    event_type: better_thermostat_target_changed
    event_data:
      entity_id: climate.living_room
      cause: trv
      actor: device
actions:
  - action: notify.notify
    data:
      message: >-
        {{ trigger.event.data.source_entity_id }} moved the living room's target
        from {{ trigger.event.data.heat_target_before }}
        to {{ trigger.event.data.heat_target_after }}.
```

The states, the `actor` values and the event's name and data are a contract like the ones above: a later version may add a value but does not rename one.

### Why the mode changed

**Last mode change** does for the HVAC mode and the preset what **Last target change** does for the target. Its state is one of the causes in the table above: `set_hvac_mode` for a mode someone set, `set_temperature` for a target set together with a mode or one that left the preset, `preset` for a preset someone selected, `boost_ended` for a boost that ended by itself, `trv` for a TRV switched at the device, a TRV without an off mode turned to its minimum, or a turn at a TRV that left the preset, and `cooler` for a press on the cooler that left the preset. The attribute `actor` names who stood behind it, with the same values as above. The attributes `hvac_mode_before` and `hvac_mode_after`, and `preset_before` and `preset_after`, hold the mode and the preset around the change. The mode is the one the thermostat shows, so a room with a cooler names `heat_cool`. `source_entity_id`, `changed_at`, `user_id` and `context_id` mean the same as on **Last target change**.

Each change appears in the logbook, for example *Living room switched the mode: Heat → Off (Thermostat valve, Device)*, and Better Thermostat fires the event `better_thermostat_mode_changed`. Its data holds `entity_id`, `cause` and the attributes of the sensor. The diagnostics download lists up to 20 mode changes since the start as well. An open window does not appear here: it holds the heating off without switching the mode, and `heating_blocked_by` names it.

### Whether the TRVs follow

**TRV status** shows whether the TRVs take what Better Thermostat writes to them. Its state is the most severe state among the TRVs, in the order of this table, and its `trvs` attribute holds the state of each TRV:

| Value | The TRV |
| --- | --- |
| `offline` | is reported unavailable or unknown by Home Assistant. |
| `write_failing` | raises an error on every write attempt. `failing_writes` names what fails, out of `temperature`, `hvac_mode`, `offset`, `valve adapter` and `valve override`, and `failing_since` when the attempts ran out. |
| `setpoint_not_applied` | keeps a setpoint other than the one Better Thermostat writes, write after write. A repair issue says the same. |
| `valve_refused` | refused the last valve position. `refused_valve_writes` counts the refusals in a row. |
| `offset_at_limit` | has its calibration offset at the limit of its range, so the calibration cannot go further. |
| `initializing` | joined after the startup and is being set up. |
| `released` | is released to you with its **Release** switch or with **Release devices**, and Better Thermostat writes nothing to it. |
| `ok` | is controlled and takes what it is sent. |

The sensor updates at the end of every control cycle. Its values are a contract like the others on this page.

This automation sends a notification once a TRV in the living room has been offline or failing to take writes for 30 minutes, and names each TRV with its state:

```yaml
alias: Living room TRV does not follow
triggers:
  - trigger: state
    entity_id: sensor.living_room_trv_status
    to:
      - offline
      - write_failing
      - setpoint_not_applied
    for:
      minutes: 30
actions:
  - action: notify.notify
    data:
      message: >-
        Living room: {% for trv, entry in
        state_attr('sensor.living_room_trv_status', 'trvs').items()
        if entry.status != 'ok' %}{{ trv }} is {{ entry.status }}{{ ', ' if not loop.last else '' }}{% endfor %}.
```

A TRV that is only `released`, `initializing`, `valve_refused` or `offset_at_limit` does not trigger it, because those states rank below the three in the list. The 30 minutes count for the room's state, not for each TRV: a switch from one listed state to another starts them again, and when one TRV recovers while another fails, the room stays in the state and the message can name a TRV that has failed only for a minute. The message names every TRV that is not `ok` when it is sent. Like every state trigger with `for`, it forgets a running wait when you reload or edit the automation, so a room that is already failing then is not reported until its state changes again.

The thermostat's `errors` attribute lists the TRVs that are `offline` or `setpoint_not_applied`, and the `device_error` device trigger fires on it. The sensor adds the reason for the others. It shows every TRV that is unreachable and not released as `offline`, also where `errors` stays empty on purpose: during the grace period after a restart, and while an [availability guard](/faq/missing-entity/) says the heating is switched off. The diagnostics download carries the sensor's state as well.

### Heat supply

**Heat supply** says whether the radiators of the room get heat. It stands on the **Sensors** card and exists for every device. It is unavailable while the **Anomaly Detection** switch is off. An automation can act on its state.

| State | What it means |
| --- | --- |
| Normal | The **No heat delivery** sensor is off for the whole room. |
| Night setback | The whole room gets no heat, between 60 minutes before the learned night setback and 60 minutes after its end, and the stretch without heat began in that span. Better Thermostat reports no heating supply failure for it. |
| Failure | The whole room gets no heat outside these hours, the stretch without heat began more than 60 minutes before the night setback, or no night setback is learned. Better Thermostat raises the repair issue **Heating supply failure**. |

Better Thermostat learns a night setback when the whole room gets no heat in the same hours on two nights in a row: the two stretches must start 12 to 36 hours apart and share at least 30 minutes of the day. The night setback runs from the earlier start to the later end of the two stretches, and is at most 12 hours long. A later night in the same hours confirms it and can widen it. Seven days without such a night forget it. A learned night setback survives a restart of Home Assistant.

The sensor shows the learned night setback in two attributes. `setback_start` and `setback_end` hold its start and end as local `HH:MM`. A night setback whose end comes before its start crosses midnight. Without a learned night setback the sensor carries neither attribute.

Turning the **Anomaly Detection** switch off forgets the night setback. After the switch is turned on again, Better Thermostat learns it again over two days.

### Sustained heat loss

**Sustained heat loss** shows the finding of the sustained heat loss detector and, while it reports nothing, why. A detector that reports nothing can mean three things, and this sensor tells them apart. It stands on the **Sensors** card. It exists only while at least one TRV of the device uses the MPC v2 calibration mode, and it is unavailable while the **Anomaly Detection** switch is off. An automation can act on the state `detected`.

| State | What it means |
| --- | --- |
| Monitoring | The detector reads the room and sees no loss. |
| Paused | The detector does not read the room. A window or door is open, or was within the last 15 minutes; an open window was suspected within the last 15 minutes; Better Thermostat is starting; the devices are released; a sensor the thermostat needs is unavailable; the MPC v2 observer has no fresh reading; the room has not been read for a full hour, as in the first hour after a start or after a window closed; the observer and the room read a loss while the valve is open and neither a TRV nor the room shows that heat arrives; or the No heat delivery detector suspects a missing heat supply in a room that does not show that it gets heat, has found one, or waits for its recovery. A pause for missing heat lasts until the valve shuts, heat has arrived for 10 minutes or the room has warmed by about 0.3 K. |
| Loss seen, room above target | The observer reads a loss, and the room is more than 0.1 K above its target. Such a room is not short of heat, so the loss is not counted: it is the room cooling toward its target, or a wall taking up heat. A loss that is still there once the room is back at its target is checked then. A door that is opened during a setback is therefore found only after the room has cooled to its new target. |
| Loss seen, room warmed up recently | The observer reads a loss, and the room stands more than 0.3 K above its average of the last six hours. After a warm-up the walls take up heat for hours, and the observer, which models room air and radiator only, reads that as a loss. The loss is not counted until the room has been held long enough for its average to catch up. A room that warms back after an open window counts as warmed up too. |
| Checking | A loss is suspected. It is reported once it has lasted 10 minutes. |
| Detected | The room loses more heat than usual over a longer time, as through an open door to a colder room. The observer reads heat leaving the room, below what the room usually reads at the valve opening. In addition, either the room cooled over the last hour faster than expected, or the heating makes up for the loss: the valve is open, the heating reference is learned, the room stands no higher than its target, and it did not fall by more than one 0.1 K sensor step or falls clearly slower than it does by itself. The state holds while the reading and one of the two agree, and for 90 minutes after they stopped agreeing. The thermostat lists `sustained_parasitic_loss` in its `anomalies` attribute. |

The attribute `heating_reference` says whether the detector judges a loss the heating makes up for yet:

| Value | What it means |
| --- | --- |
| `learning` | Better Thermostat has not yet watched the room heat for 6 hours. While a room heats, the observer reads the error of its radiator model, and Better Thermostat learns how far that reading falls per valve opening. Until then, the detector finds only a loss that makes the room cool faster than expected. |
| `learned` | The detector compares the observer's reading with what the room usually reads at the valve opening. It also finds a loss in a room the heating holds at its target, such as an open door that the radiators make up for. The learned value then follows the room slowly, and only while the sensor reads Monitoring and heat arrives, so a door is found before it is learned as usual. |

The learned value survives a restart. [When Sustained heat loss starts, holds and pauses](/faq/anomaly-detection/#when-sustained-heat-loss-starts-holds-and-pauses) gives the thresholds.

### Insulation

**Insulation** says how well the room holds its heat. It stands on the **Sensors** card. It exists only while at least one TRV of the device uses the MPC v2 calibration mode, and it is unavailable while the MPC v2 observer has no fresh reading.

| State | What it means |
| --- | --- |
| Additional loss | The room loses more heat than it usually does: an open window, a draught, an open door to a colder room. This state stands in front of the grade for as long as the loss lasts. |
| Not learned | The room has taught no time constant yet. A new room stays here until its first idle cooling period with a known outdoor temperature has ended. A room without an **Outdoor temperature sensor** and without a **Weather entity** stays here. |
| Poor | The room time constant is below 8 hours. The room follows the outdoor temperature quickly. |
| Average | The room time constant is between 8 and 16 hours. |
| Good | The room time constant is 16 hours or more. The room holds its heat for a long time. |

The room time constant is the time the room takes to follow the outdoor temperature, so it holds the walls' heat capacity as well as the insulation: a light room and a heavy room with the same insulation get different grades. The measured rooms the limits come from range from about 4 to 22 hours. The sensor takes the time constant from the idle cooling of the room. Every room learns it from its idle cooling periods: the difference between room and outdoor temperature, divided by the rate the room fell at. Dividing by the difference takes the weather out of the cooling rate, so a cold week does not lower the grade. A period counts only when the outdoor temperature is known and the room stood at least 5 K above it. The value is rough: a radiator that is still warm and walls that give heat back both slow the fall and raise the grade.

The sensor shows the time constant behind its grade in two attributes. `time_constant_minutes` holds the time constant in whole minutes. `time_constant_source` names its source, `cooling` for the idle cooling. A room that has learned no time constant carries neither attribute.

### Additional heat source

**Additional heat source** says whether something other than the radiator heats the room, and how strongly. The MPC v2 observer measures the heat gain against the room's own baseline, and the room has to confirm it: over the last 60 to 90 minutes the room must have warmed. A room that keeps cooling has no additional heat source, whatever the observer reads. The sensor cannot tell where the heat comes from: the sun through a window, a stove, a second heater, cooking and an open door to a warmer room all read the same. It stands on the **Sensors** card. It exists only while at least one TRV of the device uses the MPC v2 calibration mode, and it is unavailable while the observer has no fresh reading.

| State | What it means |
| --- | --- |
| None | The room gains no more heat than it usually does, or its temperature does not confirm the gain. |
| Weak | The room gains at least 0.3 K per hour more than usual, as from the sun through a window, and its temperature rises by at least 0.1 K per hour and moves at least 0.33 K per hour above its passive rate. |
| Strong | The room gains at least 0.9 K per hour more than usual, as from a stove or a second heater, and its temperature rises as fast as it would otherwise fall, and moves at least 0.8 K per hour above its passive rate. |

A heat source that has been there for days is part of the baseline and no longer counts. One that appears now is reported until the baseline has caught up with it. The same holds for the additional loss of the **Insulation** sensor.

### Reading the room at rest

**Additional heat source** and the state **Additional loss** of **Insulation** read the room only while the radiator is at rest. The radiator is at rest when the valve opening that Better Thermostat commands for the room has stayed at 0 % for 90 minutes. A radiator keeps heating the room for a while after its valve closed, and a heating cycle moves the room more than a sun-lit window does. While the valve is open, and for 90 minutes after it closed, both sensors keep their last reading.

At rest, both sensors read the gain or loss smoothed over about one hour. A room sensor that reports in steps of 0.1 K therefore does not switch a sensor at each step. A loss shows after it has lasted for about an hour, and it ends about an hour after its cause ended. A heat source shows the sooner the stronger it is: a room that warms by 2 K in an hour is found within half an hour in the benchmark room, a weak source there within 100 minutes. The heat source ends once the room falls again, in the benchmark room at most 90 minutes after its cause ended.

**Additional heat source** also needs to know how the room cooled at rest, over at least one hour. That is unknown in the first hour at rest, in the first hour after a start, while a window or a door is open, and in the hour after it closed. The heat the radiator still gives off after its valve closed is therefore not taken for a source: the sensor follows the room again 150 minutes after the valve closed. Until then the sensor keeps its last reading and starts no source. **Additional loss** does not need it. A room whose valve opening is not known is never at rest, and its sensors keep the reading they have.

Both sensors carry the attribute `reading`:

| Value | What it means |
| --- | --- |
| `live` | The radiator is at rest, and for **Additional heat source** it is known how the room cooled at rest. The sensor follows the room. |
| `held` | The valve is open, or it closed less than 90 minutes ago, or for **Additional heat source** it is not known how the room cooled at rest. The sensor shows its last `live` reading. |

## Binary sensors

### Window/door

**Window/door** exists only for a device with a window or a door sensor. It stands on the **Sensors** card and shows *Open* while Better Thermostat counts a window or a door of the room as open, and *Closed* otherwise. The state follows the contact sensors after the delays you configured, so it changes when the thermostat reacts and not at the moment the contact opens. It holds also while the **Window Detection** switch is off: the thermostat then keeps heating, but the sensor still shows the open window.

### Valve at rest

**Valve at rest** exists while the Sleep preset is enabled. It is a diagnostic sensor and shows *On* while Better Thermostat leaves the valve where it is during Sleep, and *Off* otherwise: outside Sleep, while a window is open or the heating is off, while the room sensor has failed, and while **Sleep valve tolerance** is `0`. A room whose TRVs all run on *No Calibration* never shows *On*. Its attribute `set_at` holds the time at which a valve last got a new command, so a new time during the night means a correction. See [Sleep keeps the valve still](/setup/presets/#sleep-keeps-the-valve-still).

### Anomalies

These sensors show what [anomaly detection](/faq/anomaly-detection/) found, one sensor for each anomaly; the sustained heat loss is the [Sustained heat loss](#sustained-heat-loss) sensor. They stand on the **Sensors** card. A sensor is on while the thermostat lists its anomaly in the `anomalies` attribute. While the **Anomaly Detection** switch is off nothing watches the room and the sensors are unavailable: off would read as a room without a problem.

| Sensor | On while | Attributes |
| --- | --- | --- |
| Suspected open window | The room loses heat far faster than it does on its own, and no window or door sensor explains it. | `phase`, `since` |
| No heat delivery | Heating is asked for and does not arrive: the whole room stays cold, or one radiator does while another warms up. It is on also inside a learned night setback; [Heat supply](#heat-supply) tells the two apart. | `trvs`, `since` |
| Valve stuck open | A radiator keeps heating the room although its valve is shut. | `trvs`, `since` |

`since` is the moment the anomaly was first reported, and empty while the sensor is off. It does not survive a restart of Home Assistant: the detectors start over then, and a problem that is still there is found again.

`phase` is the state of the detector: `clear`, `suspect` while a finding is being checked, `active`, `recovering` once the signs of it are gone, and `expired`. An expired anomaly stays listed and no longer holds learning or pauses heating.

`trvs` lists the TRVs the anomaly was found on. For **No heat delivery** an empty list means the whole room: look at the heat source, not at a single radiator.

## Algorithm sensors

These sensors show the internal values of a calibration algorithm. They exist only while at least one TRV of the device uses that algorithm, and switching the last TRV away from it removes them. There is one set per device; with several TRVs on the same algorithm, the sensor shows the value of the first TRV that reports one. While a window or door is open, the thermostat is off or Better Thermostat itself is unavailable, they are unavailable.

On new installations these sensors start disabled. Enable the ones you want to watch on the device page: open the sensor and turn on **Enabled** in its settings. Installations that had them before keep them enabled, and a sensor you enabled stays enabled when you switch the calibration mode away and back again.

### MPC Predictive

| Sensor | Unit | What it shows |
| --- | --- | --- |
| Virtual Temperature | system temperature unit | The room temperature the MPC model predicts, corrected by each new sensor reading. The controller plans from this value instead of the raw sensor. |
| MPC Gain | K/min | How fast the model expects the room to warm up with the valve fully open. |
| MPC Loss | K/min | How fast the model expects the room to cool down with the valve closed. |
| MPC Insulation (Ka) | 1/min | The heat loss per kelvin of difference between room and outside. A lower value means a better insulated room. It needs an outdoor temperature sensor or a weather entity. |

### MPC v2

| Sensor | Unit | What it shows |
| --- | --- | --- |
| MPC v2 Virtual Temperature | system temperature unit | The room temperature the MPC v2 observer estimates from the sensor readings and its room model. |
| MPC v2 Coupling | none | How strongly the radiator heats the room, relative to how strongly the room loses heat to the outside. The room model starts at 1. |
| MPC v2 Disturbance | K/min | Heat the room model does not explain, such as sun, people or cooking. Positive values mean extra heat, negative values extra loss. |
| MPC v2 Predicted Disturbance | K/min | The gain the learned disturbance profile expects for the current step, including the solar part from the weather forecast. Empty while *Predictive disturbance learning* is off. |
| MPC v2 Sleep Correction | K/min | What past nights taught about the valve opening for Sleep. A negative value means the nights ended too cold, so the valve opens further; a positive one that they ended too warm. `0` means nothing learned yet. It belongs to the current Sleep temperature and also shows during the day. Empty without the Sleep preset and before the first night. See [Sleep keeps the valve still](/setup/presets/#sleep-keeps-the-valve-still). |
| MPC v2 Room Time Constant | min | How slowly the room follows a change in heating. A larger room, or one that holds its heat better, has a longer time constant. The *MPC v2 room size* option sets it, `Auto` to the `Medium` value; it stays fixed. |

### PID Controller

| Sensor | Unit | What it shows |
| --- | --- | --- |
| PID Output | % | The sum of the three PID terms. Better Thermostat limits it to the range from 0 % to the TRV's Valve Max Opening before it becomes the valve opening, so the sensor can show values outside that range. |
| PID Error | K | The target temperature minus the room temperature. Positive while the room is too cold. |
| PID I-Term | % | The integral term's share of the PID Output. It builds up while the room stays below the target and shrinks while it stays above. It holds its value while learning is paused, and while the output is at its limit and the error would push it further. In steady state it carries the opening the room needs to hold its target. |
| PID D-Term | % | The derivative term's share of the PID Output. Negative while the room warms up, positive while it cools down. |

The proportional term has no sensor of its own: it is Kp times the PID Error.

The gains in use are shown by the PID gain numbers above, which also set them.
