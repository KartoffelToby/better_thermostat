import { expect, test } from "bun:test";
import { loadDevices } from "../src/devices/load";
import { deviceFile } from "./device-file";

const sound = {
  manufacturer: "Acme",
  model: "Valve One",
  model_ids: ["ACME-1"],
  integrations: ["mqtt"],
};
const other = { ...sound, model: "Valve Two", model_ids: ["ACME-2"] };

test("a sound data file is read, and lists it leaves out are empty", () => {
  expect(loadDevices(deviceFile([sound]))).toEqual([{ ...sound, other_names: [], tests: [], withdrawals: [] }]);
});

test("the devices come out by manufacturer and then by model, whatever their order in the file", () => {
  const named = (manufacturer: string, model: string) => ({ ...sound, manufacturer, model, model_ids: [model] });
  const file = deviceFile([named("Zeta", "A1"), named("acme", "TRVZB"), named("Acme", "TRV-ZBT"), named("Beta", "B2")]);
  expect(loadDevices(file).map(({ model }) => model)).toEqual(["TRV-ZBT", "TRVZB", "B2", "A1"]);
});

test("an unknown field is refused and the message names the entry and the field", () => {
  expect(() => loadDevices(deviceFile([sound, { ...other, status: "works_with" }]))).toThrow(
    /Acme Valve Two.*"status"/,
  );
});

test("an unknown integration is refused and the message names the entry and the integrations there are", () => {
  expect(() => loadDevices(deviceFile([sound, { ...other, integrations: ["mqtt", "zigbee"] }]))).toThrow(
    /Acme Valve Two.*integrations.*"mqtt"/,
  );
});

test("a double model ID under one integration is refused and the message names both entries", () => {
  const twin = { ...other, model_ids: ["ACME-2", "ACME-1"], integrations: ["zha", "mqtt"] };
  expect(() => loadDevices(deviceFile([sound, twin]))).toThrow(
    /Acme Valve Two.*"ACME-1".*Zigbee2MQTT.*Acme Valve One/,
  );
});

test("the same model ID under two integrations can belong to two entries", () => {
  const twin = { ...other, model_ids: ["ACME-1"], integrations: ["zha"] };
  expect(loadDevices(deviceFile([sound, twin]))).toHaveLength(2);
});

test("an entry without a name is counted from the top of the file", () => {
  expect(() => loadDevices(deviceFile([sound, { ...other, model: undefined }]))).toThrow(/entry 2.*model/);
});
