---
title: Calibration types & algorithms
description: Understand the difference between Calibration type (how Better Thermostat talks to your TRV) and Calibration mode (the 8 control algorithms), with concrete numerical examples.
slug: calibration_algorithms
---

When configuring a radiator valve in Better Thermostat (Screen 2), you make **two separate choices** whose names sound similar:

The **Target Offset** number shifts the heating target used internally without
changing the displayed target or stored presets. For example, a target of
19 °C with an offset of +0.5 °C regulates toward 19.5 °C. The setting restores
after a restart and accepts differences from -10 to +10 °C (or -18 to +18 °F).
The effective target remains subject to each device's supported range. In a
room with cooling, the effective target stops one step below the cooling target,
which the offset never changes. The `target_offset` and `regulation_target_temp`
attributes publish the offset and the effective target in °C.

1. **`Calibration mode` (The Control Brain):** *How much heat does the room need right now?* (8 algorithms to choose from)
2. **`Calibration type` (The Hardware Channel):** *How should Better Thermostat transmit that heat demand to your specific TRV?* (3 hardware methods)

```mermaid
flowchart LR
    S["Room: 19.0 °C | Target: 21.0 °C"] --> M["1. Calibration mode (Brain): Calculates heat / valve %"]
    M --> T["2. Calibration type (Channel): Commands your TRV"]
    T --> V1["Direct Valve Based: Sets valve motor to e.g. 65 %"]
    T --> V2["Offset Based: Shifts TRV offset to e.g. -4.0 °C"]
    T --> V3["Target Temperature Based: Raises TRV setpoint to e.g. 25.0 °C"]
```

---

## Part 1: `Calibration type` — How Better Thermostat talks to your TRV

Better Thermostat always offers **`Target Temperature Based`**, and automatically adds **`Direct Valve Based`** and **`Offset Based`** whenever your TRV hardware and integration expose those writable channels.

To see what each option actually sends over the radio, imagine this everyday snapshot:

- **Your desired target:** `21.0 °C`
- **External room sensor (on the table):** `19.0 °C` *(the room is `2.0 °C` too cold)*
- **TRV's internal sensor (next to the hot pipe):** `23.0 °C` *(reads `4.0 °C` too warm, so the TRV would close its valve on its own!)*

### 1. `Direct Valve Based` *(Highest precision — use when offered)*

