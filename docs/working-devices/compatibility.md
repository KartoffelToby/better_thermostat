---
title: Supported devices & compatibility
description: Which Home Assistant integrations and TRV models work with Better Thermostat, Zigbee2MQTT vs. ZHA differences, Shelly BLU TRV setup, built-in model quirks, and known limitations.
---

## Supported devices

**Any radiator thermostat or wall thermostat exposed as a `climate` entity in Home Assistant (with a writable target temperature) works with Better Thermostat.**

Because Better Thermostat talks through Home Assistant entities rather than directly to a radio stick, **your underlying integration determines which [`Calibration type`](/calibration_algorithms/) options are unlocked:**

| Integration | `Target Temperature Based` | `Offset Based` | `Direct Valve Based` (`0–100 %`) | Notes |
|---|---|---|---|---|
| **Zigbee2MQTT (Z2M)** *(Recommended for Zigbee)* | ✅ All TRVs | ✅ Most TRVs (`number.*_local_temperature_calibration`) | ✅ Supported models (`TRVZB`, `SPZB0001`, Danfoss/Popp/Hive) | Exposes full device clusters (offsets, valve position, child lock, external sensor input). Enable Z2M's **Availability** tracking so unavailable TRVs are reported through Better Thermostat's critical-entity error path ([Missing entity](/faq/missing-entity/)). |
| **ZHA (Zigbee Home Automation)** | ✅ All TRVs | ⚠️ Device-dependent (many TRVs hide offset in ZHA) | ⚠️ Rarely exposed | Works reliably via `Target Temperature Based` even when ZHA only creates a `climate` entity. |
| **Shelly (Native HA)** | ✅ Shelly TRV Gen1 (`SHTRV-01`) | ✅ Where exposed | ✅ **Shelly BLU TRV** (via BLU Gateway Gen3), **Shelly TRV Gen1** (`SHTRV-01`) | Disable Shelly's internal auto-temp mode on BLU TRVs to unlock writable valve control; the Gen1 needs no such step (see below). |
| **Homematic(IP) Local / OpenCCU** | ✅ All TRVs | ✅ Yes (via `select.*_temperature_offset` once un-ignored) | ❌ Not writable | Un-ignore `TEMPERATURE_OFFSET` in OpenCCU ([instructions](/configuration/#homematicip--openccu-enabling-offset-based-calibration)) and keep the **HomematicIP** 10-minute duty-cycle option enabled. |
| **Z-Wave JS** | ✅ All TRVs | ✅ When exposed as a `number` entity (including `0.1 °C` / `0.01 °C` config parameters once enabled) | ✅ **Eurotronic Spirit Z / Aeotec `ZWA021`**, Eurotronic `STELLA Z` | On `ZWA021`, Better Thermostat supports parameter 8 local offsets and engages *Manufacturer Specific* mode when `Direct Valve Based` is chosen. |
| **tado° / deCONZ / Matter / Generic `climate`** | ✅ All TRVs | ✅ tado°, deCONZ, and any device exposing an offset entity | ❌ Usually not exposed | Works out of the box (Matter remote-sensing bindings automatically select `No Calibration`). |
| **ESPHome** | ✅ All climate entities | ✅ Where your configuration publishes an offset `number` | ✅ Where your configuration publishes a valve position `number` | One climate entity and one valve number per device, see [ESPHome](#esphome-direct-valve-control). |
| **Ramses RF** | ✅ Heating Zones| ❌ Not supported | ❌ Not exposed | See [RAMSES RF](#ramses-rf) section for details |

---

## Local offset & direct valve requirements

### Local offset calibration (`Offset Based`)

`Offset Based` calibration is offered whenever your integration exposes a writable temperature calibration entity (`number` or `select`) on the TRV device:

- **Zigbee2MQTT**, **tado°**, **deCONZ**, and **Homematic(IP) Local / OpenCCU** (once `TEMPERATURE_OFFSET` is un-ignored)
- **Z-Wave JS**, when the TRV exposes a calibration entity. A configuration parameter is used as one when its unit is degrees Celsius or a tenth or hundredth of one: the temperature offset of the Eurotronic Spirit and the Aeotec ZWA021, parameter 8, counts tenths of a degree and is read and written in that unit, and its reserved value -128 (external sensor) is never written. Home Assistant creates configuration parameters disabled, so enable that entity and reload Better Thermostat
- Any other integration whose TRV exposes a calibration entity (a `number` or `select`) that Better Thermostat can find

### Direct valve control (recommended for MPC/PID)

Direct valve control requires one of:

1. Adapter support in Better Thermostat together with a controllable valve position entity exposed by your TRV/integration
2. A valve control built into Better Thermostat for your model, as for the Sonoff TRVZB and TRV-ZBT and the Eurotronic Spirit Z / Aeotec ZWA021 (see [Direct valve control](/calibration_algorithms/#devices-that-support-it))

Devices that expose a controllable valve position work best with the advanced control modes (`(AI) MPC v2`, `TPI Controller`, `PID Controller`, and `(AI) Time Based`), because Better Thermostat can set the valve opening directly. Select the **`Direct Valve Based`** calibration type to use it.

---

## Built-in device quirks & optimizations

Better Thermostat automatically detects the device model in Home Assistant's Device Registry and loads dedicated quirk fixes where needed—no manual configuration required:

| Model ID / Family | Brand & Device | What Better Thermostat handles automatically |
|---|---|---|
| **`TRVZB`** | **Sonoff Zigbee TRV (Z2M & ZHA)** | Supports **`Direct Valve Based`** (`0–100 %` via opening and closing degree numbers), **`Offset Based`** (note `-12.7 °C` firmware lower bound), and automatically **mirrors your external room sensor reading** into the TRV's external temperature input and selects external sensor mode (unless `Keep the TRV's sensor selection` is enabled). |
| **`TRV-ZBT`** | **Sonoff Zigbee TRV Gen2** | Automatically mirrors your external room sensor reading into the TRV's external sensor input. Supports `Direct Valve Based`: Better Thermostat writes the valve position into both `heating_valve_position` and `idle_valve_position` ([Direct valve control](/calibration_algorithms/#devices-that-support-it)). |
| **`SRTS-A01`** | **Aqara Smart Radiator Thermostat E1**, Aqara Radiator Thermostat W600 (Zigbee2MQTT: `WT-A03E`) | Automatically mirrors your external room sensor reading into `external_temperature_input` and switches `sensor` between `external` (during normal `optimal` control) and `internal` (during `sensor_fallback` / `hold`), unless `Keep the TRV's sensor selection` is enabled. |
| **`014G2461`** | **Danfoss Ally (`014G2461` / `014G2463`), Popp `701721`, Hive `UK7004240` (Z2M); `eTRV0100` / `eTRV0101` / `eTRV0103`, Popp `eT093WRO` / `eT093WRG`, Hive `TRV001` / `TRV003` (ZHA)** | In **`No Calibration`** mode, automatically writes your room sensor reading (refreshed every 30 min) to `external_measured_room_sensor` (ZHA: *External temperature sensor*) so the Danfoss firmware regulates on your room thermometer natively. |
| **`SBTR-001AEU` (`Shelly BLU TRV`)** | **Shelly BLU TRV (via BLU Gateway)** | Dedicated **`Direct Valve Based`** adapter (`0–100 %` valve actuator, `25 %` emergency opening on total sensor loss), or writes your room temperature to `external_temperature` when used in **`No Calibration`** mode with Shelly's own thermostat enabled. See dedicated setup rules below. |
| **`SHTRV-01`** | **Shelly TRV (Gen1 Wi-Fi)** | Supports **`Direct Valve Based`** (`0–100 %`) through its `Valve position` number (see the Shelly setup rules below). Prevents `4.0 °C` minimum-setpoint writes from unintentionally reporting back as the user turning the thermostat `off` (the lowest setpoint written while heating is `5.0 °C`, because the TRV also takes `4.5 °C` as `4.0 °C`). |
| **`SPZB0001`** | **Eurotronic Spirit Zigbee** | Supports **`Direct Valve Based`** (`0–100 %`) and safely clamps **`Offset Based`** writes to the hardware's `±5.0 °C` limit. |
| **`ZWA021`** | **Eurotronic Spirit Z / Aeotec Z-Wave** | Automatically switches the TRV into its hidden Z-Wave *Manufacturer Specific* mode (`Multilevel Switch`) when **`Direct Valve Based`** is selected, and supports Z-Wave parameter 8 (`0.1 °C` tenths of a degree, skipping reserved `-128`) for **`Offset Based`** calibration once enabled in Home Assistant. When parameter 8 is set to `-128` and **`No Calibration`** is selected, reports your room temperature to the TRV (see [Room temperature written to the TRV](#room-temperature-written-to-the-trv)). The Eurotronic `STELLA Z` gets the same **`Direct Valve Based`** handling; it has no offset parameter. |
| **`COZB0001`** | **Eurotronic Comet Zigbee** (also when it reports `SPZB0001`, as under ZHA: Better Thermostat recognizes it by its IEEE address) | Compensates for firmware that applies `local_temperature_calibration` to the internal setpoint instead of the reported temperature reading. |
| **`SEA801-Zigbee` / `SEA802-Zigbee`** | **Saswell / Tuya OEM Zigbee TRVs, Nous `H1Z`** (through ZHA they report `TS0601`; Better Thermostat recognizes them by their manufacturer string) | Normalizes offset rounding quirks. *(Hardware has a small local offset window—switch to **`Target Temperature Based`** if the radiator sits in a hot pocket!)* |
| **`BTH-RM` / `BTH-RM230Z`** | **Bosch Smart Home Thermostats** (ZHA: `RBSH-RTH0-BAT-ZB-EU` / `RBSH-RTH0-ZB-EU`) | Adapts temperature ranges and dual-setpoint climate handling. |
| **`ME167`** | **Avatto Zigbee TRV** | Verified offset passthrough and state synchronization. |
| **`BHT-002-GCLZB`** | **Moes / Beca Wall Thermostat** (Zigbee2MQTT: `BHT-002`, `BHT-002/BHT-006`) | Sanitizes erroneous `±1e6` floating-point calibration values sometimes published via Zigbee2MQTT. |
| **`TS0601` / `TS0601_thermostat` / `TV02-Zigbee`** | **Tuya / Moes / TuYa OEM Zigbee TRVs**, with the Zigbee2MQTT white labels Immax `07732L`, Emos `P5630S`, THALEOS `HY368` (`TS0601_thermostat`) and Moes `ZTRV-ZX-TV01-MS` / `TV01-ZB` / `ZTRV-ZX-TV02`, AlecoAir `HA-08_THERMO`, GIEX `TV06`, EKF `ETT-8` (`TV02-Zigbee`) | Direction-aware offset rounding and mode handling for quirky Tuya cluster implementations. |
| **`18437` / `20480` / `38` / `KE100` (Matter)** | **Aqara Radiator Thermostat W600 (`18437`), IKEA LILJEBAGGE (`20480`), Tink Basics TRV (`38`, Tink devices only), Kasa KE100 behind the Kasa hub (`KE100`)** | Home Assistant's Matter integration names the first three by their Matter product id. Their offset entities accept `-12.7` to `12.7 °C`, but the devices apply less of it or none. **`Offset Based`** writes to the W600 are held to the `±5.0 °C` it applies. Writes to the LILJEBAGGE on firmware `1.1.12` and newer are held to the `±2.5 °C` it applies. The LILJEBAGGE on firmware before `1.1.12`, the Tink TRV and the KE100 over Matter do not apply the offset to the temperature they report, so Better Thermostat does not offer **`Offset Based`** for them and its calibration writes no offset; when it starts, it resets an offset left on the device to `0`. Use **`Target Temperature Based`**. |
| **`Eve Thermo` (HomeKit)** | **Eve Thermo through Home Assistant's HomeKit Device integration** | Ignores a current temperature of exactly `40.0 °C`, which the thermostat's entity can show for a while in place of a measurement, and keeps the last reading before it for calibration. While the room sensor is unavailable and the room temperature comes from the TRVs, a TRV showing `40.0 °C` is left out until it reports a measurement again. |
| **`Heater` (TermoWeb)** | **TermoWeb Electric Radiators (`ha-termoweb`)** | Automatically inverts the temperature offset sign (`+1 K` offset lowers reported reading by `1 K` on TermoWeb hardware). |

:::caution[Community notes on tricky budget TRV firmware]
- **Moes `BRT-100`:** Known in community reports for aggressive internal eco/step jumps (`1–2 °C` steps) that fight external offset loops; use **`Target Temperature Based`** and disable all internal schedules/eco modes in Zigbee2MQTT.
- **Nedis `ZBHTR10WT`:** Lacks full converter exposure in several Zigbee stacks; verify that `climate` setpoints apply reliably in Home Assistant before wrapping it.
:::

Missing a quirk for your TRV model? [Open a GitHub issue](https://github.com/KartoffelToby/better_thermostat/issues) with a [Diagnostics download](/faq/debugging/).

### Devices that are known to work

Models with dedicated built-in handling in Better Thermostat:

- `014G2461` (Danfoss Ally, also Danfoss `014G2463`, Popp `701721` and Hive `UK7004240`; through ZHA `eTRV0100`, `eTRV0101`, `eTRV0103`, `eT093WRO`, `eT093WRG`, `TRV001` and `TRV003`)
- `18437` (Aqara W600 under Matter)
- `20480` (IKEA LILJEBAGGE under Matter)
- `38` (Tink Basics TRV under Matter)
- `BHT-002-GCLZB` (Zigbee2MQTT names it `BHT-002`, or `BHT-002/BHT-006`)
- `BTH-RM` (through ZHA `RBSH-RTH0-BAT-ZB-EU`)
- `BTH-RM230Z` (through ZHA `RBSH-RTH0-ZB-EU`)
- `COZB0001` (Eurotronic Comet Zigbee, also when it reports `SPZB0001`)
- `Eve Thermo` (through the HomeKit Device integration)
- `Heater` (TermoWeb electric radiator, through the `ha-termoweb` integration)
- `KE100` (Kasa KE100, through the Kasa hub over Matter)
- `ME167` (Avatto)
- `SEA801-Zigbee` / `SEA802-Zigbee` (also Nous `H1Z`)
- `SBTR-001AEU` (Shelly BLU TRV)
- `SHTRV-01` (Shelly TRV, Gen1)
- `SPZB0001` (Eurotronic Spirit Zigbee)
- `SRTS-A01` (Aqara Smart Radiator Thermostat E1, also the Aqara W600 under Zigbee2MQTT as `WT-A03E`)
- `TRV-ZBT` (Sonoff TRV-ZBT)
- `TRVZB` (Sonoff TRVZB)
- `TS0601` (through ZHA: a Saswell SEA801/SEA802 head gets its handling, every other Tuya TRV passes its calibration through unchanged)
- `TS0601_thermostat` (also Immax `07732L`, Emos `P5630S`, THALEOS `HY368`)
- `TV02-Zigbee` (also Moes `ZTRV-ZX-TV01-MS`, `TV01-ZB` and `ZTRV-ZX-TV02`, AlecoAir `HA-08_THERMO`, GIEX `TV06`, EKF `ETT-8`)
- `ZWA021` (Eurotronic Spirit Z / Aeotec ZWA021, Z-Wave; also ZVIDAR `Z-TRV-V01` and Eurotronic `STELLA Z`)

---

## Room temperature written to the TRV

Some TRVs can regulate on a room temperature sent to them instead of their own sensor. For these models Better Thermostat writes its room temperature to the device:

- **Sonoff TRVZB and TRV-ZBT** (Zigbee2MQTT): to `external_temperature_input`, and switches the device's temperature sensor selection to it. A TRVZB paired through ZHA gets it in `external_temperature_sensor_value`, and its `external_temperature_sensor` switch is turned on. With the TRV's advanced option **Keep the TRV's sensor selection** on, the value is still written but the selection and the switch stay as you set them, for example on `local_temperature` so that each TRV regulates on its own sensor (see [Configuration](/configuration/#second-step)).
- **Aqara SRTS-A01 (Smart Radiator Thermostat E1)** (Zigbee2MQTT): writes the room temperature to `external_temperature_input` and switches the device's `sensor` selector to `external` while Better Thermostat is in normal (`optimal`) control. Because the SRTS-A01 does not time out an external reading on its own, Better Thermostat automatically switches `sensor` back to `internal` whenever the room sensor enters `sensor_fallback` or `hold` (unless **Keep the TRV's sensor selection** is turned on). If the configured room sensor belongs to the SRTS-A01 itself, its reading is not written back and Better Thermostat keeps `sensor` on `internal`. With **Keep the TRV's sensor selection** turned on, Better Thermostat leaves the selector alone, so set `sensor` to `internal` yourself.
- **Aqara Radiator Thermostat W600** (Zigbee2MQTT, `WT-A03E`): handled exactly like the SRTS-A01, through the same `sensor` selector and `external_temperature_input`. The W600 returns to its own sensor after 75 minutes without a written temperature; Better Thermostat's 30-minute refresh keeps it on the room temperature. A W600 paired through Matter is not covered here.
- **Danfoss Ally, Popp 701721, Hive UK7004240** (Zigbee2MQTT and ZHA): to `external_measured_room_sensor`, in hundredths of a degree Celsius as Zigbee2MQTT expects, but only with the calibration mode **No Calibration**. The device corrects for its own sensor itself once it has the room temperature, so any other calibration mode would correct the same bias a second time. A change of at least 0.1 °C is written at once. An unchanged value goes out again with Better Thermostat's 30-minute refresh, which stays within the time after which the device drops the value and returns to its own sensor: 3 hours, or 35 minutes with `radiator_covered` on. Better Thermostat does not change `radiator_covered`; set it to match how the radiator is mounted. Through ZHA the input is the number **External temperature sensor** (`external_temperature_sensor`), which takes degrees Celsius, and `radiator_covered` is the switch **Prioritize external temperature sensor**. Open windows are not reported through `window_open_external`, and `heat_available` is not used.
- **Shelly BLU TRV** (SBTR-001AEU, Home Assistant's Shelly integration): to its **External temperature** number (`external_temperature`), but only with the calibration mode **No Calibration** and not under **Direct Valve Based** control, for the same reason as the Danfoss Ally: the TRV corrects for its own sensor once it has the room temperature, and under direct valve control its own thermostat is off. Only readings Better Thermostat accepts are written; its sensor filter can hold a small or flickering change back for a while. An accepted change of at least 0.1 °C is written at once. An unchanged value goes out again with the first accepted reading or 30-minute refresh that comes at least 5 minutes after the last write, so two writes stay less than 35 minutes apart. If the number is missing or disabled, a warning is logged once.
- **Eurotronic Spirit Z / Aeotec ZWA021** (Z-Wave JS): as a Sensor Multilevel air temperature report (command class 49), but only while three things hold: the calibration mode is **No Calibration**, the calibration type is not **Direct Valve Based**, and the TRV's temperature offset (configuration parameter 8) holds its reserved value `-128` (*External temperature sensor*). Better Thermostat never writes that value itself: Home Assistant creates the offset entity disabled, so enable it and set it to `-128`. A TRV added after that gets **No Calibration** preselected in setup; for a TRV already in Better Thermostat, choose **No Calibration** in its options. A changed value is reported at once; an unchanged value goes out again with the first reading or 30-minute refresh that comes at least 15 minutes after the last report.

No value is written while the room sensor gives no reading, or when the room sensor belongs to the TRV itself.

---

## TRVs bound to a room sensor over Matter

Some Matter thermostats, such as the Eve Thermo, can be bound to a room temperature sensor (Matter Binding). They then take their measured temperature from that sensor and control the room on it themselves. Home Assistant's Matter integration shows this with the diagnostic binary sensor **Local temperature remote sensing** on the thermostat's device. While it is on, Better Thermostat leaves the control to the thermostat:

- In setup and options, the thermostat accepts only the calibration mode **No Calibration**, and it is preselected. Any other mode would put a second control loop on top of the thermostat's own and is refused. A new thermostat starts on the calibration type **Target Temperature Based**.
- Better Thermostat sends the target temperature unchanged, also for an entry configured before the binding.
- Better Thermostat never writes or resets the thermostat's temperature offset. While remote sensing is on, the Eve Thermo ignores that offset and regulates on the bound sensor's reading unchanged, so correct a wrong room reading on the sensor itself. The offset applies again once the thermostat falls back to its own sensor.

While that binary sensor is unavailable, Better Thermostat still sends the target unchanged and leaves the offset alone; setup and options only insist on No Calibration while it is on. Window and door detection, grouping, presets and the rest of Better Thermostat keep working.

The room temperature sensor is still required in setup. Select the sensor the thermostat is bound to; Better Thermostat then shows the same room temperature the thermostat regulates on.

These thermostats offer no valve control over Matter, so the **Direct Valve Based** calibration type is not available for them.

---

## Shelly BLU TRV (direct valve control & repair warning)

Use Home Assistant's native **Shelly** integration with a compatible Shelly BLU Gateway (e.g. BLU Gateway Gen3):

1. **Disable Shelly's internal automatic temperature control** in the Shelly device settings first. Home Assistant will then replace the read-only valve sensor with a writable **`Valve position` (`number.*`)** entity on the same TRV device (a gateway can serve several TRVs, and the `number` must belong to the same device as the `climate` entity). Wait until that `number` entity is available before setting up Better Thermostat. *(The Shelly TRV Gen1 `SHTRV-01` publishes its `Valve position` number all the time and needs no switch-over; see [Shelly TRV Gen1](#shelly-trv-gen1-shtrv-01-direct-valve-control) below.)*
2. In Better Thermostat (Screen 2), select:
   - **`Calibration type`:** **`Direct Valve Based`**
   - **`Calibration mode`:** One of the **5 valve-computing modes** — **`(AI) Time Based (Default)`**, **`TPI Controller`**, **`(AI) MPC v2 (QP + Kalman, experimental)`**, **`PID Controller`**, or **`MPC Predictive (Beta)`**.
3. **Why you might see the *"Incompatible calibration mode for direct valve control"* repair warning (`invalid_valve_calibration`):**
   - `External Sensor Offset Only`, `Aggressive`, and `No Calibration` do not compute a `0–100 %` valve opening. Setup refuses that combination, and if a stored configuration carries one, Better Thermostat raises a Repair warning, commands **`0 %` (closed)** for safety (blocking `Boost` too), and keeps the entry loaded to retry closing until you open **Configure** and pick one of the 5 valve modes above.
4. **How daily operation differs on an adopted Shelly BLU TRV:**
   - The `0–100 %` valve `number` is the **only** actuator: Better Thermostat sends no setpoints, HVAC modes, or offsets to the BLU TRV, and physical target/mode reports from the BLU TRV do not alter Better Thermostat's room target. Change temperatures and modes on the Better Thermostat entity.
   - Turning Better Thermostat `off` or opening a window/door closes the valve to **`0 %`**.
   - **Total sensor loss (`hold` mode):** Because Shelly's internal thermostat loop is disabled, if *both* your room sensor and the TRV's own temperature reading fail simultaneously, Better Thermostat requests a fixed **`25 %` emergency valve opening** (unless Better Thermostat is `off` or a window/door is open) until a temperature reading returns for 5 minutes ([Degraded mode](/faq/degraded-mode/)).
   - **Unavailable devices and outages:** An unavailable valve `number` does not cause Better Thermostat to fall back to setpoint or HVAC commands; normal write budgets and retry handling apply. Restore the gateway connection or reload the Shelly integration after a firmware update if its entities do not recover.
5. **Switching back to Shelly's built-in temperature control (own thermostat):**
   - First set Better Thermostat to **`off`**, wait until the valve reports **`0 %`**, and stop any other automation that writes the valve. Re-enable automatic temperature control inside Shelly, wait for Home Assistant to refresh the device's entities, and then set **`Calibration type`** in Better Thermostat to **`Target Temperature Based`** (and **`Calibration mode`** to **`No Calibration`** if you want Better Thermostat to pass its target unchanged and write the room temperature to Shelly's **External temperature** `number`; see [Room temperature written to the TRV](#room-temperature-written-to-the-trv)). Never flip Shelly's internal control mode while Better Thermostat is actively driving the valve.

### Shelly TRV Gen1 (`SHTRV-01`): direct valve control

The Gen1 TRV, paired over Wi-Fi with Home Assistant's native **Shelly** integration, publishes a writable **`Valve position`** (`number.*`) entity next to its `climate` entity at all times. Select **`Direct Valve Based`** with one of the 5 valve-computing modes, as for the BLU TRV above.

- Writing a valve position switches the Gen1's own automatic temperature control off. It stays off while Better Thermostat drives the valve, because Better Thermostat then sends the TRV no setpoints or HVAC modes.
- Setting a temperature on the TRV itself, in the Shelly app or through its `climate` entity switches the Gen1's own control back on, and a Shelly schedule can do the same. Better Thermostat notices the valve leaving its commanded position and writes the position again, which switches the Gen1's control off again. Turn off Shelly schedules on a TRV that Better Thermostat drives.
- Steps 3 and 4 of the BLU TRV rules above apply unchanged, including the `25 %` emergency opening on total sensor loss.
- To hand control back to the Gen1, set **`Calibration type`** to **`Target Temperature Based`**. The next setpoint Better Thermostat writes switches the Gen1's own control back on.

---

## ESPHome (direct valve control)

An ESPHome climate entity gets **`Direct Valve Based`** calibration when its device also has a `number` that sets the valve opening. Your ESPHome configuration has to meet these conditions:

- **Name:** the number has an English name containing `valve` and ending in `position`, `opening` or `degree`, for example `Valve position`. A number after it (`Valve position 1`) or `percent` is fine. A name with a word such as `min`, `max`, `limit`, `default` or `closing` counts as a setting and is never written.
- **Unit:** `%` or none. Better Thermostat scales its `0–100 %` onto the `min_value` and `max_value` of the number, where the lowest value is the closed valve.
- **One zone per device:** the device has exactly one climate entity and one such number, disabled entities included. With several of either, Better Thermostat cannot tell which valve belongs to which zone and does not write any of them. It then only sends the target temperature and the mode to the climate entity, which regulates the room only if the node moves the valve itself. Without such a controller the valve keeps its last opening. If `Direct Valve Based` was already selected, the log names the entities. For several zones on one ESP, such as underfloor heating, declare a [sub-device](https://esphome.io/components/esphome/#sub-devices) per zone and assign the climate entity and the valve number of the zone to it. This also keeps the offset numbers of the zones apart.
- **One controller per valve:** the node must not move the valve on its own while Better Thermostat does. Better Thermostat keeps sending the target temperature and the mode to the climate entity, so a `bang_bang` or `pid` climate that drives the same valve would work against it.

Reload Better Thermostat after changing the entities of the node.

---

## RAMSES RF

- Only the Evohome heating-zone `climate` entities provided by the [RAMSES RF](https://github.com/ramses-rf/ramses_cc) are supported. Choose the individual zone (e.g. `climate.controller_42_123456_room`), **not** the system-controller entity.
- Heating setpoints use `ramses_cc.set_zone_mode` with `permanent_override`, so an Evohome schedule change or RAMSES RF defaults do not replace
the requested temperature.
- An explicit **OFF** request uses the zone's configured minimum setpoint.
- The adapter has a hard dependency on zone configuration received from the Evohome controller via RAMSES RF message 000A. Zone configuration may not be available immediately after Home Assistant starts. Until the required configuration is received, the adapter withholds control commands rather than relying on default temperature limits. If the configuration remains unavailable, verify that ramses_cc has received the zone configuration from the controller by reviewing the entity state in
Home Assistant.
- Use `ramses_cc.send_packet` action (should be enabled in integration `Settings` - `Advanced features`) to explicitly request zone configuration from the
controller via [000A packet](https://github.com/ramses-rf/ramses_protocol/wiki/000A:-Zone-Configuration):

   ```yaml
   action: ramses_cc.send_packet
   data:
      device_id: "42:123456"   # replace with your controller ID
      verb: "RQ"
      code: "000A"
      payload: "00"            # replace with the index of the affected zone
   ```
---

## Known limitations

### 1. Better Thermostat can only use entities your integration exposes

Better Thermostat has no Zigbee, Z-Wave, or Bluetooth radio of its own:
- **`Offset Based`** requires a writable `number` or `select` offset entity on the TRV device (on Z-Wave JS, configuration parameters in `°C`, `0.1 °C`, or `0.01 °C`—such as parameter 8 in tenths of a degree on Eurotronic Spirit Z / Aeotec `ZWA021`—are supported once you enable that disabled-by-default entity in Home Assistant and reload Better Thermostat).
- **`Direct Valve Based`** requires a writable valve-opening entity (or dedicated model quirk).
- **`Target Temperature Based`** works on every `climate` TRV that exposes a target temperature or range.
- Better Thermostat cannot force a sleepy battery TRV to wake up faster, and it spaces routine writes at least **30 seconds** apart (**10 minutes** with the HomematicIP option) to protect batteries and radio airtime.

### 2. Frozen sensors require integration availability tracking

Every algorithm trusts your **`Room temperature sensor`**. When that sensor turns `unavailable`/`unknown` (or leaves `-50..60 °C`), Better Thermostat steps down after 2 minutes to `sensor_fallback` when at least one TRV temperature remains usable, or to `hold` (keeping the last state, or a `25 %` emergency valve opening on valve-only direct-valve devices) when both the room sensor and all TRV readings are unavailable ([Degraded mode](/faq/degraded-mode/)). However, if a crashed sensor stops transmitting while its integration keeps showing a frozen `20.4 °C` forever, Home Assistant still marks it available!
- **Fix:** Turn on **Availability** in **Zigbee2MQTT** (and `expire_after` on custom MQTT sensors), and in **ZHA** configure the device **unavailable-after timeout** and verify that availability timeout tracking is enabled.

### 3. One physical TRV belongs to at most one Better Thermostat

Setup prevents assigning the same TRV to two Better Thermostat rooms, because two controllers fighting over one valve breaks calibration. Legacy configurations sharing a TRV raise a [Thermostat in multiple rooms](/faq/shared-trv/) repair warning. Put multiple TRVs of the same room into **one** Better Thermostat entry instead.

### 4. No built-in boiler relay or timetable

Better Thermostat controls room TRVs and an optional AC cooler—not central boiler switches, flow curves, or clock schedules. Pair it with a simple [`hvac_action` boiler automation](/deep-explanations/central-heating-thermostat/) and the bundled **[Weekly Heating Schedule blueprint](/setup/automation-blueprints/)**.

### 5. Humidity is for display and automation triggers only

Attaching a humidity sensor exposes live humidity on the `climate` entity and triggers `humidity_high` / `current_humidity_changed` automations, without shifting target temperatures.

### 6. Weather entities must provide a forecast

When using a `weather.*` entity for [Summer mode](/deep-explanations/summer-mode/), the integration must support Home Assistant weather forecasts. If forecast calls stop answering for more than 3 hours, Better Thermostat fails safe by allowing heating until forecasts return (or use a local **`Outdoor temperature sensor`** instead).

### 7. Fahrenheit systems: rate sensors stay in Kelvin & Celsius TRVs round to whole `°F`

- Diagnostic rate and error sensors (`Temperature Slope`, `Learned heating rate`, `Learned cooling rate`, `MPC Gain`, `MPC Loss`, `MPC v2 Disturbance` in `K/min`, and `PID Error` in `K`) always report temperature *differences* in **Kelvin** (`1 K = 1.8 °F`) ([Entities & attributes](/setup/entities/)).
- Most Zigbee TRVs work natively in `0.5 °C` (`0.9 °F`) steps and round Fahrenheit states in Home Assistant to whole degrees (`70 °F`, `71 °F`). To prevent endless reconciliation retries when `71.5 °F` echoes back as `71 °F` or `72 °F`, Better Thermostat keeps your room target at `71.5 °F` while rounding outbound commands onto the device's whole-degree `°F` grid.

### 8. Learning algorithms improve over days, not minutes

`(AI) Time Based` learns across complete heating and cooling cycles, and `(AI) MPC v2` settles its disturbance estimate within hours. `PID Controller` and `MPC Predictive` are in Beta (`MPC Predictive` causes higher valve wear and can over-react in multi-TRV rooms), and `(AI) MPC v2` is experimental for direct-valve TRVs ([Calibration types & algorithms](/calibration_algorithms/)).
