---
title: Test your thermostat
description: How to run a device test of seven days with Better Thermostat and hand in the result, so that your thermostat can get onto the list of devices that work with it.
---

A device test is seven days of normal operation of one thermostat under one Home Assistant integration. Its result is judged from the diagnostics download of Better Thermostat. When it passes, your thermostat can be listed under [Works with Better Thermostat](/working-devices/works-with/). The maintainer decides.

The limits a device is held against are not listed here: see the script, [`judge_device_test.py`](https://github.com/KartoffelToby/better_thermostat/blob/master/scripts/judge_device_test.py).

:::caution[The result is public]
You hand in the diagnostics download in a public issue on GitHub. The download shows entity and room names and the times of target changes and of preset changes such as Away, so it tells when somebody was at home. It also shows your time zone and the custom integrations you have installed. Look into the file before you add it to the form, and do not add it if you do not want to publish it.
:::

## The steps

Day one is the day you start.

1. **Run Better Thermostat 2.1.0 or newer.** Older versions keep no write log, the record of what the thermostat was sent and what it confirmed. Without it there is nothing to judge.
2. **Choose one calibration type** and keep it. When you change the calibration type during the test, start the seven days again.
3. **Use the room as usual for seven days.**
4. **On day four, five or six, take the thermostat off the network for at least 10 minutes.** Half an hour is enough. Take the battery out, or carry the thermostat out of reach of its hub. Write down both times, when it left and when it was back.
5. **When it is back, change the target temperature once**, to a value it did not have before. Zigbee2MQTT passes on no report of an unchanged value, so without a new one the recovery cannot be judged.
6. **On day eight or nine, choose Download diagnostics.** You find it under **Settings → Devices & services → Better Thermostat**, in the three-dot menu of the room. See [Debugging](/faq/debugging/#download-diagnostics) for what the file contains.
7. **Hand it in with the [device test form](https://github.com/KartoffelToby/better_thermostat/issues/new?template=device_test.yml).** You need a GitHub account.

### About the disconnection

- Choose a day without frost. While it is gone, the thermostat does not follow Better Thermostat.
- Do not use the first or the last day: the write log keeps only the seven latest days with a write of each channel, so the first day can drop out before you make the download, and after a disconnection on the last day no confirmed write may follow.
- Under `Offset Based` a new target alone sends no new offset. Use the room for at least one more day before you make the download.
- Some thermostats run their adaptation again after the battery was out. Let it finish.

## Where to read the firmware

Read it in the system that talks to the thermostat, and type it into the form as it is shown there. Home Assistant shows the version of Zigbee2MQTT instead of the firmware for some thermostats.

### Zigbee2MQTT

Open the thermostat in the Zigbee2MQTT web interface and go to the tab **About**. Take the **Firmware ID**. When the tab has none, take the **Firmware version**. When it has neither, write `unknown`.

### ZHA

Open the device page of the thermostat under **Settings → Devices & services**. The card with the device information shows it as **Firmware** or **Version**.

### Matter

Open the device page of the thermostat under **Settings → Devices & services**. The card with the device information shows it as **Firmware** or **Version**.

### Shelly

- **Shelly BLU TRV:** in the web interface of its gateway, go to **Settings → Component settings**, open the thermostat and then **Firmware**. In the Shelly app it is under **Device settings → Firmware version**.
- **Shelly TRV (first generation):** in its web interface, go to **Settings → Firmware update**.

### Other integrations

The device page of the thermostat in Home Assistant shows what the integration reports.

## What happens next

The maintainer judges the download with the script and answers in the issue. A test that fails names the check that failed, so you can remove the cause and test again.