- **What it sends:** Bypasses the TRV's internal thermostat loop and sets the valve motor position directly between **`0 %` and `100 %`** (capped by your TRV's `Valve Max Opening` slider), for example **`65 %`**.
- **What it brings:**
  The algorithm sets the valve opening itself rather than asking the TRV's own logic for it, so the response arrives without a detour and the room's reaction is a cleaner signal to learn from. Valve position is not heat output (flow temperature and the valve's own authority still sit in between), but it is the most direct handle Better Thermostat can get on the device. Every mode runs without it.
- **Compatible algorithms:** Works with the **5 valve-computing modes**: `(AI) Time Based (Default)`, `TPI Controller`, `(AI) MPC v2 (QP + Kalman, experimental)`, `PID Controller`, and `MPC Predictive (Beta)`.
  - If you pair `Direct Valve Based` with `Aggressive`, `External Sensor Offset Only`, or `No Calibration`, standard TRVs automatically fall back to setpoint control (`Target Temperature Based`). On valve-only TRVs like the **Shelly BLU TRV**, setup rejects incompatible modes—and if a stored configuration carries one, Better Thermostat returns a **`0 %` valve command** (raising a Home Assistant Repair warning and blocking heating, including `Boost`) until you select a compatible controller.
- **Boost preset**: While Boost is heating, Better Thermostat opens the valve to the TRV's *Valve Max Opening* under every calibration mode, with one exception: a valve-only TRV (such as the Shelly BLU TRV) whose stored configuration carries an incompatible calibration mode stays blocked and receives a `0 %` valve command during Boost as well. When the TRV is switched off during Boost (Better Thermostat off, a window open, no heat called for), it closes the valve to 0 %, as it does under the modes that write the valve.
- **Target temperature sent with the valve command:** A TRV such as the Sonoff TRVZB keeps its own thermostat running next to the valve command, so under `TPI Controller`, `PID Controller`, `MPC Predictive (Beta)` and `(AI) MPC v2 (QP + Kalman, experimental)` Better Thermostat also sends it a target temperature that keeps that thermostat from working against the valve. The TRV display shows this value, not your room target. None of the targets below applies while the TRV is switched off (Better Thermostat off, a window or door open with window detection on, no call for heat). A TRV that regulates on a bound sensor is sent your room target instead of the valve-closed and valve-open targets.
  - **Valve closed (`0 %`):** the target goes below the TRV's own reading, by one setpoint step while the room sits on its target and further the more the room overshoots it, down to the TRV's minimum. The result is then rounded to the TRV's setpoint step, downwards while Better Thermostat is idle or cooling: a reading of `21.1 °C` with a step of `0.5 °C` gives `20.5 °C` with the room on its target. With a target of `19.0 °C`, a room at `21.1 °C`, the TRV reading `21.0 °C`, a TRV minimum of `4.0 °C` and a step of `0.5 °C`, the TRV is sent `9.5 °C`. The same applies while a cooler is running.
  - **Valve open:** the target is your room target or `1.0 °C` above the TRV's own reading (one setpoint step above it on a TRV with a larger step), whichever is higher, rounded up to the TRV's setpoint step and capped at the TRV's maximum, so the TRV does not close the valve Better Thermostat just opened. With a target of `19.0 °C`, the TRV reading `21.1 °C` and a step of `0.5 °C`, the TRV is sent `22.5 °C`.
  - **If Better Thermostat stops:** the TRV keeps the last target it was sent. If that is the valve-closed target, the TRV heats only once its own reading falls below it, or when Better Thermostat runs again or you set the TRV yourself. If the TRV had stopped reporting its own temperature, so that the valve-closed and valve-open targets were held back, it keeps the target from before that, which can be a high one.
  - **Under `(AI) Time Based (Default)`:** the TRV is sent your room target.
  - **While Boost is heating:** the TRV is sent its maximum temperature instead of the targets above.
- **Missing TRV temperature reading:** The valve opening is sized from your room sensor, not from the TRV's own temperature. A TRV that stops reporting its own temperature still has its valve opened and closed; only the target temperature that accompanies the valve command is held back until the TRV reports a temperature again.

#### Direct valve control

#### Devices that support it

Direct valve control is available for TRVs that expose their valve position as a writable entity, and for the models marked *built-in* below, whose valve control is part of Better Thermostat:

- **Sonoff TRVZB** (via Zigbee2MQTT or ZHA), *built-in*: Better Thermostat writes the opening and closing degree the TRV exposes
- **Sonoff TRV-ZBT** (via Zigbee2MQTT or ZHA), *built-in*: Better Thermostat writes its position into both `heating_valve_position` and `idle_valve_position`, so the valve holds it whether or not the TRV's own controller heats. ZHA shows the two as the opening and closing degree
- **Eurotronic Spirit Z / Aeotec ZWA021 / Eurotronic Stella Z** (Z-Wave JS), *built-in*: Better Thermostat drives the valve through the Multilevel Switch command class
- **Shelly BLU TRV**, once its built-in thermostat is switched off on the Shelly side and Home Assistant shows its valve position entity. Reload Better Thermostat after switching, so it finds the entity
- **Shelly TRV Gen1** (`SHTRV-01`), through its valve position entity. The first position Better Thermostat writes switches the TRV's own temperature control off
- **TRVs exposed via MQTT / Zigbee2MQTT** or **Z-Wave JS** with writable valve position entities (such as Eurotronic Spirit Zigbee `SPZB0001` or Danfoss/Popp/Hive TRVs)
- **ZHA TRVs** whose quirk exposes the valve position as a writable `number` entity. A valve position that ZHA only shows as a `sensor`, such as the PI heating demand of the Bosch Radiator Thermostat II, reports the opening but cannot set it

Without a built-in control, the valve entity has to accept writes. Where the device exposes both a writable valve number and a valve sensor that only reports the opening, Better Thermostat writes the number. A valve closing degree, such as the one on the Sonoff TRVZB, is never taken as the valve entity, because it holds the opposite of the opening. A TRVZB has direct valve control while at least one of its valve numbers is enabled: Better Thermostat writes the opening degree and the closing degree, the latter as the complement of the opening, and falls back to one other valve number only when neither is enabled. With all of them disabled, enable the opening degree entity and reload Better Thermostat. A TRV-ZBT has no closing degree: its second number is the opening while idle, which takes the position itself, and the valve is read back from `heating_valve_position`.

### 2. `Offset Based` *(Local temperature calibration)*

- **What it sends:** Writes a calibration offset (for example **`-4.0 °C`**, plus any boost/throttling from the active algorithm) to the TRV's `number.<trv>_local_temperature_calibration` entity while keeping the TRV's target display at **`21.0 °C`**. The TRV now believes its `23.0 °C` pipe reading is `19.0 °C` and opens its valve.
- **What it brings:** The physical display on the radiator continues to show your real `21.0 °C` room target instead of shifted numbers.
- **Automatic external sensor mirroring:** On TRVs with a dedicated external-sensor register—such as **Sonoff `TRVZB`**, **Sonoff `TRV-ZBT` (Gen2)**, and **Aqara `SRTS-A01`**—Better Thermostat also mirrors your room sensor's live temperature straight into the TRV automatically ([Room temperature written to the TRV](/working-devices/compatibility/#room-temperature-written-to-the-trv)).

:::caution[Watch out for narrow hardware offset limits!]
Many TRVs clamp their local offset in firmware (for example `±2.5 °C` on Saswell `SEA801`/`SEA802`, `±5.0 °C` on Eurotronic Spirit, `-6.0 °C` on several Tuya models, or `-12.7 °C` on Sonoff TRVZB).

**What goes wrong:** If your radiator sits behind a curtain, sofa, or cover where trapped air reaches `27 °C` while the room is `19 °C` (`8 °C` difference), a TRV capped at `-5.0 °C` can only correct `27 °C` down to `22 °C`. It still thinks the room is warmer than `21 °C` and **stops heating while your room stays cold!**

**The fix:** Switch `Calibration type` from `Offset Based` to **`Target Temperature Based`** (or **`Direct Valve Based`** if available).
:::

### 3. `Target Temperature Based` *(Always available for setpoint-capable TRVs)*

- **What it sends:** Leaves the TRV's internal offset untouched and instead shifts the **target temperature** sent to the TRV—for example, sending **`25.0 °C`** (or higher depending on the algorithm's demand) so the TRV opens its valve despite reading `23.0 °C` at the pipe. As the room approaches `21.0 °C`, Better Thermostat lowers the TRV setpoint smoothly until the valve closes right on target.
- **What it brings:** Works reliably with Home Assistant `climate` entities that expose either a single target temperature or a target temperature range (including ZHA, tado°, HomematicIP without offset entities, and radiators hidden behind curtains or furniture because it is not restricted by narrow `±2.5–5 °C` offset caps).
- **What you'll notice on the TRV screen:** Seeing **`26 °C` or `30 °C`** on the radiator's physical display while heating is **completely normal and expected**. Better Thermostat is temporarily pulling the valve open and will throttle it back down before your room exceeds `21.0 °C`.

