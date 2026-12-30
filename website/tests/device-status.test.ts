import { expect, test } from "bun:test";
import { loadDevices } from "../src/devices/load";
import { deviceStatus } from "../src/devices/status";
import { deviceFile } from "./device-file";
import { passedTest, tado, withdrawal } from "./made-up";

const both = { ...tado, integrations: ["tado", "matter"] };

function statusOf(records: object, integration: "tado" | "matter" = "tado") {
  const [device] = loadDevices(deviceFile([{ ...both, ...records }]));
  if (!device) throw new Error("The data file holds no device.");
  return deviceStatus(device, integration);
}

test("an entry without a record has built-in support", () => {
  expect(statusOf({})).toBe("built_in_support");
});

test("a passed test makes the entry work with Better Thermostat, under its integration only", () => {
  const records = { tests: [passedTest()] };
  expect(statusOf(records)).toBe("works_with");
  expect(statusOf(records, "matter")).toBe("built_in_support");
});

test("a withdrawal after the last test takes the status away, under its integration only", () => {
  const records = {
    tests: [passedTest({ date: "2027-01-05" }), passedTest({ integration: "matter", date: "2027-01-05" })],
    withdrawals: [withdrawal({ date: "2027-02-10" })],
  };
  expect(statusOf(records)).toBe("withdrawn");
  expect(statusOf(records, "matter")).toBe("works_with");
});

test("a test passed after a withdrawal gives the status back", () => {
  const records = {
    tests: [passedTest({ date: "2027-01-05" }), passedTest({ date: "2027-03-01" })],
    withdrawals: [withdrawal({ date: "2027-02-10" })],
  };
  expect(statusOf(records)).toBe("works_with");
});

test("a test and a withdrawal of the same date leave the entry withdrawn", () => {
  const records = {
    tests: [passedTest({ date: "2027-02-10" })],
    withdrawals: [withdrawal({ date: "2027-02-10" })],
  };
  expect(statusOf(records)).toBe("withdrawn");
});
