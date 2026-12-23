---
title: Hybrid calibration
description: What Hybrid calibration does, and what the repair means when the target range cannot hold the remaining difference.
slug: faq/hybrid-calibration
---

Hybrid calibration writes the TRV's local temperature offset up to the limit
of the range the TRV accepts, so the temperature on the TRV stays as close
to the room temperature as the hardware allows. Any difference past that
limit is applied by shifting the target temperature sent to the TRV. The
shift is only the part of the correction the offset range did not hold, so
the offset is not counted twice.

A TRV with no working calibration offset uses target-temperature calibration
instead.

## When the repair is raised

Better Thermostat raises **hybrid calibration cannot close the temperature
gap** when, for an hour, the offset is already at its limit and the target
temperature that would finish the correction lies outside the target
temperatures the TRV accepts. The offset and the target together still
leave part of the gap between the room and the TRV's own reading
uncorrected.

While the target shift fits inside the TRV's target range, Hybrid does not
raise the calibration-offset-at-limit repair. Holding the offset at the
limit is how Hybrid uses the range.

## How to fix it

The TRV's target range is narrower than the remaining difference. The issue
clears on its own once the combined correction fits inside that range again,
for example after the radiator cools and the offset alone can cover the
gap. A restart of Home Assistant or a reload of the thermostat clears it
too; it comes back an hour later if the shift is still past the range.