:::tip[How 0–100 % algorithms work on Offset Based and Target Temperature Based TRVs]
Even without `Direct Valve Based`, algorithms like `(AI) Time Based`, `TPI`, and `PID` still compute a `0–100 %` valve demand. For `TPI`, `PID`, and the MPC modes on either calibration type, and for `(AI) Time Based` on `Target Temperature Based`, Better Thermostat translates `0 %` into a setpoint/offset at the TRV's current temperature (closing the valve) and `100 %` toward the TRV's maximum setpoint (opening the valve), giving you smooth proportional modulation on ordinary TRVs. `(AI) Time Based` on `Offset Based` uses its own legacy offset formula instead: the new offset is the current offset minus `(TRV minimum local calibration + TRV reading) × valve fraction` ([Virtual hydraulic balancing](/deep-explanations/hydraulic-balance/)).
:::

---

## Part 2: Quick comparison of all 8 `Calibration mode` algorithms

Qualitative ratings below reflect the single-TRV `balanced` profile of Better Thermostat's thermal benchmark (`uv run python -m tests.benchmark.runner`), run in 26 rooms fitted to measured homes. *Overshoot protection* follows the mean peak excess over the setpoint in those rooms, from `0.47 °C` for `(AI) Time Based` to `0.68 °C` for `PID`; MPC v2 on `Auto`, as a new installation runs it, peaks `0.62 °C` above it. Actual behavior depends on your room insulation, radiator sizing, hardware channel (`Direct Valve Based` vs. offset/setpoint), and room-sensor resolution (`0.1 °C` vs. `0.5 °C`).

