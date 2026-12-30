---
title: All settings reference
description: Complete field-by-field reference for Screen 1 and Screen 2 of Better Thermostat, with concrete examples of what every setting does and causes.
slug: configuration
---

To add a new room, go to **Settings → Devices & Services → Integrations → + Add Integration → Better Thermostat**, or click:

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=better_thermostat)

To change settings on an existing room later, go to **Settings → Devices & Services → Better Thermostat** and click the gear icon (**Configure**) next to that room.

:::tip[Just setting up your first room?]
Start with the quick **[Setup dialog walkthrough](/setup/configuration-walkthrough/)** or **[Recommended settings](/optimal-settings/recommended-settings/)**, and come back to this page whenever you want the exact rules for a specific option.
:::

---

## First step

Screen 1 configures the room, its sensors, its comfort deadband (`Tolerance`), and its presets.

### Core room & climate entities

#### `Name` *(Required)*
- **What it does:** Sets the display name and initial entity ID of your virtual thermostat (e.g. `Living Room` → `climate.living_room`).

#### `The real thermostat` *(Required)*
- **What it does:** One or more physical radiator thermostats (`climate.*`) in this room.
- **Multi-TRV rooms:** Select all TRVs of the room together here so Better Thermostat coordinates them as one group. Another Better Thermostat entity cannot be selected here, and `climate` entities without a writable target temperature are rejected.

#### `Room temperature sensor` *(Required)*
- **What it does:** The standalone thermometer (`sensor.*`) placed in the living area of the room (`1.2–1.5 m` high, away from radiators, sun, and drafts).
- **If it goes offline or reports invalid values:** After 2 minutes without a valid reading between `-50 °C` and `60 °C` (up to 3 minutes when nothing else triggers an update, since the check runs once a minute), Better Thermostat steps down gracefully to the average of your TRVs' built-in thermometers (`sensor_fallback`), as long as at least one TRV reports a usable temperature; if none does when the delay expires, control steps down to `hold` instead. A self-clearing [Degraded mode](/faq/degraded-mode/) repair notice is raised only when the room sensor state is `unavailable` or `unknown` (out-of-range numeric readings trigger `sensor_fallback` without creating that repair notice).

#### `The cooling device (optional)`
- **What it does:** Adds an air conditioner or cooling `climate` entity alongside your radiators.
- **What changes when enabled:**
  - Better Thermostat coordinates heating and cooling from one card so the radiator and AC never run against each other.
  - Enabled presets switch from a single temperature slider to a **`Min` (heating)** and **`Max` (cooling)** pair ([Presets](/setup/presets/)).
  - Includes a built-in **4-minute (240 s) compressor anti-short-cycling guard** between cooling runs.
- **A reversible AC as heater and cooler:** Select the same `climate` entity here and under the TRVs. Better Thermostat switches it to `cool` when the room is too warm, to `heat` when it is too cold, and `off` while the room sits between the heating and the cooling target.
  - Heating starts once the room falls below the heating target by more than the `Tolerance`. The AC then stays in `heat` until the room is back at the heating target, and with a tolerance under `0.2 °C` until the room is `0.2 °C` minus the tolerance above it: with a `16 °C` heating target and no tolerance, the AC still heats at `16.1 °C` and switches off at `16.2 °C`.
  - An AC that offers no `off` mode, or one with `Use the minimum temperature instead of 'off'` enabled, cannot be switched off between the targets. It stays in `heat` there.

