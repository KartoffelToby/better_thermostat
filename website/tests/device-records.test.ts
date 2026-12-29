import { expect, test } from "bun:test";
import { loadDevices } from "../src/devices/load";
import { deviceFile } from "./device-file";
import { passedTest, tado, withdrawal } from "./made-up";

const load = (device: object) => loadDevices(deviceFile([device]));

test("a tested model that no quirk handles is read with its test and its withdrawal", () => {
  const [device] = load({ ...tado, tests: [passedTest()], withdrawals: [withdrawal()] });
  expect(device?.tests).toEqual([passedTest()]);
  expect(device?.withdrawals).toEqual([withdrawal()]);
});

const withEvidence = (issue: string) => () => load({ ...tado, tests: [passedTest({ issue })] });
const repository = "https://github.com/KartoffelToby/better_thermostat";

test.each([
  "https://github.com.evil.example/KartoffelToby/better_thermostat/issues/1",
  "https://github.com@evil.example/KartoffelToby/better_thermostat/issues/1",
  "https://evil.example@github.com/KartoffelToby/better_thermostat/issues/1",
  "https://github.com:8443/KartoffelToby/better_thermostat/issues/1",
  "http://github.com/KartoffelToby/better_thermostat/issues/1",
  "javascript:alert(1)//https://github.com/KartoffelToby/better_thermostat/issues/1",
  "https://github.com/evil/better_thermostat/issues/1",
  "https://github.com/KartoffelToby/better_thermostat_evil/issues/1",
  `${repository}/issues/1/../../../../evil/repo/issues/1`,
  `${repository}/issues/%2e%2e/%2e%2e/%2e%2e/evil/issues/1`,
  `${repository}/pull/1`,
  `${repository}/issues/`,
  `${repository}/issues/1?next=https://evil.example`,
  `${repository}/issues/1#issuecomment-1`,
  "not a link",
])("evidence outside the issues of this repository is refused: %s", (issue) => {
  expect(withEvidence(issue)).toThrow(/Acme Cloud Head: tests: 0: issue: .*an issue of this repository, written/);
});

test("evidence in an issue of this repository is accepted", () => {
  expect(withEvidence(`${repository}/issues/3170`)).not.toThrow();
});

test.each([
  ["too few days", { recorded_days: 6 }, "recorded_days"],
  ["no confirmed write after the disconnection", { confirmed_after_disconnection: false }, "confirmed_after_disconnection"],
  ["a TRV with a fault", { trv_status: "write_failing" }, "trv_status"],
])("a record of a test that did not pass is refused: %s", (_, wrong, field) => {
  const measured = { ...passedTest().measured, ...wrong };
  expect(() => load({ ...tado, tests: [{ ...passedTest(), measured }] })).toThrow(`tests: 0: measured: ${field}`);
});