| Exact UI name (`Calibration mode`) | Needs learning? | Overshoot protection | Warm-up speed | Valve & battery wear | Works with `Direct Valve`? | Uses `Overheating protection?` toggle? | Best for |
|---|---|---|---|---|---|---|---|
| **`(AI) Time Based (Default)`** | Yes (every heating cycle) | High | Medium–Fast | Medium–High | **Yes** | **Yes** (non-valve) | Everyday rooms; set-and-forget default |
| **`TPI Controller`** | **No** (instant) | High | Steady / Gentle | Medium *(less than PID and `MPC Predictive` on `0.5 °C` sensors; more than PID on a typical `0.1 °C` sensor, less on a noise-free one)* | **Yes** | No (built-in) | Bedrooms, well-insulated rooms, multi-TRV rooms, overshoot issues |
| **`(AI) MPC v2 (QP + Kalman, experimental)`** | Optional (`Auto` adapts) | Medium | Fast & smooth *(direct valve)* | Medium *(more motor starts than any other mode on `Auto`)* | **Yes (designed for it)** | No (built-in) | **Direct-valve TRVs** (Sonoff TRVZB, Shelly BLU, Spirit) |
| **`PID Controller`** *(Beta)* | Auto-Tune or manual | Medium *(once tuned, `≤0.2 °C` sensor)* | Fast *(direct valve)* | Medium *(higher on `0.5 °C` sensors)* | **Yes (best)** | No (built-in) | Sunny rooms, kitchens, hallways with sudden heat/cold swings (`0.1 °C` sensor) |
| **`Aggressive`** | No | Medium *(the boost can overshoot)* | **Fast** *(`+2.5 °C` boost, non-valve)* | **High** | No (falls back) | **Yes** | Drafty, poorly insulated, or sluggish rooms where fast heat-up beats precision |
| **`External Sensor Offset Only`** | No | TRV's own loop | TRV's own loop | Very low | No (falls back) | No | Smart TRVs (e.g. tado°) whose internal controller you like—just fixes sensor bias |
| **`MPC Predictive (Beta)`** | Yes (continuous) | Medium | Fast | **High** | Yes | No | Earlier 30-min predictive beta; prefer **TPI** or **MPC v2** for most rooms |
| **`No Calibration`** | No | TRV's own loop | TRV's own loop | Lowest | No (falls back) | No | Using BT only for window/door pause, Summer Mode, presets, or grouping |

### Which algorithm should I choose in 15 seconds?

- **Just starting out?** Keep **`(AI) Time Based (Default)`** or pick **`TPI Controller`**. Both are rock-solid across standard radiators.
- **Room overshoots target or has multiple radiators?** Pick **`TPI Controller`**.
- **Using a `Direct Valve Based` TRV (Sonoff TRVZB, Shelly BLU TRV, Spirit) and want cutting-edge predictive control?** Try **`(AI) MPC v2 (QP + Kalman, experimental)`** (or **`PID Controller`** if your room gets sudden sun/cooking heat and has a fast `0.1 °C` sensor).
- **Cold, leaky room takes forever to warm up?** Pick **`Aggressive`** (with `Overheating protection?` turned **On**).

Still unsure? Run the **[Interactive Configurator](/setup/configurator/)** for a tailored room profile.

---

## Part 3: What every algorithm does, brings, and causes

### 1. `(AI) Time Based (Default)`

- **In plain English:** Measures how fast *your specific room* actually warms up and cools down, then scales how wide it opens the radiator based on your room's thermal speed. *(Despite `(AI)` in the name, everything runs locally using transparent math—no cloud and no LLM.)*
- **How it works (concrete numbers):**
  Over normal heating and cooling phases, Better Thermostat tracks two diagnostic sensors on your device:
  - **`Heating Power`** (`0.005` to `0.2` °C/min, starting at `0.01`): how quickly the room warms when the radiator is hot.
  - **`Heat Loss`**: how quickly the room cools when heating is idle.

  Look at how differently `(AI) Time Based` opens the valve when your room is **`0.3 °C` below target**:

  | Room behavior | Learned `Heating Power` | Resulting valve demand at `0.3 °C` below target | Why? |
  |---|---|---|---|
  | Fast room / big radiator | `0.02 °C/min` | **~25 %** | Prevents overshooting a quick-heating room |
  | Average room (initial default) | `0.01 °C/min` | **~47 %** | Balanced mid-opening |
  | Slow, heavy, or cold room | `0.005 °C/min` | **~91 %** | Pushes hard so the room doesn't stall |

- **What `Overheating protection?` adds here (non-valve channels only):** On `Offset Based` and `Target Temperature Based` channels, once the room reaches target and goes `idle`, if residual radiator heat pushes the room past `target + tolerance`, Better Thermostat multiplies that excess by **`8×`** in the closing direction (e.g. `0.2 °C` past the band pushes the offset/setpoint by `1.6 °C` toward closed) to help stubborn valves close. *(When `(AI) Time Based` runs on `Direct Valve Based`, or when using direct controller modes like `TPI`, `PID`, or `MPC v2`, the `8×` post-adjustment does not apply because the valve closes to `0 %` directly.)*
- **Tips & maintenance:**
  - Turn on the **`Pause Learning`** switch while a wood stove/fireplace burns or while your boiler stops radiator flow for domestic hot water ([Pausing learning](/setup/pause-learning/)).
  - If you relocate your room sensor, bleed a previously air-locked radiator, or change your boiler's flow temperature, reset the learned speed via **Developer Tools → Actions → `better_thermostat.reset_heating_power`**.

