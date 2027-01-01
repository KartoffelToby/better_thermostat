import type { Language } from "../language/languages";
import { calibrationLabel, deviceName, integrationLabel, issueNumber, type Device, type DeviceTest } from "./schema";
import { deviceWords as words } from "./words";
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

const lowerFirst = (text: string): string => text.charAt(0).toLowerCase() + text.slice(1);

const deviceLine = (device: Device, language: Language, facts: string[]): string =>
  [
    `- ${codeSpan(deviceName(device))}`,
    ...facts,
    ...(device.other_names.length > 0 ? [`${lowerFirst(words.alsoSoldAs[language])}: ${codeSpans(device.other_names)}`] : []),
    `${words.modelIds[language]}: ${codeSpans(device.model_ids)}`,
  ].join("; ");

/** German writes its nouns with a capital letter also inside a line. */
const nounIn = (language: Language, noun: string): string => (language === "de" ? noun : lowerFirst(noun));
const firmwareIn = (language: Language): string => nounIn(language, words.firmware[language]);

const testFact = (test: DeviceTest, language: Language): string =>
  `${lowerFirst(words.tested[language])}: ${calibrationLabel(test.calibration_type, language)}, ${firmwareIn(language)} ${codeSpan(test.firmware)}, ${test.date}, ` +
  `[issue #${issueNumber(test.issue)}](${test.issue})`;

type Tested = Exclude<DeviceEntry, { status: "built_in_support" }>;

function entryLine(entry: Tested, language: Language): string {
  const integration = `${nounIn(language, words.integration[language])}: ${integrationLabel(entry.integration)}`;
  if (entry.status === "works_with") return deviceLine(entry.device, language, [integration, ...entry.tests.map((test) => testFact(test, language))]);
  const { date, firmware, reason } = entry.withdrawal;
  return deviceLine(entry.device, language, [
    integration,
    `${lowerFirst(words.withdrawn[language])}: ${date}, ${firmwareIn(language)} ${codeSpan(firmware)}`,
    `${nounIn(language, words.reason[language])}: ${codeSpan(reason)}`,
  ]);
}

/** The built-in support for the Markdown copy of a page, which renders no components. */
export const deviceListMarkdown = (devices: Device[], language: Language): string =>
  builtInSupport(devices)
    .map((device) => deviceLine(device, language, [`${words.integrations[language]}: ${device.integrations.map(integrationLabel).join(", ")}`]))
    .join("\n");

export function testedDevicesMarkdown(devices: Device[], language: Language): string {
  const entries = deviceEntries(devices).filter((entry): entry is Tested => entry.status !== "built_in_support");
  if (entries.length === 0) return words.noneTested[language];
  return Object.entries(testedHeadings)
    .flatMap(([status, { title }]) => {
      const lines = entries.filter((entry) => entry.status === status).map((entry) => entryLine(entry, language));
      return lines.length > 0 ? [`## ${title[language]}\n\n${lines.join("\n")}`] : [];
    })
    .join("\n\n");
}
