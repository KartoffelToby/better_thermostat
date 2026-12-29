import { expect, test } from "bun:test";
import { loadDevices } from "../src/devices/load";
import { deviceFileSchema, type DeviceTest, type Withdrawal } from "../src/devices/schema";
import { deviceEntries } from "../src/devices/status";
import { deviceFile } from "./device-file";
import { passedTest, tado, withdrawal } from "./made-up";

const both = { ...tado, integrations: ["tado", "matter"] };
const entriesOf = (records: object) => deviceEntries(loadDevices(deviceFile([{ ...both, ...records }])));

const offsetInJanuary = passedTest({ calibration_type: "local_calibration_based", date: "2027-01-05" });
const offsetLater = passedTest({ calibration_type: "local_calibration_based", date: "2027-01-20", firmware: "92.2" });
const setpoint = passedTest({ calibration_type: "target_temp_based", date: "2027-01-10" });

test("each integration of a device is an entry of its own", () => {
  expect(entriesOf({}).map(({ integration, status }) => [integration, status])).toEqual([
    ["tado", "built_in_support"],
    ["matter", "built_in_support"],
  ]);
});

test("a working entry holds the latest test of each calibration type, the newest first", () => {
  expect(entriesOf({ tests: [offsetInJanuary, setpoint, offsetLater] })[0]).toMatchObject({
    status: "works_with",
    tests: [offsetLater, setpoint],
  });
});

test("a test from before a withdrawal no longer counts", () => {
  const afterwards = passedTest({ calibration_type: "target_temp_based", date: "2027-03-01" });
  const records = { tests: [offsetLater, setpoint, afterwards], withdrawals: [withdrawal({ date: "2027-02-10" })] };
  expect(entriesOf(records)[0]).toMatchObject({ status: "works_with", tests: [afterwards] });
});

test("a withdrawn entry holds its latest withdrawal", () => {
  const earlier = withdrawal({ date: "2027-02-10" });
  const latest = withdrawal({ date: "2027-04-01", firmware: "94.0" });
  const records = { tests: [offsetLater], withdrawals: [latest, earlier] };
  expect(entriesOf(records)[0]).toMatchObject({ status: "withdrawn", withdrawal: latest });
});

function orders<T>(records: T[]): T[][] {
  if (records.length < 2) return [records];
  return records.flatMap((first, at) =>
    orders([...records.slice(0, at), ...records.slice(at + 1)]).map((rest) => [first, ...rest]),
  );
}

const subsets = <T>(records: T[]): T[][] =>
  records.reduce<T[][]>((sets, record) => [...sets, ...sets.map((set) => [...set, record])], [[]]);

function outcome(tests: DeviceTest[], withdrawals: Withdrawal[]): string {
  const result = deviceFileSchema.safeParse({ devices: [{ ...both, tests, withdrawals }] });
  if (!result.success) return "refused";
  return JSON.stringify(deviceEntries(result.data.devices).map(({ device, ...entry }) => entry));
}

test("the order of the records in the file changes no entry and no status", () => {
  const tests = [
    offsetInJanuary,
    setpoint,
    offsetLater,
    passedTest({ calibration_type: "direct_valve_based", date: "2027-02-10" }),
    passedTest({ integration: "matter", date: "2027-02-10" }),
  ];
  const withdrawals = [withdrawal({ date: "2027-01-10" }), withdrawal({ date: "2027-02-10" })];
  const seen = new Set<string>();
  for (const someTests of subsets(tests)) {
    for (const someWithdrawals of subsets(withdrawals)) {
      const found = new Set(
        orders(someTests).flatMap((t) => orders(someWithdrawals).map((w) => outcome(t, w))),
      );
      expect(found.size).toBe(1);
      for (const one of found) seen.add(one === "refused" ? one : JSON.parse(one)[0].status);
    }
  }
  expect([...seen].sort()).toEqual(["built_in_support", "refused", "withdrawn", "works_with"]);
});

test.each([
  [
    "a record under an integration the device does not list",
    { tests: [passedTest({ integration: "zha" })] },
    /Acme Cloud Head: tests: 0: integration: .*ZHA.*integrations/,
  ],
  [
    "a withdrawal under an integration without a test",
    { tests: [passedTest()], withdrawals: [withdrawal({ integration: "matter" })] },
    /Acme Cloud Head: withdrawals: 0: .*no test.*Matter/,
  ],
  [
    "a withdrawal dated before the first test",
    { tests: [passedTest({ date: "2027-01-05" })], withdrawals: [withdrawal({ date: "2027-01-04" })] },
    /Acme Cloud Head: withdrawals: 0: .*no test/,
  ],
  [
    "two tests of one calibration type on one date",
    { tests: [passedTest(), passedTest({ firmware: "92.2" })] },
    /Acme Cloud Head: tests: 1: .*same date/,
  ],
  [
    "two withdrawals on one date",
    { tests: [passedTest()], withdrawals: [withdrawal(), withdrawal({ reason: "Another." })] },
    /Acme Cloud Head: withdrawals: 1: .*same date/,
  ],
  ["a date that does not exist", { tests: [passedTest({ date: "2027-02-30" })] }, /tests: 0: date/],
  [
    "a calibration type Better Thermostat does not store",
    { tests: [{ ...passedTest(), calibration_type: "offset" }] },
    /tests: 0: calibration_type/,
  ],
])("the data file is refused for %s", (_, records, message) => {
  expect(() => entriesOf(records)).toThrow(message);
});