---

### 2. `TPI Controller` *(Time Proportional Integral)*

- **In plain English:**
  TPI (Time Proportional Integral) turns the distance from your target (plus, when an outdoor temperature is available, the difference between target and outdoor temperature) into a duty cycle between 0 and 100 %. Better Thermostat uses that duty cycle as a steady valve opening: at 60 % demand the valve is held 60 % open. Despite its name, the controller has no integral term: the opening follows the current gap alone, so it acts as a proportional controller with a fixed gain.
- **Important clarification (no noisy on/off clicking!):** Classic electric TPI thermostats click a relay 100 % ON and 0 % OFF every few minutes. **Better Thermostat does NOT pulse your radiator valve open and shut.** Instead, it holds TPI's calculated percentage as a **steady proportional valve opening**, saving motor gears and batteries.
- **How it works (concrete numbers):**
  TPI combines `60 %` per `°C` of indoor temperature gap (`coef_int = 0.6`) with `1 %` per `°C` of indoor-to-outdoor temperature difference (`coef_ext = 0.01`).
  Suppose your **Target is `21.0 °C`** and your **Outdoor temperature is `5.0 °C`** (`16 °C` colder outside → `+16 %` steady heat-loss compensation):

  | Current room temperature | Gap to `21.0 °C` | TPI valve demand | What happens in the room |
  |---|---|---|---|
  | **`19.5 °C`** | `1.5 °C` too cold | **`100 %`** (`90 % + 16 %`, capped) | Full heat-up power |
  | **`20.5 °C`** | `0.5 °C` below target | **`46 %`** (`30 % + 16 %`) | Gently throttles down *before* hitting `21.0 °C` |
  | **`21.0 °C`** | `0.0 °C` (right on target!) | **`16 %`** (`0 % + 16 %`) | Holds a small steady opening for the heat escaping outdoors. Note that at target the room's `hvac_action` is `idle`, so if your boiler is switched off whenever no room reports heating, this `16 %` request receives no hot water. |
  | **`21.3 °C`** | `0.3 °C` above target | **`0 %`** | Shuts completely if sunlight or body heat warms the room |

  *(Without an outdoor sensor or weather entity, TPI still works great using just the `60 %` per `°C` indoor term, closing to `0 %` at `21.0 °C`.)*
- **Limits:** The two coefficients are fixed. In a room that heats up quickly, for example by `0.8 °C` in `20–30` minutes, the `60 %` per `°C` gain and the cut to `0 %` at `0.3 °C` above target can make the room swing around its target. For such a room, use `MPC v2` with the room size `Small` on a `Direct Valve Based` TRV, and `(AI) Time Based` on an `Offset Based` or `Target Temperature Based` TRV, whose setpoint grid rounds MPC v2's fine adjustments away.
- **Best for:** Bedrooms (ultra-quiet), well-insulated modern homes, rooms with 2+ radiators, and rooms that heat up slowly or moderately and overshoot with `(AI) Time Based` or `Aggressive`.

---

### 3. `(AI) MPC v2 (QP + Kalman, experimental)`

MPC v2 is an experimental predictive controller. It estimates the room's state with a Kalman observer and computes the valve opening by solving a small optimisation problem (a quadratic program) over a receding horizon. With the Direct Valve Based calibration type that opening is written to the TRV as it stands (see [Direct valve control](#direct-valve-control)). With any other calibration type, MPC v2 turns the opening into a setpoint between the TRV's current reading and its maximum: the wider the opening, the higher the setpoint. Target Temperature Based sends that setpoint to the TRV as its target temperature; Offset Based leaves the target temperature as it is and moves the calibration offset by the difference instead, rounded to the TRV's offset step and limited to its offset range.

- **In plain English:** Like an experienced driver coasting before a red traffic light, MPC v2 tracks how much heat is already stored inside the radiator metal and room air, predicting ahead so it closes the valve *before* thermal momentum overshoots your setpoint.
- **What it brings over simpler controllers:**
  - **Kalman state observer:** Estimates the hidden thermal inertia of your room (`MPC v2 Virtual Temperature`) and automatically adapts to coarse room sensors (such as `0.5 °C` step sensors) without staircase jumps in valve movement.
  - **Smooth quadratic-program (QP) horizon:** Penalizes both temperature error *and* unnecessary valve travel. On `Auto` the valve nevertheless starts more often than under any other mode (see *Valve & battery wear* above).
  - **Automatic disturbance & parameter adaptation:** Tracks unmodeled heat gains like sunshine or people (`MPC v2 Disturbance`) under every room size. With `MPC v2 room size` on `Auto`, it also refits the room time constant (`MPC v2 Room Time Constant`) and the radiator's heating gain in the background once enough history accumulates.
