---
title: Presets
description: What each Better Thermostat preset does, what it defaults to and how to change it.
---

A preset is a named target temperature. Switching from `none` into a preset applies that preset's temperature and remembers the target you had; switching back to `none` puts that target back. No preset carries a schedule. The thermostat itself selects one preset only: Away, while nobody is there, once you have told it [who lives in the room](/setup/presence/).

Two presets do more than carry a temperature:

- **Sleep** keeps the valve still, see [Sleep keeps the valve still](#sleep-keeps-the-valve-still).
- **Boost** can end by itself, see [How long a boost lasts](#how-long-a-boost-lasts). On some TRVs it also opens the valve further, see [Boost drives the valve differently](#boost-drives-the-valve-differently).

## The shipped defaults

| Preset | Default |
| --- | --- |
| Away | 16 °C |
| Sleep | 18 °C |
| Eco | 19 °C |
| Home | 20 °C |
| Comfort | 21 °C |
| Activity | 22 °C |
| Boost | 24 °C |

These are starting values, not fixed meanings. Set Away to 12 °C and Away becomes a 12 °C preset, as long as 12 °C is inside the thermostat's own range.

## Choosing which presets appear

Presets are opt-in per thermostat. Open **Settings → Devices & Services → Better Thermostat → Configure** and tick the ones you want under **Enabled Presets**. A new configuration starts with Eco alone. Choosing persons or presence sensors enables Away as well.

Home Assistant validates the preset name before Better Thermostat sees it, so calling `climate.set_preset_mode` with a preset you have not enabled fails with `Preset mode <name> is not valid` and leaves the thermostat untouched.

## Changing a preset temperature

Every enabled preset gets its own number entity in the *Configuration* section of the Better Thermostat device, named after the preset: an enabled Eco preset gives you an `Eco` number, typically `number.<your_thermostat>_eco`. Write to it and the preset applies that temperature from then on. Writing it while its preset is already active retargets the thermostat straight away.

While an absence holds the room in Away, the target is the lower one of the Away temperature and the target the room returns to; see [What wins over what](/setup/presence/#what-wins-over-what).

The value survives a restart. Home Assistant refuses a write outside the thermostat's own minimum and maximum, and activating a preset clamps the target into that range, so a preset can never ask for a temperature the device cannot reach.

With a cooler configured, each preset has two numbers instead of one: `<Preset> Min` carries the heating target and `<Preset> Max` the cooling target.

## Saving and restoring

The save happens on the way *into* a preset, and only from `none`:

- From `none` into any preset, the current target is stored and the preset temperature applied.
- Between two presets, nothing is stored again, so the value kept is still the target you had before the first preset.
- Back to `none`, the stored target is restored and forgotten.
- A manual target change while a preset is active leaves the preset for `none` and forgets the stored target, so the value you just set is the one that stays. With a cooler, a manual cooling target that differs from the preset's `Max` value does the same.

The stored value is published as the `preset_temperature` state attribute and read back at startup, so a restart in the middle of an away period does not lose your normal target.

If the preset that was active is no longer enabled when the thermostat starts, for example because you removed it from the presets in the options, the thermostat comes back on `none` with the stored target, as if you had switched back to `none` yourself. A restart outside a preset keeps no stored target.

## Sleep keeps the valve still

A radiator thermostat makes noise when its motor turns. While Sleep is active, Better Thermostat therefore sets the valve once and then leaves it alone. It sets the valve again only when the room has drifted too far from the Sleep temperature, and at most once an hour.

The number **Sleep valve tolerance** in the *Configuration* section of the device says how far is too far. It starts at 1 °C, for thermostats you already had as well. With a Sleep temperature of 18 °C the valve then rests while the room is between 17 °C and 19 °C.

| Sleep valve tolerance | What Sleep does |
| --- | --- |
| `0` | The valve is controlled as in every other preset: closest to the temperature, most movement. |
| `0.5` to `3` °C | The valve rests until the room is further than this from its target. A higher value means fewer movements and a room that can drift further. |

The number moves in steps of 0.5 °C (0.9 °F). An action can send a value between `0` and the first step; it then counts as that step. In simulated nights a tolerance of 0.1 °C moved the valve 1.3 to 3.4 times as often as 0.5 °C and kept the room at most 0.2 °C closer to its target. If the valve still moves too often for you, set the number higher.

If the room is warmer than that when Sleep starts, the valve closes and stays closed until the room is too cold.

A correction only ever leads back: a room that got too cold can open the valve further, a room that got too warm can close it. A radiator reacts slowly, so the room can go a little past the tolerance before a correction shows.

These things still move the valve during Sleep:

- **You change the target**, by a new Sleep temperature or at the TRV.
- **A window or door opens.** The TRVs switch off, and once it is closed they get a new setting.
- **The outdoor temperature** switches the heating off or on.
- **The room sensor fails.** The TRVs' own sensors take over, and the valve is controlled as in any other preset until the sensor is back.
- **Home Assistant restarts.** The first control cycle sets the valve anew.

**Valve maintenance waits.** A run that falls due during Sleep is put off until Sleep is over, also while the heating is off. After 24 hours it runs anyway, so a room that always sleeps still exercises its valves. The action [`better_thermostat.run_valve_maintenance`](/setup/actions-and-conditions/#better_thermostatrun_valve_maintenance) runs at once.

**The shown action stays with the valve.** `hvac_action` reads *heating* while a valve of the room rests open and *idle* while all of them rest closed, also when the room passes its target. A boiler that follows it runs while a valve lets heat in, and is not asked for heat behind closed valves. In a room that also has a TRV that does not rest, for example one with *No Calibration*, closed valves leave the action to the room temperature, as outside Sleep.

How still the motor gets depends on the calibration type:

- **Direct Valve Based:** Better Thermostat holds the opening, and the motor stands still. This needs a calibration mode that writes the valve; under `Aggressive` and `External Sensor Offset Only` the next point applies.
- **Target Temperature Based** and **Offset Based:** The TRV drives its motor itself. Better Thermostat stops sending it new values, which removes most of the movement. A valve that is to stay closed gets a setpoint at the lower end of the tolerance or below, so it opens early only when the TRV reads colder than the room. While the valve is open, the TRV can still adjust it on its own.
- **No Calibration:** The TRV regulates alone, so nothing changes.

**With MPC v2, Sleep learns from past nights.** In the calibration mode `(AI) MPC v2 (QP + Kalman, experimental)` Better Thermostat remembers how far from its target the room ended up while the valve rested, and opens the valve a little more or less the next time. Each night corrects half of what was still off, so an odd night is soon forgotten.

- **What counts:** the time from the start of Sleep until something interrupts it, such as an open window, a restart or a correction. It has to be at least two hours, and no more than the first eight are looked at, because after that the sun may warm the room. So you can air the room before bed and in the morning.
- **What does not count:** a night in which the room sensor failed or no heat arrived.
- **When it cannot help:** when Sleep starts in a room that is much too warm. The valve is closed first and has to open later anyway.
- **One Sleep temperature, one memory:** the nights are remembered per target temperature, in steps of 0.5 °C. After a change of the Sleep temperature Better Thermostat learns anew, and the old memory is used again when you go back.

The diagnostic sensor [**MPC v2 Sleep Correction**](/setup/entities/#mpc-v2) shows what was learned. The action [`better_thermostat.reset_sleep_learnings`](/setup/actions-and-conditions/#better_thermostatreset_sleep_learnings) forgets it, for example after you replaced the radiator.

The binary sensor **Valve at rest** shows whether the valve is resting at the moment. Its attribute `set_at` holds the time of the last setting.

## How long a boost lasts

The number **Boost duration** in the *Configuration* section of the device sets how long a boost lasts, in minutes. It exists while the Boost preset is enabled. With a duration set, a boost ends at whichever of these comes first:

- **The time is up.** The duration counts from the moment you select Boost.
- **The room is warm.** The room temperature has reached the boost temperature. The room must have been colder than that at some point during the boost. If you select Boost in a room that is already warm enough, the boost therefore runs for its full time instead of ending at once.

Two things affect when the room counts as warm:

- **Target Offset counts.** With an offset of 2 °C and a boost temperature of 24 °C, the thermostat heats the room to 26 °C, and the boost ends at 26 °C.
- **Only your room temperature sensor counts.** While it has no reading, the boost ends when its time is up. If the sensor was away for less than about two minutes, its readings count again at once. After a longer outage, Better Thermostat first waits until the sensor has delivered readings for about five minutes without another gap.

The thermostat then returns to the preset that was active before the boost. If there was none, it returns to the target you had set yourself. With 60 minutes, a boost over Eco puts the room back on Eco after an hour at the latest. A boost you select while [nobody is there](/setup/presence/) ends in the lowered room, or in the setting from before the absence if somebody has come back meanwhile.

| Boost duration | What a boost does |
| --- | --- |
| `0` | Lasts until you end it, however warm the room gets. |
| `5` to `1440` | Ends by itself, after a day at the latest. |

A thermostat you set up now starts with 120 minutes. A thermostat that existed before this setting was added stays at `0`, so its boosts last until you end them. Set the number to change that.

While a boost runs:

- **Select Boost again** to start the time anew. The preset it returns to stays the same.
- **Change the number** to shorten or extend the running boost. The new duration also counts from the start of the boost, so a duration that has already passed ends it within a minute.
- **Select another preset, set a target or turn the TRV** to end the boost yourself. What you chose then stays, and the thermostat does not go back to the earlier preset later. A target equal to the boost temperature is the exception: it changes nothing, so the boost goes on and ends by itself as before.

The time keeps running while a window is open, while the heating is off and over a restart of Home Assistant. If you switch the heating off during a boost, it stays off when the boost ends.

The thermostat's `boost_ends_at` attribute holds the time at which the running boost ends at the latest. When a boost has ended by itself, the logbook says *Boost ended*, and so do the sensors **Last target change** and **Last mode change**. See [Entities](/setup/entities/#boost-duration).

## Boost drives the valve differently

Boost has a [duration](#how-long-a-boost-lasts), and it also changes how the valve is driven, but only where Better Thermostat can drive it directly: with calibration type *Direct Valve Based* and a calibration mode that writes the valve, Boost holds the valve at its *Valve Max Opening* (100 % unless you have capped that TRV) for as long as the room is below target, rather than modulating towards it. Under a mode that only sends setpoints (`Aggressive`, `External Sensor Offset Only`, `No Calibration`), Boost sends the TRV its maximum setpoint and leaves the valve alone. On the other calibration types Boost is its temperature and nothing more.

## Coming from the old save and restore actions

The three Better Thermostat actions that set and restored a temporary target were removed in 1.8.0, and the mechanism above replaces them. [Schedule and night mode](/deep-explanations/schedule-and-night-mode/) lists each retired action next to what to call instead.
