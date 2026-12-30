---
title: Setup dialog walkthrough
sidebar:
  order: 3
description: Friendly tour through Screen 1 and Screen 2 of Better Thermostat's Home Assistant configuration dialog.
---

When you add Better Thermostat in Home Assistant (**Settings → Devices & Services → Add Integration → Better Thermostat**) or click **Configure** on an existing room, Home Assistant shows a **two-screen dialog**.

A new room starts with a choice between **`Easy (recommended)`** and **`Advanced`**. **`Advanced`** shows the two screens below. **`Easy`** asks one form and chooses the other settings for you: see [Easy setup](#easy-setup).

:::tip[Looking for the full reference of every edge case?]
This page walks you through setting up a room quickly. For detailed rules on every single field, see **[All settings reference](/configuration/)**, or generate a room-specific recommendation in the **[Interactive Configurator](/setup/configurator/)**.
:::

---

## Easy setup

Choose **`Easy (recommended)`** on the first dialog to skip Screen 1 and Screen 2. **`Advanced`** runs the two screens below unchanged.

### What Easy asks

1. **`Name`**, **`The real thermostat`** and **`Room temperature sensor`**. The room temperature sensor is required, as in **`Advanced`**.
2. **`The cooling device (optional)`**.
3. **`Optional sensors`** (collapsed section): humidity, window, door, outdoor temperature, weather entity, persons and presence sensors. Every field can stay empty.
4. **`Room type`**: `Living room or office`, `Bedroom or nursery`, `Bathroom`, `Kitchen` or `Hallway or other`.
5. **`Room size`**: `Small (under 12 m²)`, `Medium (12–25 m²)`, `Large (over 25 m²)` or `Not sure`. The preselected value is `Not sure`.

Then a confirm step lists, per thermostat, the calibration type, the calibration mode and the `MPC v2 room size`. It also lists the tolerance, the window and door delays and the summer cutoff. When Easy selects MPC v2 for at least one thermostat in the room, the confirm step also offers **`Learn room behavior`** (off by default), which sets *Predictive disturbance learning* so Better Thermostat learns recurring heat gains such as sunlight, cooking, or occupancy and reduces heating ahead of time.

### What Easy chooses per thermostat

Better Thermostat reads what each thermostat can do. Each thermostat in the room gets its own row of this table.

| Case | `Calibration mode` | `Calibration type` | `MPC v2 room size` | `Overheating protection?` |
|---|---|---|---|---|
| Thermostat regulates on a bound sensor, or a Z-Wave Spirit whose offset selects the external sensor | `No Calibration` | `Target Temperature Based` for a bound sensor, else as detected | `Auto (medium room model, adapts to disturbances)` | On |
| `Bathroom`, thermostat detected as `Offset Based` (offset writable) or `Target Temperature Based` (neither offset nor valve writable) | `Aggressive` | As detected | `Auto (medium room model, adapts to disturbances)` | On |
| `Bathroom`, thermostat detected as `Direct Valve Based` (valve writable, offset not) | `(AI) MPC v2 (QP + Kalman, experimental)` | `Direct Valve Based` | `Small room (~10 m², fast response)` | On |
| Every other room | `(AI) MPC v2 (QP + Kalman, experimental)` | As detected | From `Room size` | On |

- **As detected** means `Offset Based` when Better Thermostat can write the offset. Otherwise it means `Direct Valve Based` when Better Thermostat can write the valve. Otherwise it means `Target Temperature Based`.
- `Room size` sets `MPC v2 room size`: `Small (under 12 m²)` gives `Small room (~10 m², fast response)`, `Medium (12–25 m²)` gives `Medium room (~20 m², standard)`, `Large (over 25 m²)` gives `Large room (~40 m², slow envelope)` and `Not sure` gives `Auto (medium room model, adapts to disturbances)`.
- If Better Thermostat cannot identify a thermostat, setup still completes with `Target Temperature Based`. The calibration mode is `(AI) MPC v2 (QP + Kalman, experimental)`, except in a `Bathroom`, where it is `Aggressive`.

These flags apply to every thermostat:

| Flag | Easy value |
|---|---|
| `If your thermostat has no own maintenance mode, you can use this one` | On |
| `If you use HomematicIP, you should enable this to slow down the requests to prevent the duty cycle` | On for a HomematicIP thermostat, else Off |
| `Use the minimum temperature instead of 'off'` | On when the thermostat has no off mode, else Off. The confirm step names such a thermostat as information. |
| `If 'auto' means 'heat' for your TRV and you want to swap it` | On when `auto` is the thermostat's only heating mode: it offers `auto`, but neither `heat` nor `heat_cool`. Else Off. A thermostat that has no state during setup is judged by the modes Home Assistant last saw for it. |
| `Ignore all inputs on the TRV like a child lock`, `Keep the TRV's sensor selection` | Off |

### What Easy chooses for the room

| Setting | `Bathroom` | Every other room |
|---|---|---|
| `Tolerance` | `0.1 °C` | `0.3 °C` |
| Window delays (off / on) | `60` s / `60` s | `120` s / `180` s |
| Door delays (off / on) | `150` s / `90` s | `150` s / `90` s |
| Outdoor temperature when the thermostat turns off (only with an outdoor sensor or weather entity) | `17 °C` | `16 °C` |

- Without an outdoor sensor and without a weather entity, the outdoor cutoff keeps its default.
- If Home Assistant uses Fahrenheit, Better Thermostat converts the values. `0.1 °C` becomes `0.18 °F`, `0.3 °C` becomes `0.54 °F`, `17 °C` becomes `63 °F` and `16 °C` becomes `61 °F`.
- `Enabled Presets` starts with `Eco`. Target range, target step and the other room settings keep the defaults of the **`Advanced`** form.

### Change a value later

Easy stores a normal entry. Nothing marks it as an Easy entry. Click **Configure** on the room to see every setting of the **`Advanced`** dialog, prefilled with the values Easy chose. Changing a value does not re-run the Easy rules.

### Outdoor sensor and weather entity prefill

In both modes, a new room starts with the outdoor sensor and the weather entity that your existing Better Thermostat rooms use most. If two values tie, the value of the newest room wins. An entity that no longer exists is left out.

If you have no room yet and Home Assistant has exactly one `weather.*` entity, the form suggests that entity. A suggested value is not stored until you submit: clear the field to keep it empty. **Configure** never replaces the value you stored.

---

## Screen 1: Your room, sensors, and comfort limits

### Required fields (only three!)

1. **`Name`** — The room name (for example `Living Room`). Home Assistant creates `climate.living_room` and attaches all helper switches, sliders, and diagnostic sensors to this device.
2. **`The real thermostat`** — Select **all** radiator valves (TRVs) in this room. Better Thermostat synchronizes multiple TRVs in the same room automatically—never create two separate Better Thermostat entries for one open room.
3. **`Room temperature sensor`** — Your external thermometer placed in the room (`1.2–1.5 m` high, away from radiators, direct sun, and drafts).

### Optional sensors & comfort settings

- **`The cooling device (optional)`** — Add an air conditioner (`climate.*`) if the room has both radiators and cooling. Better Thermostat switches your presets to separate heating (`Min`) and cooling (`Max`) sliders and prevents heating and cooling from fighting each other.
- **`Humidity sensor`** — Displays live room humidity on the thermostat entity and powers the `humidity_high` device trigger and High Humidity Alert [blueprint](/setup/automation-blueprints/).
- **`Window sensor`** & **`Door sensor`** *(plus their open/close delays)* — Pause heating while airing out the room.
  - **Recommended delays:** Set **Window** open/close delays to **`120`–`180` seconds** (2–3 min) and **Door** open delay to **`240`–`300` seconds** (4–5 min) so walking through a door does not cycle your valve motors.
  - In Better Thermostat 2.0, an offline (`unavailable`) window or door sensor counts as **closed** so a dead coin-cell battery never leaves your room freezing.
- **`Outdoor temperature sensor`** *or* **`Weather entity to get the outdoor temperature`** *(plus **`The outdoor temperature when the thermostat should turn off`**)* — Automatic **Summer Mode**.
  - If both are filled in, the **Outdoor temperature sensor** takes priority.
  - **Recommended threshold:** Set **`15`–`17` °C** instead of the `20 °C` starting value, because Better Thermostat smooths outdoor readings over **24 hours including cool nights** ([Summer mode explained](/deep-explanations/summer-mode/)).
- **`Tolerance, to prevent the thermostat from turning on and off too often`** — **Change this from `0.0` to `0.3` °C** (`0.5 °C` for underfloor heating). At `21.0 °C` target with `0.3 °C` tolerance, Better Thermostat heats to `21.0 °C` and rests quietly until the room cools to `20.7 °C`. *(You can also adjust `Tolerance` and `Outdoor Temperature Threshold` live later via `number` entities on the device page without reloading!)*
- **`Availability guard`** *(and grace period)* — Leave empty for standard battery TRVs. Only needed if your thermostats lose electrical power whenever your central boiler or heat pump turns off ([Missing entity & availability guard](/faq/missing-entity/)).
- **`Persons`** and **`Presence sensors`** *(and their delays)* — Lower the room to the `Away` preset while nobody is there, and bring your setting back on the return. Selecting one enables the `Away` preset ([Presence](/setup/presence/)).
- **`Target minimum temperature`**, **`Target maximum temperature`**, **`Target temperature step`** — Leave min/max on `Auto` unless you want to restrict how low or high family members/voice assistants can set the dial.
- **`Enabled Presets`** — Pick which preset buttons appear on your thermostat card (`Eco` is enabled by default; enable `Comfort`, `Sleep`, and `Away` if you plan to use the [Weekly Heating Schedule blueprint](/setup/automation-blueprints/)).
- **`Split the valve opening by each TRV's own temperature`** — Leave **Off** (default) unless your room has two or more TRVs running `MPC Predictive` or `(AI) MPC v2` with a noticeably colder radiator corner; when enabled, colder TRVs receive `+8 %` extra valve opening per `°C` below the warmest TRV ([All settings reference](/configuration/#first-step)).

### Combining multiple window or door sensors in one room

If a room has two or three windows, combine them into one `binary_sensor` before opening Better Thermostat's setup:

**Recommended (No YAML, no restart):**
1. Go to **Settings → Devices & Services → Helpers** (top tab).
2. Click **+ Create Helper → Group → Binary sensor group**.
3. Name it (e.g. `Living Room Windows`), leave **All entities** turned **Off** *(so any single open window reports the group as open)*, add your window contacts, and click **Submit**. *(Note: Because Better Thermostat monitors the group entity's state, an individual contact that turns `unavailable` while the others are closed still leaves the group state as closed even though Home Assistant reports that contact's unavailability separately—monitor each contact entity's availability individually if you want offline-sensor alerts.)*

*(YAML alternative in `configuration.yaml` if you prefer text files:)*
```yaml
binary_sensor:
  - platform: group
    name: "Living Room Windows"
    device_class: window
    all: false
    entities:
      - binary_sensor.livingroom_window_left
      - binary_sensor.livingroom_window_right
```

---

## Screen 2: Per-thermostat hardware & algorithm options

If you selected multiple TRVs on Screen 1, Screen 2 repeats once **for each TRV**, because you can mix different TRV brands in the same room!

<div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 2rem; align-items: start;">

<div>

![Configuration step 2](../assets/setup_3.png)

</div>

<div>

### 1. `Calibration type` *(how Better Thermostat commands this TRV)*

- **Direct Valve Based**: Sets the valve opening directly. Only offered when Better Thermostat can write your device's valve, through a writable valve position entity or a valve control built in for that model, and only AI Time Based, MPC Predictive, MPC v2, TPI Controller and PID Controller use it; the other modes fall back to a target temperature.
- **Offset Based**: Uses your device's built-in calibration feature, if it has one. Preselected when your device supports it.
  *(Supports both `number` and `select` offset entities; switch to `Target Temperature Based` if your radiator sits behind curtains/furniture or hits a narrow `±2.5–5 °C` firmware offset limit.)*
- **Target Temperature Based**: The safest choice. It tricks your radiator into heating more or less by changing its target temperature. Works with almost all devices.

### 2. `Calibration mode` *(the control algorithm)*

- **(AI) Time Based (Default)**: **Recommended for most users.** A smart algorithm that learns and adjusts to keep the temperature stable.
- **TPI Controller**: Turns the temperature error into a duty cycle and holds the valve open by that share.
- **(AI) MPC v2 (QP + Kalman, experimental)**: An experimental predictive controller. It sets the valve directly with Direct Valve Based and otherwise steers through the target temperature or the offset.
  *(Leave **`MPC v2 room size`** on `Auto`, the `Medium` room model, unless the room is small, large or heated from the floor.)*
- **PID Controller**: A mathematical approach that constantly adjusts the valve. Best for advanced users.
- **Aggressive**: Heats up faster by pushing the radiator harder while heating, but might overshoot your target temperature.
- **External Sensor Offset Only**: Basic mode. It just syncs the temperature from your room sensor to the radiator.
- **MPC Predictive (Beta)**: Predicts how your room heats up and sets its correction ahead of time. Still in testing.
- **No Calibration**: Passes your target temperature to the radiator unchanged.

Read **[Calibration types & algorithms](/calibration_algorithms/)** for side-by-side numerical examples of all 8 modes, or use **[Quick algorithm selector](/optimal-settings/algorithm-selection/)** for decision help.

### 3. Hardware checkboxes *(leave at defaults unless your TRV needs them)*

- **`Overheating protection?`** — Keep **On** (default). Helps close leaky valves in `(AI) Time Based` and `Aggressive` modes if residual radiator heat carries the room past `target + tolerance`.
- **`Use the minimum temperature instead of 'off'`** — Sends the TRV its lowest supported target temperature instead of switching it off, and treats a TRV turned to that temperature as off (the room switches off once every TRV in it is off; turning a knob while a window or door is open is kept as the new room target and applied once all windows and doors close).
- **`If 'auto' means 'heat' for your TRV and you want to swap it`** — Enable only for TRVs where Home Assistant's `heat` mode triggers an unwanted full-open boost while `auto` is normal regulation.
- **`If your thermostat has no own maintenance mode, you can use this one`** — Periodically exercises the valve pin so lime scale doesn't seize it over the summer.
- **`Ignore all inputs on the TRV like a child lock`** — Reverts manual knob turns on the radiator (can also be toggled anytime via the `Child Lock` switch entity on the device).
- **`If you use HomematicIP, you should enable this to slow down the requests to prevent the duty cycle`** — Automatically pre-checked for Homematic integrations; spaces background radio writes to 10 minutes so your 868 MHz CCU/Access Point never hits its 1 % airtime limit.
- **`Keep the TRV's sensor selection`** — Leave **Off** (default). On TRVs that accept a written external room temperature (Sonoff `TRVZB`, `TRV-ZBT`, and Aqara `SRTS-A01`), turning this **On** prevents Better Thermostat from switching the TRV's internal/external sensor selector ([All settings reference](/configuration/#second-step)).

</div>

</div>