- **Choosing `MPC v2 room size` (Screen 2):** This choice decides whether MPC v2 learns its room model from your room's data.
  - **`Auto` (Default): learns the room model.** It starts from a fast room model, a room time constant of `120 min` (`2 h`), and keeps it until the first re-identification is accepted. A model faster than the room only makes MPC v2 regulate more cautiously, while one much slower than the room lets the temperature swing. It refits the room time constant and the heating gain to recorded heat-up and cool-down phases (re-identification), at most once every 6 hours and only once it has recorded 240 samples, one per control cycle at most once a minute, and switches to the fit only when it predicts the room clearly better than the current model. A fit needs at least three usable heat-up or cool-down phases and an outdoor temperature from an outdoor sensor or weather entity; in the benchmark's measured rooms the first fit was accepted after about two and a half days. Re-identification runs only for a single TRV whose valve opening Better Thermostat knows, because it writes the valve or the TRV reports it. Until a fit is accepted, a group of TRVs in one room, a room without an outdoor temperature and a TRV whose opening Better Thermostat neither writes nor receives as a report stay on the `120 min` start model, and so does a room held at one setpoint that never records a usable heat-up phase, as underfloor heating often is; a room that has accepted a fit keeps it if such an input goes missing later. Pick a fixed room size for a room that never gets a fit. In the benchmark, `Large` scored higher than the start model on underfloor heating (`0.972` vs `0.904`), and in rooms with three equal TRVs `Medium` scored higher than it (`0.826` vs `0.807`), while `Large` (`0.809`) could not be told apart from it.
  - **`Small` / `Medium` / `Large`: fixed room model, no learning.** The room time constant stays at the preset value (`Small`: about `3 h`; `Medium`: about `8 h`; `Large`: about `12 h`) for as long as the option is set. These presets switch re-identification off: Better Thermostat records no data for it, and a fit learned earlier under `Auto` is ignored until you switch back. The disturbance estimate and the controller's error integral still adapt, so the room still settles on its target; only the room model does not change. Pick a preset only when you want the room model to stay fixed.
