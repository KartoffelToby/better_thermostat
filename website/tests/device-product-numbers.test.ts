import { describe, expect, test } from "bun:test";
import { readFileSync, writeFileSync } from "node:fs";
import { loadDevices } from "../src/devices/load";
import { deviceFile } from "./device-file";

const valve = { manufacturer: "Acme", model: "Valve One", model_ids: ["ACME-1"], integrations: ["mqtt"] };
const load = (fields: object) => loadDevices(deviceFile([{ ...valve, ...fields }]));
const address = "https://www.amazon.de/dp/B07D37FKGY?tag=someone-21";

test("a device names one product number per store, also of a country that has no tracking ID", () => {
  const product_numbers = {
    de: "B0HFNBRJQC",
    gb: "B0AAAAAAA1",
    fr: "B0AAAAAAA2",
    it: "B0AAAAAAA3",
    es: "B0AAAAAAA4",
    nl: "B0AAAAAAA5",
    pl: "B0AAAAAAA6",
  };
  expect(load({ product_numbers })[0]?.product_numbers).toEqual(product_numbers);
});

test("a device without product numbers is read without the field", () => {
  expect(load({})[0]).not.toHaveProperty("product_numbers");
});

describe("the data file cannot set a tracking ID, a store address or a URL", () => {
  test.each([
    { tracking_id: "someone-21" },
    { store: "www.amazon.de" },
    { url: address },
    { paid_link: address },
  ])("a device with the field %o is refused", (fields) => {
    expect(() => load(fields)).toThrow(`Acme Valve One: Unrecognized key: "${Object.keys(fields)[0]}"`);
  });

  test.each(["tracking_id", "tag", "url", "us", "www.amazon.de", address])(
    "a product number under %j is refused, as that is no store",
    (key) => {
      expect(() => load({ product_numbers: { [key]: "B07D37FKGY" } })).toThrow("Acme Valve One: product_numbers");
    },
  );

  test.each([
    address,
    "//www.amazon.de/dp/B07D37FKGY",
    "B07D37FKGY?tag=someone-21",
    "B07D37FKGY&tag=someone-21",
    "/dp/B07D37FKGY",
    "someone-21",
    "b07d37fkgy",
    " B07D37FKGY",
    "",
    { productNumber: "B07D37FKGY", trackingId: "someone-21" },
  ])("the product number %j is refused", (productNumber) => {
    expect(() => load({ product_numbers: { de: productNumber } })).toThrow("Acme Valve One: product_numbers: de: ");
  });

  test("a list of tracking IDs beside the devices is refused", () => {
    const file = deviceFile([valve]);
    const content = JSON.parse(readFileSync(file, "utf-8"));
    writeFileSync(file, JSON.stringify({ ...content, tracking_ids: { de: "someone-21" } }));
    expect(() => loadDevices(file)).toThrow('Unrecognized key: "tracking_ids"');
  });
});
