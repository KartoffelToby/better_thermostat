import type { Words } from "../language/languages";
import type { CalibrationType, Device, DeviceTest, Integration, Withdrawal } from "./schema";

type DeviceStatus = "works_with" | "withdrawn" | "built_in_support";

export type DeviceEntry = { device: Device; integration: Integration } & (
  | { status: "works_with"; tests: DeviceTest[] }
  | { status: "withdrawn"; withdrawal: Withdrawal }
  | { status: "built_in_support" }
);

export const testedHeadings = {
  works_with: { id: "works-with-better-thermostat", title: { en: "Works with Better Thermostat", de: "Works with Better Thermostat" } },
  withdrawn: { id: "withdrawn", title: { en: "Withdrawn", de: "Zurückgenommen" } },
} satisfies Record<string, { id: string; title: Words }>;

type DatedRecord = { integration: Integration; date: string };

const newestFirst = <T extends DatedRecord>(records: T[], integration: Integration): T[] =>
  records.filter((record) => record.integration === integration).sort((a, b) => b.date.localeCompare(a.date));

export function deviceStatus(device: Device, integration: Integration): DeviceStatus {
  const tested = newestFirst(device.tests, integration)[0]?.date ?? "";
  const withdrawn = newestFirst(device.withdrawals, integration)[0]?.date ?? "";
  if (withdrawn && withdrawn >= tested) return "withdrawn";
  return tested ? "works_with" : "built_in_support";
}

function countingTests(device: Device, integration: Integration): DeviceTest[] {
  const withdrawn = newestFirst(device.withdrawals, integration)[0]?.date ?? "";
  const latest = new Map<CalibrationType, DeviceTest>();
  const tests = device.tests
    .filter((test) => test.integration === integration && test.date > withdrawn)
    .sort((a, b) => b.date.localeCompare(a.date) || a.calibration_type.localeCompare(b.calibration_type));
  for (const test of tests) {
    if (!latest.has(test.calibration_type)) latest.set(test.calibration_type, test);
  }
  return [...latest.values()];
}

function deviceEntry(device: Device, integration: Integration): DeviceEntry {
  const withdrawal = newestFirst(device.withdrawals, integration)[0];
  if (withdrawal && deviceStatus(device, integration) === "withdrawn") {
    return { device, integration, status: "withdrawn", withdrawal };
  }
  const tests = countingTests(device, integration);
  if (tests.length === 0) return { device, integration, status: "built_in_support" };
  return { device, integration, status: "works_with", tests };
}

export const deviceEntries = (devices: Device[]): DeviceEntry[] =>
  devices.flatMap((device) => device.integrations.map((integration) => deviceEntry(device, integration)));

export const builtInSupport = (devices: Device[]): Device[] =>
  devices.flatMap((device) => {
    const integrations = device.integrations.filter(
      (integration) => deviceStatus(device, integration) === "built_in_support",
    );
    return integrations.length > 0 ? [{ ...device, integrations }] : [];
  });