- **Diagnostic entities:** Enable the 4 opt-in sensors (`MPC v2 Virtual Temperature`, `MPC v2 Coupling`, `MPC v2 Disturbance`, `MPC v2 Room Time Constant`) on the device page if you want to inspect the live model ([Entities & attributes](/setup/entities/)).
- **Best for:** Rooms with **`Direct Valve Based`** TRVs (Sonoff TRVZB, Shelly BLU TRV, Eurotronic Spirit) where you want tight comfort with minimal overshoot. *(On `Offset Based` or `Target Temperature Based` TRVs, its fine 1–2 % valve adjustments get rounded by the TRV's `0.5 °C` setpoint grid—use `TPI Controller` or `(AI) Time Based` there instead.)*

#### Why MPC v2 does not use the flow temperature

Users with heat pumps or weather-compensated boilers often ask why MPC v2 has no setting or sensor input for radiator flow (supply) temperature.

Internally, MPC v2 models a reference `65 °C` heat source because **what determines the required valve opening is the ratio between flow temperature and radiator surface area**: a heat pump running `35 °C` water through oversized low-temperature radiators (or underfloor loops) needs almost the same steady valve percentage as a `65 °C` gas boiler feeding smaller classic radiators.

In Better Thermostat's 40-scenario thermal benchmark (`S29`, `S33`, `S39`, `S40`):
- Feeding a lower flow temperature *without* knowing the exact physical radiator wattage made MPC v2 worse on heat pumps: on the two heating-curve scenarios (`S39`, `S40`) the room overshot its target further (`0.53 K` vs `0.42 K`) and the valve travelled about `30 %` more. The figures are in [Design decisions](/internals/design-decisions/).
- Even with a live flow-temperature sensor and matched radiator sizing (measured on the `Medium` room model), accuracy improved by just `0.016 °C`—far smaller than a room thermometer's own accuracy—while MPC v2's disturbance observer and `Auto` re-identification absorb gradual heating-curve shifts automatically.
- If your boiler temporarily stops heating radiators altogether (for example during a 45-minute domestic hot water cycle), use the **[Pause Learning switch](/setup/pause-learning/)** so no algorithm misinterprets cold pipes as room heat loss.

---

### 4. `PID Controller` *(Beta)*

- **In plain English:** Classic industrial cruise-control combining three reactions:
  - **P (`Proportional`):** Pulls harder the further the room is below target right now.
  - **I (`Integral`):** Slowly adds extra valve opening if a cold winter day leaves the room stubbornly `0.2 °C` below target for an hour.
  - **D (`Derivative`):** Hits the brakes as soon as room temperature starts rising fast (or when afternoon sun / cooking heats the room), read from the room temperature smoothed over time so two control cycles a few seconds apart do not jolt the valve.
- **What you'll notice:** Tight setpoint holding and quick recovery from sudden disturbances, with **more valve movement** (and faster battery drain) than `TPI` on a `0.5 °C` sensor or a noise-free `0.1 °C` one, and **less** than `TPI` and `(AI) Time Based` on a typical, slightly noisy `0.1 °C` sensor.
- **Best setup:** Shines with **`Direct Valve Based`** TRVs and a responsive room sensor reporting **`0.1 °C`** changes every 1–5 minutes. Avoid PID if your room sensor only updates in `0.5 °C` jumps (coarse steps cause derivative spikes).

#### Auto-tuning and manual tuning

When `PID Controller` is selected, Better Thermostat exposes four configuration entities on the device ([Entities & attributes](/setup/entities/)): **`PID Auto Tune`** (`switch`, **On** by default) and the **`PID Kp (Proportional)`**, **`PID Ki (Integral)`**, and **`PID Kd (Derivative)`** `number` entities.

**How tuning proceeds:**

- **At the start:** The controller keeps its gains per TRV and per target temperature, rounded to 0.5 °C. It starts from the gains kept for the current target: values you set on the PID numbers, or values it tuned earlier at that target. A target with neither starts from the defaults (Kp=60, Ki=0.01, Kd=2000), so tuning starts over at a target it has not seen. You may notice slight temperature oscillations as it adjusts.
- **While tuning:** The algorithm adjusts the gains at most every 5 minutes, and only when one of these conditions holds (the "target band" is 0.1 °C either side of the target):
  - **Overshoot:** The room was more than 0.2 °C on one side of the target and is now more than 0.2 °C on the other side, for example it heated from below to 0.3 °C above the target. It decreases Kp (less aggressive), increases Kd (more damping) and decreases Ki. A room that comes up to the target and stays below it, or ends up less than 0.2 °C above it, is not an overshoot. Changing the target starts the comparison over, so the room being on the other side of the new target does not count
  - **Sluggish response:** The room is more than 0.1 °C below the target, its temperature changes by less than 0.005 °C per minute (0.3 °C per hour) and the valve output is below 95 %. It increases Ki and Kp
  - **Steady state:** The room is inside the target band and the valve output is below 20 %. It decreases Ki
  - **Holding the target:** The room is inside the target band and Kd is above its default of 2000. Kd falls by 1 % toward 2000, and no further. Damping added by overshoots therefore wears off again while the room holds the target
- **Settled:** Kp stops changing once the room no longer overshoots and no longer heats up too slowly, and Kd returns to 2000 while the room holds the target. While the room holds the target with a small valve output, Ki keeps shrinking every 5 minutes until it reaches its lower limit of 0.001. How many heating cycles that takes depends on the room; the code sets no fixed period.

**What to expect:**

- Auto-tuning adjustments happen at least 5 minutes (300 seconds) apart and stay within safe bounds (`Kp`: `10–500`, `Ki`: `0.001–2.0`, `Kd`: `100–10,000`).
- The integral term belongs to the TRV, not to a target, so changing the target does not restart it: a higher target opens the valve further at once, a lower one closes it further

**Manual tuning:**

Each TRV's *PID Kp (Proportional)*, *PID Ki (Integral)* and *PID Kd (Derivative)* numbers accept Kp from 0 to 1000, Ki from 0 to 100 and Kd from 0 to 10,000, and Better Thermostat keeps a value set there, including 0 (Kd 0 makes a PI controller). With auto-tuning on, a value you set is the starting point it adjusts from. Auto-tuning keeps to the ranges listed above, so it can move a value set outside them into the range in a single step: Ki 0 becomes 0.001 at its first adjustment, and Kp 800 becomes 500 the first time the room heats up too slowly. Kd 0 stays 0, and a Kd above 2000 falls back toward 2000 while the room holds the target. Turn off the *PID Auto Tune* switch to keep fixed values.

The *PID Auto Tune* switch and the values you set apply to the TRV at every target temperature. Turning auto-tuning off keeps the gains the numbers show at that moment, which are the ones in use at the current target, and the controller then uses them at every target; a value you set afterwards replaces them at every target too. With auto-tuning on, a target that has learned its own value uses it, and a target not tuned yet starts from the value you set, or from the values kept when auto-tuning was last turned off.

| What you observe with PID | Manual adjustment |
|---|---|
| Room warms up too slowly | Increase **`PID Kp (Proportional)`** by 20–30 % |
| Room settles `0.2–0.4 °C` below target and stays there | Slightly increase **`PID Ki (Integral)`** |
| Room overshoots on initial heat-up | Lower **`PID Ki (Integral)`** and/or raise **`PID Kd (Derivative)`** |
| Valve hunts back and forth continuously | Lower **`PID Kp (Proportional)`** and **`PID Kd (Derivative)`** (or switch to **`TPI Controller`**) |
| Want a clean slate after changing radiators or sensors | Run action **`better_thermostat.reset_pid_learnings`** (enable `apply_pid_defaults` to restore baseline `Kp`/`Ki`/`Kd`) |

---

### 5. `Aggressive`

- **In plain English:**
  Aggressive works like External Sensor Offset Only but pushes the TRV harder: while the thermostat is heating, it shifts the offset or setpoint a further 2.5 °C in the heating direction, unless the correction already reaches that far, so the TRV opens wider than it otherwise would. It also skips the tolerance delay: while the thermostat is idle, it does not shift the offset or setpoint toward closed by twice the tolerance. Heating itself still starts only once the room drops below `target - tolerance`.
- **What you'll notice:** Radiators get hot very fast, which feels great in cold, drafty, or rarely used rooms—but heavy cast-iron radiators or small well-insulated rooms will **overshoot** past the target once the valve shuts.
- **Important notes:**
  - Always keep **`Overheating protection?` turned On** with `Aggressive` so Better Thermostat pushes the offset or setpoint toward closed by `8×` the excess if residual heat carries the room past `target + tolerance`.
  - `Aggressive` does **not** calculate a `0–100 %` valve percentage; do not pair it with `Direct Valve Based`.

---

### 6. `External Sensor Offset Only` *(formerly called "Normal")*

- **In plain English:** Pure 1-to-1 thermometer correction—nothing more. If your room sensor reads `19.0 °C` and the TRV reads `23.0 °C`, Better Thermostat tells the TRV *"the temperature is `4.0 °C` lower than you think"* and leaves 100 % of the heating decisions to the TRV's own built-in firmware.
- **Key difference from every other mode:** `External Sensor Offset Only` applies **no tolerance band**, **no boost**, **no learning**, and **no `Overheating protection?` hook**. Every meaningful room-sensor update refreshes the offset/setpoint mapping directly.
- **Best for:** Premium TRVs (such as tado° or modern Danfoss Ally valves) whose built-in internal PID controller you already love, when all you want is to replace their biased radiator-side thermometer with your room sensor plus Better Thermostat's window pause, Summer Mode, and presets.

---

### 7. `MPC Predictive (Beta)`

- **In plain English:**
  MPC (Model Predictive Control) predicts how your room temperature will change over the next 30 minutes, in six steps of five minutes. It reads several inputs, among them:
  your room sensor, outdoor temperature, and learned diagnostic parameters (`MPC Gain`, `MPC Loss`, `MPC Insulation (Ka)`, `Virtual Temperature`).
- **Should I use it?**
  MPC is still in testing. In the project's benchmark it overshoots about as much as PID and more than TPI, it works the valve harder than PID or TPI, and with several radiators in one room it fell behind TPI in the benchmark's training rooms, though not in the rooms held back to confirm that. For a room that overshoots, start with TPI instead.
  - For **`Direct Valve Based`** TRVs, choose **`(AI) MPC v2 (QP + Kalman, experimental)`** instead.
  - For **`Offset Based`** or **`Target Temperature Based`** TRVs, choose **`TPI Controller`** or **`(AI) Time Based (Default)`** instead.

---

### 8. `No Calibration`

- **In plain English:** Passes your exact target temperature (`21.0 °C` → `21.0 °C`) straight through to the TRV without shifting its offset, setpoint, or valve percentage. *(Unlike `External Sensor Offset Only`, the configured `Tolerance` band still gates when Better Thermostat switches between heating and idle.)*
- **Best for:** Setups where your TRV **already receives an external room sensor natively** (for example via a direct Zigbee/Matter binding or Danfoss Ally external room sensor input; on a Shelly BLU TRV, this applies only when its built-in thermostat is enabled under `Target Temperature Based`—in `Direct Valve Based` valve-only mode, use one of the 5 valve-computing modes instead) and you only want Better Thermostat's **wrapper features**: window & door pause, 24h-damped Summer Mode, multi-TRV room grouping, presets, child lock, and fail-soft monitoring.
