---
title: Debugging
description: Download diagnostics, enable debug logs, and verify Better Thermostat behavior.
---

## Download diagnostics

For bug reports, the diagnostics download is the most useful artifact;
attach it before reaching for debug logs. Look through it first: it shows when
the thermostat changed its preset and target, and with [presence
sources](/setup/presence/#what-is-stored) that tells when nobody was home.

Go to **Settings → Devices & services → Better Thermostat**, open the
three-dot menu of the entry, and choose **Download diagnostics**. The
file contains:

- the configuration of the entry, the state and configuration of every
  TRV that has a state in Home Assistant, and the state of the room
  temperature sensor and the window sensor; a configured TRV without a
  state is left out entirely, its configuration included,
- the **flight recorder**: the last control decisions, each as the
  observation, the controller state, and the resulting intent. It shows
  *why* Better Thermostat did what it did, which a log line usually
  cannot (see [Internals: Observability](/internals/observability-and-testing/)
  for how it works),
- up to 20 changes of the target and of the mode since Home Assistant
  started or the entry was reloaded, each with its cause and who stood
  behind it, and the state of every TRV as the
  **TRV status** sensor shows it; see
  [Entities](/setup/entities/#why-the-target-changed),
- the **write log** of every TRV: up to 100 entries per channel (setpoint,
  mode, offset, valve, external temperature) saying what was sent, how it
  ended and when the TRV confirmed it (not for the external temperature), plus the writes and attempts of the
  last seven days on which the channel was written. It survives a restart,
  so download the diagnostics soon after a problem and you do not need to
  have had debug logs running; see
  [Internals: Observability](/internals/observability-and-testing/#the-write-log).

## Enable debug logging via configuration.yaml

```yaml
logger:
  default: warning
  logs:
    custom_components.better_thermostat: debug
```

Restart Home Assistant after editing `configuration.yaml`.

## Enable debug logging without restart

Use the Home Assistant action `logger.set_level`:

```yaml
action: logger.set_level
data:
  custom_components.better_thermostat: debug
```

Open **Developer tools → Actions** directly:

<a href="https://my.home-assistant.io/redirect/developer_services/" target="_blank"><img src="https://my.home-assistant.io/badges/developer_services.svg" alt="Open Developer tools → Actions" /></a>

## What to check first

- External sensor updates are fresh and stable.
- Window sensor states are correct.
- The right algorithm is selected for the room.
- TRV supports the chosen calibration type.
