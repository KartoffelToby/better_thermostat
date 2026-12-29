import { readFileSync } from "node:fs";
import type { z } from "astro/zod";
import { parse } from "yaml";
import { deviceFileSchema, deviceName, type Device } from "./schema";

const { compare } = new Intl.Collator("en", { sensitivity: "base" });
const byManufacturerAndModel = (a: Device, b: Device): number =>
  compare(a.manufacturer, b.manufacturer) || compare(a.model, b.model);

function entryName(content: unknown, position: PropertyKey): string {
  const entry = (content as { devices: (Partial<Device> | null)[] }).devices[Number(position)];
  return entry?.manufacturer && entry.model
    ? deviceName({ manufacturer: entry.manufacturer, model: entry.model })
    : `entry ${Number(position) + 1}`;
}

function describe(issue: z.core.$ZodIssue, content: unknown): string {
  const [, position, ...field] = issue.path;
  const place = position === undefined ? issue.path : [entryName(content, position), ...field];
  return [...place.map(String), issue.message].join(": ");
}

/** Reads the data file of the device list, sorted by manufacturer and model. */
export function loadDevices(file = process.env.BT_DEVICES_FILE ?? "src/data/devices.yaml"): Device[] {
  const content: unknown = parse(readFileSync(file, "utf-8"));
  const result = deviceFileSchema.safeParse(content);
  if (!result.success) {
    const problems = result.error.issues.map((issue) => `- ${describe(issue, content)}`);
    throw new Error(`The device list ${file} is not valid.\n${problems.join("\n")}`);
  }
  return result.data.devices.sort(byManufacturerAndModel);
}
