import { expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { loadDevices } from "../src/devices/load";
import { siteFrom } from "./site";

// `scripts/judge_device_test.py` prints the record in this file, and
// `tests/unit/test_judge_device_test_output.py` holds the two equal.
const printedRecord = join(import.meta.dir, "fixtures", "printed-record.yaml");

test("the record the device test script prints is read unchanged, whatever the tester typed in as firmware", () => {
  const [device, ...others] = loadDevices(printedRecord);
  expect(others).toEqual([]);
  expect(device?.tests).toEqual([
    {
      integration: "mqtt",
      calibration_type: "target_temp_based",
      firmware: `9"2.1\\ # '- x: {y}' &a *b !!c %d größer 😀`,
      date: "2026-12-12",
      better_thermostat_version: "2.1.0-dev",
      home_assistant_version: "2026.12.3",
      measured: {
        recorded_days: 8,
        confirmed_writes_percent: 93.7,
        failed_writes_percent: 1.4,
        writes_per_day: 12,
        confirmed_after_disconnection: true,
        trv_status: "ok",
      },
      issue: "https://github.com/KartoffelToby/better_thermostat/issues/1234",
    },
  ]);
});

test("a printed record without the link to its issue is refused", () => {
  const text = readFileSync(printedRecord, "utf-8").replace(
    /issue: ".*"/,
    'issue: "[[PLACEHOLDER: link to the issue with the download]]"',
  );
  const { directory } = siteFrom({ "/devices.yaml": text });
  expect(() => loadDevices(join(directory, "devices.yaml"))).toThrow(/tests: 0: issue: .*an issue of this repository/);
});
