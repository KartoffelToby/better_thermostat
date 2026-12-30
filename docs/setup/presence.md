---
title: Presence
description: How Better Thermostat lowers a room while nobody is there, what brings the setting back, and how it learns when to warm the room up again.
---

Tell a thermostat who lives in the room, and it holds the **Away** preset while nobody is there. When somebody comes back, the preset or the target you had before is back as well. If you like, the thermostat also learns when you usually return and has the room warm by then.

Without a presence source nothing changes: the thermostat has no presence entities and behaves as before.

## Choosing the sources

Open **Settings → Devices & Services → Better Thermostat → Configure**. The easy setup offers the same two fields under **Optional sensors**, with the default delays.

| Field | Takes | Somebody is there while it is |
| --- | --- | --- |
| **Persons** | `person`, `device_tracker`, `input_boolean` | `home`, or `on` for an `input_boolean` |
| **Presence sensors** | `binary_sensor`, for example motion or presence sensors of this room | `on` |

Both fields take several entities, and one of them is enough. Any zone other than home counts as gone. Saving a source enables the Away preset; set its temperature with the `Away` number on the device page (see [Presets](/setup/presets/#changing-a-preset-temperature)).

**A guest switch.** Create a toggle helper (`input_boolean`) and add it to the persons. While it is on, the house counts as occupied, whoever has left.

**A source that fails cools no room.** Before an absence, a source that is `unknown` or `unavailable` counts as there. The delay starts anew once it answers again. During an absence it keeps its last answer, so a tracker that drops out does not heat an empty house either.

## When a room counts as away

A room is away while no presence sensor detects anybody, and one of these is true:

- All persons have been gone for the person delay, 10 minutes by default. The form calls it *Delay before the room counts as away once everybody has left*. If the room has presence sensors as well, the room delay must also have passed since the last detection.
- The room has been empty for the room delay, 30 minutes by default. The form calls it *Delay before an empty room counts as away*. The time counts from the last detection or the last return of a person, whichever came later.

A person who returns ends the absence at once, and so does a detection.

With **persons only**, the room follows the home. With **presence sensors only**, it follows the room itself. With **both** fields:

- A room nobody uses is lowered, also while somebody is at home.
- Whoever comes home finds the room warming up for at least the room delay, before a sensor has seen them.
- A guest in the room keeps it warm while all persons are gone. An ordinary motion sensor clears between two movements, and the room delay bridges that.

## What wins over what

While the room is away, the thermostat shows the preset Away. It holds the lower one of the Away temperature and the target the room returns to, so an absence never heats more than before. With a cooler, the higher one of the two cooling targets applies.

| Meanwhile | What happens |
| --- | --- |
| An automation, a schedule or a script an automation started selects a preset or a target | The room stays lowered. It returns to that setting. |
| An automation selects Away or Boost | Nothing. |
| You select a preset or a target, from a dashboard or the Home Assistant app | It applies at once and stays until the presence changes next. The return leaves it alone, and automations change nothing meanwhile. |
| You turn a TRV | The same as a target you select. |
| Somebody changes the mode | It applies, as at any other time. The absence never switches the heating on or off. |
| A window opens, valve maintenance runs, the devices are released | These keep their precedence. The preset changes, and the TRVs hear of it once that is over. |

Better Thermostat tells you from an automation by the user Home Assistant names with a call. Some integrations name none, for example the HomeKit Bridge. What you set through them waits for the return, like the setting of an automation.

The opposite holds for a scheduler outside of Home Assistant, for example Node-RED or AppDaemon. If it connects with an access token, its calls count as calls of the user the token belongs to. Its presets and targets then apply at once and stay until the return, so it heats the empty house. Let an automation in Home Assistant select the preset instead: the scheduler can turn a helper on and off, and the automation reacts to the helper.

The attribute `actor` of [Last target change](/setup/entities/#why-the-target-changed) shows who Home Assistant named.

Two presets behave differently on the return:

- **Away you selected yourself at home** stays. It was your choice, not the thermostat's.
- **Boost** does not come back. The room returns to the setting before the boost.

A Boost you select while the room is away still [ends by itself](/setup/presets/#how-long-a-boost-lasts). If nobody has come back by then, the room is lowered again. If somebody has, it gets the setting it returns to: the one from before the absence, or what a schedule has selected since.

An absence survives a restart of Home Assistant, together with the setting the room returns to. If somebody came back while Home Assistant was down, the room gets its setting back during the startup.

## Warming up before you are back

A room that is 2 °C too cold can need several hours. Turn on the switch **Learn return times** on the device page, and the thermostat starts in time.

**What it learns from.** Each absence of 1 to 24 hours is one example: its weekday, the time it began and its length. The expected return is the middle one of the return times of comparable absences. Comparable are the ones on the same weekday that began within 2 hours of the current one. The clock counts across midnight: an absence that began on Wednesday at 00:10 belongs to a Tuesday evening at 23:45.

- It needs 3 of them, which is 3 weeks for a weekly habit.
- With fewer it compares with all days from Monday to Friday, or with Saturday and Sunday, and needs 5.
- If the return times lie far apart, it expects nobody. The limit is 90 minutes for the middle half of them.
- After 24 hours of absence it expects nobody. A holiday warms up an empty house at most once.
- An absence is no example if nobody saw when it ended, because Home Assistant was down or the source did not answer.

**When it starts.** The thermostat divides the missing degrees by the heating power it has learned for the room. It starts that long before the expected return, but at most 4 hours. The sensor **Presence** then shows *Warming up*, and the setting the room returns to applies. A schedule that changes it meanwhile applies at once.

**If nobody comes.** 60 minutes after the expected return the room goes back to Away. The same absence is not warmed up a second time.

The room does not warm up while its mode is off, while a setting you selected holds, or without a reading of the room temperature sensor.

## What is stored

Until you turn **Learn return times** on, no history of absences is recorded.

The examples are kept in Better Thermostat's own file in Home Assistant's storage, at most 200 of them. Those older than 8 weeks are removed while somebody is there. During an absence nothing is removed, so an example can outlive the 8 weeks until somebody is back. The same file holds the times of the absence that is running, so that it survives a restart. Better Thermostat sends none of it anywhere. No attribute and no log line contains an example.

**Check a diagnostics download before you attach it to a public issue.** Of the examples it contains only their number, and the persons you chose are removed from its list of settings. But it shows what the thermostat did lately, as it does without this feature: the latest changes of the preset and the target, the latest decisions and the latest writes to the TRVs, each with its time. An Away in there says that nobody was in the room, and when. These times are needed to find a fault, so they stay in the file.

Home Assistant itself records the state of the sensors **Presence** and **Expected return**, like that of any other entity. Exclude them from the [recorder](https://www.home-assistant.io/integrations/recorder/) if you do not want that history.

Turning the switch off stops the recording and the warm-up. It deletes no example: those already recorded are removed as described above, once they are older than 8 weeks and somebody is there. Deleting the thermostat in Home Assistant deletes them at once.

## Using it in automations

The sensor **Presence** is `present`, `away` or `preheating`. The sensor **Expected return** holds a time during an absence, and is `unknown` without an expectation. It exists while learning is off as well, so an automation keeps its entity.

This one tells you when a room starts to warm up:

```yaml
alias: Living room warms up
triggers:
  - trigger: state
    entity_id: sensor.living_room_presence
    to: preheating
actions:
  - action: notify.notify
    data:
      message: >-
        The living room is warming up for
        {{ states('sensor.living_room_expected_return') | as_datetime | as_local }}.
```

## Presence here or in a blueprint

The [Away preset when nobody is home](/setup/automation-blueprints/#6--away-preset-when-nobody-is-home) blueprint does a part of this from the outside. Use the setting described here if one of these matters to you:

- A schedule is not to heat an empty house.
- The room is to return to the setting it had, or to the slot of the moment.
- The room is to be warm when you return.

Use the blueprint if you want one automation for many thermostats, a notification when the house empties, or a fixed preset on arrival.

Both can run at the same time, and neither leaves a room in Away once somebody is back. But which setting an arrival brings back is then open. Usually the thermostat is faster and restores the earlier setting, and the blueprint finds the room no longer in Away and skips it. While the thermostat still waits for a TRV, the blueprint can be first, and its preset applies. For a fixed preset on arrival, use the blueprint alone and choose no presence source for that thermostat.
