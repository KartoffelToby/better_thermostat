import { calibrationLabel, deviceName, integrationLabel, issueNumber, type Device, type DeviceTest } from "./schema";
import { builtInSupport, deviceEntries, testedHeadings, type DeviceEntry } from "./status";

/** Markdown reads nothing inside a code span, so text from the data file cannot become a link, a tag or a heading. */
function codeSpan(text: string): string {
  const line = text.replace(/[\s\p{C}]+/gu, " ");
  const backticks = line.match(/`+/g);
  if (!backticks) return `\`${line}\``;
  const fence = "`".repeat(Math.max(...backticks.map((run) => run.length)) + 1);
  return `${fence} ${line} ${fence}`;
}

const codeSpans = (texts: string[]): string => texts.map(codeSpan).join(", ");

const deviceLine = (device: Device, facts: string[]): string =>
  [
    `- ${codeSpan(deviceName(device))}`,
    ...facts,
    ...(device.other_names.length > 0 ? [`also sold as: ${codeSpans(device.other_names)}`] : []),
    `model IDs in Home Assistant: ${codeSpans(device.model_ids)}`,
  ].join("; ");

const testFact = (test: DeviceTest): string =>
  `tested: ${calibrationLabel(test.calibration_type)}, firmware ${codeSpan(test.firmware)}, ${test.date}, ` +
  `[issue #${issueNumber(test.issue)}](${test.issue})`;

type Tested = Exclude<DeviceEntry, { status: "built_in_support" }>;

function entryLine(entry: Tested): string {
  const integration = `integration: ${integrationLabel(entry.integration)}`;
  if (entry.status === "works_with") return deviceLine(entry.device, [integration, ...entry.tests.map(testFact)]);
  const { date, firmware, reason } = entry.withdrawal;
  return deviceLine(entry.device, [
    integration,
    `withdrawn: ${date}, firmware ${codeSpan(firmware)}`,
    `reason: ${codeSpan(reason)}`,
  ]);
}

/** The built-in support for the Markdown copy of a page, which renders no components. */
export const deviceListMarkdown = (devices: Device[]): string =>
  builtInSupport(devices)
    .map((device) => deviceLine(device, [`integrations: ${device.integrations.map(integrationLabel).join(", ")}`]))
    .join("\n");

export function testedDevicesMarkdown(devices: Device[]): string {
  const entries = deviceEntries(devices).filter((entry): entry is Tested => entry.status !== "built_in_support");
  if (entries.length === 0) return "No device has been tested yet.";
  return Object.entries(testedHeadings)
    .flatMap(([status, { title }]) => {
      const lines = entries.filter((entry) => entry.status === status).map(entryLine);
      return lines.length > 0 ? [`## ${title}\n\n${lines.join("\n")}`] : [];
    })
    .join("\n\n");
}
