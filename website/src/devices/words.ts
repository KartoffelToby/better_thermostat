import type { Words } from "../language/languages";

/** What the device lists say, on the pages and in their Markdown copies. */
export const deviceWords = {
  device: { en: "Device", de: "Gerät" },
  names: { en: "Names", de: "Namen" },
  integration: { en: "Integration", de: "Integration" },
  integrations: { en: "integrations", de: "Integrationen" },
  alsoSoldAs: { en: "Also sold as", de: "Auch verkauft als" },
  modelId: { en: "Model ID in Home Assistant", de: "Modell-ID in Home Assistant" },
  modelIds: { en: "model IDs in Home Assistant", de: "Modell-IDs in Home Assistant" },
  deviceTest: { en: "Device test", de: "Gerätetest" },
  calibrationType: { en: "Calibration type", de: "Kalibrierungstyp" },
  firmware: { en: "Firmware", de: "Firmware" },
  tested: { en: "Tested", de: "Getestet" },
  evidence: { en: "Evidence", de: "Nachweis" },
  withdrawal: { en: "Withdrawal", de: "Rücknahme" },
  withdrawn: { en: "Withdrawn", de: "Zurückgenommen" },
  reason: { en: "Reason", de: "Grund" },
  at: { en: "on", de: "bei" },
  noneTested: { en: "No device has been tested yet.", de: "Noch ist kein Gerät getestet." },
} satisfies Record<string, Words>;
