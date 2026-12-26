---
title: Presets
description: What each Better Thermostat preset does, what it defaults to and how to change it.
---

A preset is a named target temperature. Switching from `none` into a preset applies that preset's temperature and remembers the target you had; switching back to `none` puts that target back. No preset carries a schedule, so `sleep` and `eco` differ only in the number attached to them. The thermostat itself selects one preset only: Away, while nobody is there, once you have told it [who lives in the room](/setup/presence/). Boost is the one preset that does more than carry a temperature. It can end by itself, see [How long a boost lasts](#how-long-a-boost-lasts), and on some TRVs it also opens the valve further, see [Boost is the one exception](#boost-is-the-one-exception).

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

## Boost is the one exception

Every other preset is only a temperature. Boost has a [duration](#how-long-a-boost-lasts), and it also changes how the valve is driven, but only where Better Thermostat can drive it directly: with calibration type *Direct Valve Based* and a calibration mode that writes the valve, Boost holds the valve at its *Valve Max Opening* (100 % unless you have capped that TRV) for as long as the room is below target, rather than modulating towards it. Under a mode that only sends setpoints (`Aggressive`, `External Sensor Offset Only`, `No Calibration`), Boost sends the TRV its maximum setpoint and leaves the valve alone. On the other calibration types Boost is its temperature and nothing more.

## Coming from the old save and restore actions

The three Better Thermostat actions that set and restored a temporary target were removed in 1.8.0, and the mechanism above replaces them. [Schedule and night mode](/deep-explanations/schedule-and-night-mode/) lists each retired action next to what to call instead.
