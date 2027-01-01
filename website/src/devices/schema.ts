import { z } from "astro/zod";
import german from "../../../custom_components/better_thermostat/translations/de.json";
import vocabulary from "../data/device-vocabulary.json";
import type { Language } from "../language/languages";
import { productNumberForm, storeIds } from "../paid-links/amazon";

export type Integration = keyof typeof vocabulary.integrations;
export type CalibrationType = keyof typeof vocabulary.calibration_types;

const integrations = Object.keys(vocabulary.integrations) as Integration[];
const calibrationTypes = Object.keys(vocabulary.calibration_types) as CalibrationType[];
const text = z.string().trim().min(1);
const percent = z.number().min(0).max(100);
const count = z.int().nonnegative();

const issuePath = /^\/KartoffelToby\/better_thermostat\/issues\/[1-9]\d*$/;

function isIssueOfThisRepository(link: string): boolean {
  if (!URL.canParse(link)) return false;
  const { pathname } = new URL(link);
  return link === `https://github.com${pathname}` && issuePath.test(pathname);
}

const issue = z.string().refine(isIssueOfThisRepository, {
  error: "The evidence must be an issue of this repository, written as https://github.com/KartoffelToby/better_thermostat/issues/1234.",
});

const deviceTestSchema = z.strictObject({
  integration: z.enum(integrations),
  calibration_type: z.enum(calibrationTypes),
  firmware: text,
  date: z.iso.date(),
  better_thermostat_version: text,
  home_assistant_version: text,
  measured: z.strictObject({
    recorded_days: z.int().min(7),
    confirmed_writes_percent: percent,
    failed_writes_percent: percent,
    writes_per_day: count,
    confirmed_after_disconnection: z.literal(true),
    trv_status: z.literal("ok"),
  }),
  issue,
});

const withdrawalSchema = z.strictObject({
  integration: z.enum(integrations),
  date: z.iso.date(),
  firmware: text,
  reason: text,
});

export type DeviceTest = z.infer<typeof deviceTestSchema>;
export type Withdrawal = z.infer<typeof withdrawalSchema>;

const productNumber = z.string().regex(productNumberForm, {
  error: "A product number is the ten characters after /dp/ in the address of a product page, such as B07D37FKGY. Write them alone.",
});

function refuseUnsoundRecords(device: Device, context: z.RefinementCtx): void {
  const refuse = (path: PropertyKey[], message: string) => context.addIssue({ code: "custom", path, message });
  const records = [
    ...device.tests.map((test, position) => ({
      path: ["tests", position],
      integration: test.integration,
      identity: ["test", test.integration, test.calibration_type, test.date],
    })),
    ...device.withdrawals.map((withdrawal, position) => ({
      path: ["withdrawals", position],
      integration: withdrawal.integration,
      identity: ["withdrawal", withdrawal.integration, withdrawal.date],
    })),
  ];
  const seen = new Set<string>();
  for (const { path, integration, identity } of records) {
    if (!device.integrations.includes(integration)) {
      const message = `${integrationLabel(integration)} is not in integrations of this device. Add it there, or correct the record.`;
      refuse([...path, "integration"], message);
    }
    const key = JSON.stringify(identity);
    if (seen.has(key)) refuse(path, "Another record of this kind has the same date. Keep one of the two.");
    seen.add(key);
  }
  for (const [position, { integration, date }] of device.withdrawals.entries()) {
    if (!device.tests.some((test) => test.integration === integration && test.date <= date)) {
      const message = `There is no test under ${integrationLabel(integration)} on or before this date to withdraw. Correct the integration or the date.`;
      refuse(["withdrawals", position], message);
    }
  }
}

const deviceSchema = z
  .strictObject({
    manufacturer: text,
    model: text,
    model_ids: z.array(text).min(1),
    other_names: z.array(text).default([]),
    integrations: z.array(z.enum(integrations)).min(1),
    product_numbers: z.partialRecord(z.enum(storeIds), productNumber).optional(),
    tests: z.array(deviceTestSchema).default([]),
    withdrawals: z.array(withdrawalSchema).default([]),
  })
  .superRefine(refuseUnsoundRecords);

export type Device = z.infer<typeof deviceSchema>;

export const integrationLabel = (integration: Integration): string => vocabulary.integrations[integration];

const calibrationLabels: Record<Language, Record<CalibrationType, string>> = {
  en: vocabulary.calibration_types,
  de: german.selector.calibration_output.options,
};

/** The name of a calibration type as Home Assistant shows it in this language. */
export const calibrationLabel = (type: CalibrationType, language: Language): string => calibrationLabels[language][type];

export const issueNumber = (issueLink: string): string => issueLink.slice(issueLink.lastIndexOf("/") + 1);

export const deviceName = (device: Pick<Device, "manufacturer" | "model">): string =>
  `${device.manufacturer} ${device.model}`;

const keysOf = (device: Device) =>
  device.integrations.flatMap((integration) => device.model_ids.map((id) => ({ integration, id })));

/** A TRV is found by its model ID and integration, so one pair cannot belong to two entries. */
function refuseDoubleModelIds(devices: Device[], context: z.RefinementCtx): void {
  const owners = new Map<string, Device>();
  for (const [position, device] of devices.entries()) {
    for (const { integration, id } of keysOf(device)) {
      const key = JSON.stringify([integration, id]);
      const owner = owners.get(key);
      if (owner) {
        context.addIssue({
          code: "custom",
          path: [position, "model_ids"],
          message: `"${id}" under ${integrationLabel(integration)} belongs to ${deviceName(owner)} already. Keep it in one place only.`,
        });
      }
      owners.set(key, device);
    }
  }
}

export const deviceFileSchema = z.strictObject({
  devices: z.array(deviceSchema).min(1).superRefine(refuseDoubleModelIds),
});
