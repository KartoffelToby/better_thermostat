import type { Device, DeviceTest, Withdrawal } from "../src/devices/schema";

const issues = "https://github.com/KartoffelToby/better_thermostat/issues";

/** A made-up tado° head: no quirk module handles such a model, so only a record can list it. */
export const tado = {
  manufacturer: "Acme",
  model: "Cloud Head",
  model_ids: ["ACME-CLOUD"],
  integrations: ["tado"],
} satisfies Partial<Device>;

export const passedTest = (fields: Partial<DeviceTest> = {}): DeviceTest => ({
  integration: "tado",
  calibration_type: "local_calibration_based",
  firmware: "92.1",
  date: "2027-01-05",
  better_thermostat_version: "2.1.0",
  home_assistant_version: "2027.1.0",
  measured: {
    recorded_days: 8,
    confirmed_writes_percent: 98.5,
    failed_writes_percent: 0,
    writes_per_day: 41,
    confirmed_after_disconnection: true,
    trv_status: "ok",
  },
  issue: `${issues}/12`,
  ...fields,
});

export const withdrawal = (fields: Partial<Withdrawal> = {}): Withdrawal => ({
  integration: "tado",
  date: "2027-02-10",
  firmware: "93.0",
  reason: "The valve stays shut after the update.",
  ...fields,
});
