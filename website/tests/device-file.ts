import { join } from "node:path";
import { loadDevices } from "../src/devices/load";
import { buildSite, siteFrom } from "./site";

/** Writes a data file with made-up devices and returns its path. JSON is YAML, so the loader reads it as it is. */
export function deviceFile(devices: unknown[]): string {
  return join(siteFrom({ "/devices.yaml": JSON.stringify({ devices }) }).directory, "devices.yaml");
}

let builtInOnly: ReturnType<typeof buildSite> | undefined;

// The real devices without their records, so that a new test or withdrawal
// changes nothing in a test of the built-in support.
export function siteWithoutRecords() {
  const devices = loadDevices("src/data/devices.yaml").map((device) => ({ ...device, tests: [], withdrawals: [] }));
  builtInOnly ??= buildSite({ BT_DEVICES_FILE: deviceFile(devices) });
  return builtInOnly.site;
}