#### `Control thermostat (optional)`
- **What it does:** Mirrors the room's heating target on a `climate` entity that heats nothing itself, typically a wall thermostat, in both directions.
- **Turning it** sets the room's target like a change on the Better Thermostat card: it leaves a preset it does not match, and **Last target change** names `control_thermostat` as the cause. Any other change of the target (card, preset, schedule, automation, a turn at a TRV) is written to the control thermostat.
- **What it does not do:** The control thermostat is never calibrated and its mode is never changed. While it is off, its setpoint is neither read nor written. The target is written on its own step and inside its own range, for example in steps of `0.5 °C`.
- **Set it up:** Switch the control thermostat to manual mode, because Better Thermostat takes a setpoint from its own schedule for a turn. Remove direct links between it and the TRVs, such as a heating group on a Homematic IP hub: linked devices would copy the calibrated TRV setpoint back to it. Do not select it under the TRVs as well. A thermostat that another Better Thermostat controls is refused, and so is a `climate` entity that takes a temperature range only. Its temperature entity can still be the room temperature sensor.
- **While nobody is there:** The control thermostat shows the lowered target. A turn at it applies like one at a TRV. A value an automation sets on it is kept for the return, and the device shows the lowered target again.
- **Where to find it:** The full setup and the options offer the field; the quick setup does not.
- **Not a boiler thermostat:** A central wall thermostat that fires the boiler stays outside every room, see [Central heating & boiler control](/deep-explanations/central-heating-thermostat/).
- **Details:** [Changes made on the control thermostat](/deep-explanations/data-updates/#changes-made-on-the-control-thermostat).

#### `Humidity sensor` *(Optional)*
- **What it does:** Shows current ambient humidity on the Better Thermostat entity and powers the `humidity_high` and `current_humidity_changed` device triggers (used by the [High Humidity Alert blueprint](/setup/automation-blueprints/)). It does not alter target temperatures.

---

### Window & door pause settings

#### `Window sensor` *(Optional)*
- **What it does:** A `binary_sensor` (or Binary Sensor Group Helper combining all windows in the room) that turns every TRV in the room off while airing, without altering your saved HVAC mode or target temperature.
- **Delays:** The form shows the two delays of the window sensor once a window sensor is selected, and those of the door sensor once a door sensor is. Delays you saved earlier are kept while no sensor is selected.
- **Offline safety:** If a contact sensor battery dies (`unavailable` or `unknown`), Better Thermostat 2.0 treats it as **closed** so the room never freezes ([Window sensor](/faq/window-sensor/)).

#### `Delay before the thermostat should turn off when the window is opened` *(Default: `0 s` — Recommended: `120–180 s`)*
- **What happens when you change it:** At `0 s`, opening a patio window for 10 seconds immediately drives your valve motors closed. Setting `120 s` ignores brief openings and saves TRV battery life.

#### `Delay before the thermostat should turn on when the window is closed` *(Default: `0 s` — Recommended: `120–300 s`)*
- **What happens when you change it:** Right after closing a winter window, a pocket of cold air lingers around your room sensor. Waiting 2–5 minutes lets room air mix back toward its true temperature so Better Thermostat doesn't blast an unnecessary overshoot spike.

#### `Door sensor` *(Optional)*
- **What it does:** Works just like `Window sensor`, with its own independent timers so interior hallway doors can tolerate normal foot traffic while still pausing heating if a door is propped open ([Door sensor](/faq/door-sensor/)). Heating resumes once **every** configured window *and* door reports closed.

#### `Delay before the thermostat should turn off when the door is opened` *(Default: `0 s` — Recommended: `240–300 s`)*
#### `Delay before the thermostat should turn on when the door is closed` *(Default: `0 s` — Recommended: `30–60 s`)*
- **Tip:** Toggling the device's **`Window Detection`** switch Off temporarily bypasses **both** window and door sensors together ([Entities & attributes](/setup/entities/)).

---

### Heating system

#### `Flow temperature sensor` *(Optional)*
- **What it does:** Gives the `MPC v2` calibration mode the temperature of the water flowing to the radiators. The other modes do not use it.
- **When it helps:** Your flow temperature changes: a weather-compensated boiler or heat pump, district heating, a night setback at the boiler. With a constant flow temperature it changes nothing.
- **Which sensor to pick:** The supply temperature of the boiler, heat pump or district heating unit, or a probe on the supply pipe. All rooms on one heating circuit use the same sensor. Without one, a template sensor that calculates your heating curve from the outdoor temperature works too.
- **What to expect:** Better Thermostat compares each reading with a running average that reacts over about three days. The first days after setup, or after selecting another sensor, are therefore the learning phase. If the sensor drops out for more than an hour, `MPC v2` runs as it does without one. Details: [How MPC v2 uses the flow temperature](/calibration_algorithms/#how-mpc-v2-uses-the-flow-temperature).

---

### Summer Mode (automatic outdoor shutdown)

For the full explanation of 24-hour exponential smoothing and hysteresis, read **[Summer mode explained](/deep-explanations/summer-mode/)**.

#### `Outdoor temperature sensor` *(Optional)*
- **What it does:** Feeds local outdoor temperature into Summer Mode (and into `TPI` / `MPC` heat-loss compensation).
- **Important:** Better Thermostat smooths outdoor readings over a **24-hour time constant** (seeded from up to 3 days of Home Assistant Recorder history) so brief afternoon sunshine on a sensor wall doesn't prematurely kill heating. Mount the sensor in permanent north-side shade.

#### `Weather entity to get the outdoor temperature` *(Optional)*
- **What it does:** Alternative outdoor source if you don't own a physical outdoor sensor (must provide a forecast). If **both** an outdoor sensor and a weather entity are configured, the **`Outdoor temperature sensor` automatically takes priority**.
- **Fallback for learning and calibration:** heating-power learning and the `TPI` / `MPC` outdoor terms read the weather entity's current temperature whenever the outdoor sensor is missing or reports no number (`unavailable`, `unknown`). The sensor takes over again as soon as it reports a value.
- **How it decides:** Heating stays allowed while *either* the weather entity's 24h-damped current temperature *or* its ~2-day forecast mean (averaging daily highs and lows) stays below your threshold.

#### `The outdoor temperature when the thermostat should turn off` *(Default: `20 °C` — Recommended: `15–17 °C`)*
- **What happens when you change it:**
  - Because readings are smoothed across **full 24-hour day-and-night cycles**, a warm `24 °C` spring afternoon followed by an `8 °C` night averages **`16 °C`**. Leaving this at `20 °C` keeps radiators active well into late spring; **`15–16 °C`** (well-insulated homes) or **`17–18 °C`** (older buildings) matches real heating-season cutoffs.
  - **Built-in `1.0 °C` (`1.8 °F`) hysteresis:** Once Summer Mode turns heating off at e.g. `16.0 °C` (`heating_blocked_by: no_call_for_heat`), heating stays off until the 24h-smoothed outdoor temperature drops below **`15.0 °C`**, preventing oscillation.
  - You can also adjust this threshold live without reloading via `number.<room>_outdoor_temperature_threshold`.

---

### Comfort band (`Tolerance`), presets & limits

#### `Tolerance, to prevent the thermostat from turning on and off too often` *(Default: `0.0 °C` — Recommended: `0.3 °C` for radiators, `0.5 °C` for underfloor)*
- **What happens when you change it:**
  - **Heating example (`20.0 °C` target, `0.3 °C` tolerance):** Better Thermostat heats up to `20.0 °C`, switches to `idle`, and lets the room rest quietly until it cools to **`19.7 °C`** before starting the next heating phase. Leaving it at **`0.0 °C`** causes frequent valve movement on every `0.11 °C` dip.
  - **Cooling example (`24.0 °C` cooling target, `0.3 °C` tolerance):** Better Thermostat waits until the room warms to **`24.3 °C`** before starting the AC, then cools back down to `24.0 °C` (the cooling band is always at least `0.2 °C` wide to protect AC compressors).
  - *(Note: `External Sensor Offset Only` mode ignores the tolerance band and passes continuous sensor offset updates directly to the TRV.)*
  - Live-adjustable anytime via `number.<room>_tolerance`.

#### `Enabled Presets` *(Default: `Eco`)*
- **What it does:** Chooses which preset modes (`Eco`, `Away`, `Boost`, `Comfort`, `Home`, `Sleep`, `Activity`) appear on this thermostat. Every enabled preset creates its own configurable temperature slider (`number.<room>_<preset>`) under the device's **Configuration** section ([Presets](/setup/presets/)).

#### `Target minimum temperature`, `Target maximum temperature` & `Target temperature step`
- **What they do:** Bound the range and `+`/`−` step size users and voice assistants can set on Better Thermostat. `Target temperature step` offers **`Auto`**, **`Auto (legacy)`** (which may be the default on new forms), **`0.1 °C`**, **`0.2 °C`**, **`0.25 °C`**, **`0.5 °C`**, and **`1.0 °C`** (labeled `1 °C` in the dropdown). Leave min, max, and step on **`Auto`** to inherit the limits and grid your physical TRVs support.

#### `Availability guard` & `Grace period after the availability guard turns on` *(Default grace: `10 min`)*
- **What they do:** The guard is an optional `binary_sensor`, `switch`, or `input_boolean` that is `on` when your thermostats have mains power and `off` when powered down (for example, wired floor/wall thermostats powered directly by a heat pump or boiler circuit). While the guard is `off`—and for `10 minutes` after power returns—offline TRVs suppress log warnings and [Missing entity](/faq/missing-entity/) repair alerts while booting up. The form shows the grace period once a guard is selected.

#### `Persons` & `Delay before the room counts as away once everybody has left` *(Default delay: `10 min`)*
- **What they do:** `person`, `device_tracker` or `input_boolean` entities. When all of them have been gone for the delay, the thermostat holds the `Away` preset until somebody is back, and then returns to the setting it had. An `input_boolean` serves as a guest switch ([Presence](/setup/presence/)).
- **What saving one changes:** The `Away` preset is enabled, and the device gets the sensors **Presence** and **Expected return** and the switch **Learn return times**. The form shows the delay once a person is selected.

#### `Presence sensors` & `Delay before an empty room counts as away` *(Default delay: `30 min`)*
- **What they do:** Motion or presence sensors (`binary_sensor`) of this room. When they have detected nobody for the delay, the thermostat holds the `Away` preset, also while somebody is at home. A detection ends it at once.
- **Together with `Persons`:** A person who comes home warms the room for at least this delay, and a guest in the room keeps it warm while all persons are gone.

#### `Split the valve opening by each TRV's own temperature` *(Default: `Off`)*
- **What it does:** Only applies in rooms with **two or more TRVs** running **`MPC Predictive`** or **`(AI) MPC v2`**. Both modes run one room-wide controller on your room temperature sensor and, by default, send the same computed valve opening to every TRV in the room (each capped by its own **`Valve Max Opening`**). With this option turned on, any participating TRV whose own radiator thermometer reads colder than the warmest TRV in the room receives an extra **`+8 %` per `°C` (`4.4 %` per `°F`)** of valve opening. The warmest TRV receives the room's base opening unchanged, no TRV receives less than the room opening, each TRV's **`Valve Max Opening`** still caps the result afterwards, and a closed (`0 %`) command stays closed for every TRV.
- **When it helps & which TRVs take part:**
  - The option compares what each TRV measures at its radiator, so it helps when those readings differ for a physical reason (such as a second radiator in a cold corner of a large room). Note that a TRV reading warmer because its valve is already open wider, or colder because it sits below a drafty window, shifts the split as well.
  - **Sonoff `TRVZB` / `TRV-ZBT`:** When regulating on the external room temperature that Better Thermostat writes to them, all TRVs report the same room temperature and therefore receive the same base opening. To compare their own radiator readings instead, select the TRV's internal sensor on the device and turn on **`Keep the TRV's sensor selection`** in the second step.
  - **`Offset Based` TRVs:** Take no part in the split and receive the room's base opening, because the calibration offset written by Better Thermostat shifts their reported temperature reading along with the valve command.
  - **Unavailable or [released](/setup/releasing-devices/) TRVs:** Take no part either.
  - *(In Better Thermostat's valve split sweep on simulated two-zone rooms, the split cost comfort where the two sides of the room differed by less than about 0.6 °C and helped from about 1 °C; use this option specifically for multi-radiator rooms with a distinct warm and cold side.)*

---

## Second step

Screen 2 configures how Better Thermostat drives **each individual physical TRV** in the room.

#### `Calibration type` *(Required)*
- **`Direct Valve Based`:** Writes `0–100 %` directly to the valve motor (offered when your TRV exposes a writable valve opening or built-in model control, e.g. Sonoff `TRVZB`, Shelly BLU TRV, Eurotronic Spirit). The valve opening comes from the calibration mode (`(AI) Time Based`, `MPC Predictive`, `MPC v2`, `TPI Controller`, and `PID Controller` compute one and close the valve to `0 %` while the TRV is off; the other modes fall back to sending a target temperature on standard TRVs).
- **`Offset Based`:** Adjusts the TRV's local temperature calibration entity (`number.*` or `select.*`, such as HomematicIP steps). Keeps the TRV's physical screen showing your true room target, but can hit firmware limits (`±2.5–5 °C`) behind curtains or covers.
- **`Target Temperature Based`:** Shifts the setpoint sent to the TRV. Works universally on every Home Assistant `climate` TRV that exposes a target temperature or range, and never hits narrow offset caps.

#### `Calibration mode` *(Required)*
Chooses one of the **8 control algorithms**—see **[Calibration types & algorithms](/calibration_algorithms/)** for detailed numerical examples:
- **`(AI) Time Based (Default)`** — Self-learning room heating-speed controller (recommended default).
- **`TPI Controller`** — Zero-learning proportional controller; very gentle on batteries, minimal overshoot, great for bedrooms & multi-TRV rooms.
- **`(AI) MPC v2 (QP + Kalman, experimental)`** — Predictive physics controller; writes the valve directly with `Direct Valve Based`, and otherwise steers through the target temperature or the offset depending on `Calibration type`.
- **`PID Controller`** — Responsive P+I+D loop with fixed, adjustable gains; great for sunny rooms/kitchens with `Direct Valve Based` and `0.1 °C` room sensors.
- **`Aggressive`** — Adds an immediate `+2.5 °C` boost while heating for cold/drafty rooms (non-direct-valve).
- **`External Sensor Offset Only`** — Pure 1:1 sensor correction with no tolerance band or extra controller math.
- **`MPC Predictive (Beta)`** — Earlier 30-min predictive beta (higher valve wear; prefer `TPI` or `MPC v2`).
- **`No Calibration`** — Sends target temperatures unchanged and calibrates no offset (an offset entity whose id contains `calibration` is still set to 0 at startup) while keeping window pause, Summer Mode, presets, and grouping.

#### `MPC v2 room size` *(Default: `Auto`)*
- **What it does:** Shown and used only when `Calibration mode` is `(AI) MPC v2 (QP + Kalman, experimental)`. A room size you saved earlier is kept while the thermostat runs another mode. `Small`, `Medium`, and `Large` use a fixed room model with approximate **3-hour**, **8-hour**, and **12-hour** room time constants (`tau_room_min = 180`, `480`, and `720` minutes), respectively. `Auto` runs the `Medium` model. None of them learns the room model from the room's data; the disturbance estimate and the controller's error integral adapt under each. See [Calibration algorithms](/calibration_algorithms/) for details.

#### `Overheating protection?` *(Default: `On`)*
- **What happens when enabled:** Only active in **`(AI) Time Based (Default)`** (non-direct-valve) and **`Aggressive`** modes. If residual radiator heat pushes the room above `target + tolerance` while Better Thermostat is already `idle`, it multiplies the excess temperature by **`8×`** in the closing direction to help leaky or sluggish TRV pins close. *(TPI, PID, and MPC handle overshoot natively and ignore this checkbox.)*

#### `Use the minimum temperature instead of 'off'` *(Default: `Off`)*
- **What happens when enabled:**
  1. Whenever Better Thermostat wants to turn this TRV off (HVAC mode `off`, open window/door, or Summer Mode), it sends the TRV's own reported `min_temp` instead of `hvac_mode: off`—essential for TRVs whose firmware ignores or misbehaves on `off`. *(TRVs that don't advertise an `off` mode in Home Assistant already receive `min_temp` automatically, but only count a manual turn to `min_temp` as turning Better Thermostat off when this option is enabled.)*
  2. Turning the physical radiator knob all the way down to `min_temp` by hand tells Better Thermostat you turned the radiator off (once every TRV in the room is turned to `min_temp`, Better Thermostat switches to `off`; turning a knob back up switches Better Thermostat back to `heat`—unless Child Lock is active). Turning the knob while a window or door is open is also recorded as the room's new setting: Better Thermostat returns the TRV to its minimum while the contact stays open and heats to the new target once every window and door is closed.

#### `If 'auto' means 'heat' for your TRV and you want to swap it` *(Default: `Off`)*
- **What it does:** Some TRV integrations map `heat` to an uncontrolled full-open "boost" mode while `auto` represents normal temperature control. Enable this checkbox to swap the two so Better Thermostat sends `auto` during normal heating.

#### `If your thermostat has no own maintenance mode, you can use this one` *(Default: `Off`)*
- **What it does:** Periodically exercises the valve pin fully open and closed so mineral scale does not jam the pin during long summer shutdowns. A run that falls due while the Sleep preset [keeps the valve still](/setup/presets/#sleep-keeps-the-valve-still) waits until Sleep is over, for a day at most. The next scheduled run appears on the `climate` entity's `next_valve_maintenance` attribute, and you can also trigger a run manually via `better_thermostat.run_valve_maintenance`. A TRV on `Direct Valve Based` whose calibration mode computes no valve opening (`Aggressive`, `External Sensor Offset Only`, `No Calibration`) is exercised through its setpoint, as on `Target Temperature Based`, since nothing would open its valve again after the run.

#### `Ignore all inputs on the TRV like a child lock` *(Default: `Off`)*
- **What it does:** Reverts any manual knob turns (or direct HA service calls) made on the physical TRV so only changes on the Better Thermostat entity take effect. Also exposed live as a per-TRV **`Child Lock`** switch entity (which toggles the TRV's native hardware child-lock entity too when available!).

#### `If you use HomematicIP, you should enable this to slow down the requests to prevent the duty cycle` *(Auto-enabled for Homematic)*
- **What happens when enabled:** Spaces routine background writes to this TRV to **at most once every 10 minutes** (instead of the standard **30 seconds**) so your HomematicIP Access Point / OpenCCU never hits its strict 868 MHz 1 % radio airtime limit. Your first manual target change on Better Thermostat still goes out immediately at the normal 30-second pace, and critical safety/off commands are never dropped.

#### `Keep the TRV's sensor selection` *(Default: `Off`)*
- **What it does:** Applies to TRVs that can regulate either on their own built-in sensor or on a room temperature written to them by Better Thermostat (**Sonoff `TRVZB` & `TRV-ZBT`** and **Aqara `SRTS-A01`**):
  - **When `Off` (default):** Better Thermostat writes the room temperature to the TRV and automatically switches the TRV's sensor selection to `external` (and switches it back after a reset, re-pairing, or sensor fallback so the TRV keeps regulating on your room sensor).
  - **When `On`:** Better Thermostat never changes the TRV's sensor selection—whichever sensor mode you chose on the device stays untouched. The room temperature is still written in the background so switching the TRV to external mode later starts from a current reading (except when the configured room sensor belongs to the TRV itself, in which case its reading is not written back).
- **When to turn it on & what to keep in mind:**
  - Turn it **On** (and set the TRV to its internal sensor) when you want **`Split the valve opening by each TRV's own temperature`** on Screen 1 to compare individual radiator temperatures on Sonoff `TRVZB` / `TRV-ZBT` valves.
  - A **Sonoff `TRVZB`** reverts to its internal sensor if it receives no external temperature for ~2 hours or after a reset/re-pairing; with this option on, Better Thermostat will not switch it back to external.
  - An **Aqara `SRTS-A01`** left on its external input keeps regulating on the last written temperature if the room sensor stops reporting; with this option off, Better Thermostat automatically switches it to its internal sensor during `sensor_fallback` / `hold`, whereas with this option on it leaves the selector untouched.

#### `Predictive disturbance learning` *(Default: `Off`)*
- **What it does:** Offered for every TRV, whatever its make, but only acts while its `Calibration mode` is `(AI) MPC v2 (QP + Kalman, experimental)`; the other modes ignore it. MPC v2 otherwise plans with the current disturbance estimate only. With this option on, Better Thermostat learns recurring heat gains (occupancy, cooking, the sun) in half-hour buckets and gives the plan the expected gain over its horizon, up to the next two hours, so it can hold the valve back before a known gain arrives.
- **Rooms with several TRVs:** The TRVs share one room controller, which reads this setting from the TRV whose entity ID sorts first alphabetically (e.g. `climate.living_room_a` before `climate.living_room_b`). Turn it on for that TRV; the setting on the other TRVs of the room has no effect.
- **What to keep in mind:** It needs the weather entity's hourly forecast for the solar part and a few days of clean MPC v2 cycles before it helps. Leave it off until your room shows a recurring daily gain. The *MPC v2 Predicted Disturbance* sensor shows what the profile expects for the current step.

---

## HomematicIP / OpenCCU: Enabling `Offset Based` calibration

On **Homematic(IP) Local for OpenCCU**, Better Thermostat supports dropdown `select.*_temperature_offset` entities (`1.5K`, `2.0K`, etc.) automatically—but OpenCCU hides the `TEMPERATURE_OFFSET` parameter by default! To unlock `Offset Based` calibration:

1. Open **Settings → Devices & Services → Homematic(IP) Local** and click **Configure**.
2. Open **Advanced settings → UN-IGNORE parameters**.
3. Enable the `TEMPERATURE_OFFSET` master parameter for your radiator model, for example:
   - `TEMPERATURE_OFFSET:MASTER@HmIP-eTRV` *(Homematic IP)*
   - `TEMPERATURE_OFFSET:MASTER@HM-CC-RT-DN` or `TEMPERATURE_OFFSET:MASTER@HM-CC-RT-DN-BoM` *(Homematic Classic)*
4. Reload the Homematic integration so `select.<room>_temperature_offset` appears in Home Assistant, then open Better Thermostat's configuration to select **`Offset Based`**.

---

## Renaming entities safely

If you rename any entity ID that Better Thermostat uses in Home Assistant (a TRV, cooler, room sensor, window/door sensor, or outdoor sensor), **Better Thermostat detects the registry rename automatically**, migrates all per-TRV options, helper entities, and learned thermal/PID/MPC data to the new entity ID, and reloads itself cleanly. Removing a TRV from a room purges its learned state so reusing that entity ID later starts fresh.

Renaming one of Better Thermostat's own entities, such as the thermostat itself or one of its sensors, takes effect while the thermostat is running. Heating control continues without a reload.
