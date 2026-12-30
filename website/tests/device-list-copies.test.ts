import { beforeAll, expect, test } from "bun:test";
import { deviceFile, siteWithoutRecords } from "./device-file";
import { buildSite, finishedSite } from "./site";

const page = "/working-devices/works-with/";
const copies = ["/working-devices/works-with.md", "/llms-full.txt"];

const text = (html: string) => {
  let content = "";
  new HTMLRewriter().on("main", { text: (chunk) => void (content += chunk.text) }).transform(html);
  return content;
};

// Written by hand from the list "Devices that are known to work", which stood on
// the compatibility page until 27 December 2026.
const formerList = [
  ["014G2461", "Danfoss Ally", "014G2463", "Popp 701721", "Hive UK7004240"],
  ["eTRV0100", "eTRV0101", "eTRV0103", "eT093WRO", "eT093WRG", "TRV001", "TRV003"],
  ["18437", "WT-A03E", "W600", "SRTS-A01", "Aqara Smart Radiator Thermostat E1"],
  ["20480", "IKEA LILJEBAGGE", "38", "Tink Basics TRV"],
  ["BHT-002-GCLZB", "BHT-002", "BHT-002/BHT-006"],
  ["BTH-RM", "RBSH-RTH0-BAT-ZB-EU", "BTH-RM230Z", "RBSH-RTH0-ZB-EU"],
  ["COZB0001", "Eurotronic Comet Zigbee", "SPZB0001", "Eurotronic Spirit Zigbee"],
  ["Eve Thermo", "HomeKit Device", "Heater", "TermoWeb"],
  ["KE100", "Kasa KE100", "ME167", "Avatto"],
  ["SEA801-Zigbee", "SEA802-Zigbee", "Saswell SEA801 / SEA802", "Nous H1Z"],
  ["SBTR-001AEU", "Shelly BLU TRV", "SHTRV-01", "TRV (Gen1)"],
  ["TRV-ZBT", "Sonoff TRV-ZBT", "TRVZB", "Sonoff TRVZB", "TS0601"],
  ["TS0601_thermostat", "Immax 07732L", "Emos P5630S", "THALEOS HY368"],
  ["TV02-Zigbee", "Moes ZTRV-ZX-TV01-MS", "Moes TV01-ZB", "Moes ZTRV-ZX-TV02"],
  ["AlecoAir HA-08_THERMO", "GIEX TV06", "EKF ETT-8"],
  ["ZWA021", "Eurotronic Spirit Z", "Aeotec ZWA021", "ZVIDAR Z-TRV-V01", "Eurotronic STELLA Z"],
].flat();

test.each([page, ...copies])("%s names every model and other name of the former list", (address) => {
  const content = finishedSite().read(address);
  const readable = address === page ? text(content) : content;
  expect(formerList.filter((name) => !readable.includes(name))).toEqual([]);
});

test.each(copies)("%s holds one line per device with the same facts as the page", { timeout: 120_000 }, (address) => {
  const lines = siteWithoutRecords()
    .read(address)
    .split("\n")
    .filter((line) => line.includes("model IDs in Home Assistant:"));
  expect(lines).toHaveLength(siteWithoutRecords().read(page).match(/role="rowheader"/g)?.length ?? 0);
  expect(lines).toContain("- `Avatto ME167`; integrations: Zigbee2MQTT; model IDs in Home Assistant: `ME167`");
  expect(lines).toContain(
    "- `Eurotronic Spirit Z`; integrations: Z-Wave JS; also sold as: `Aeotec ZWA021`, `ZVIDAR Z-TRV-V01`; model IDs in Home Assistant: `ZWA021`, `Spirit`, `Z-TRV-V01`",
  );
});

test("the compatibility page links to the list in place of the former one", () => {
  const html = finishedSite().read("/working-devices/compatibility/");
  expect(text(html)).not.toContain("Devices that are known to work");
  expect(html.slice(html.indexOf("Missing a quirk"))).toContain(`href="${page}"`);
});

test("the table of built-in quirks still has its rows", () => {
  const html = finishedSite().read("/working-devices/compatibility/");
  const table = html.slice(html.indexOf('id="built-in-device-quirks--optimizations"'));
  const rows = table.slice(table.indexOf("<tbody>"), table.indexOf("</tbody>")).match(/<tr>/g);
  expect(rows).toHaveLength(17);
});

const markup = [
  {
    manufacturer: "Acme <img src=x onerror=alert(1)>",
    model: "`code` [link](https://evil.example)",
    model_ids: ["ID-1</code><script>alert(2)</script>"],
    other_names: ["first line\n\n# A heading", "two `` ticks", "<Popup> [a](/b)"],
    integrations: ["mqtt"],
  },
];

let withMarkup: ReturnType<typeof buildSite>;
beforeAll(() => {
  withMarkup = buildSite({ BT_DEVICES_FILE: deviceFile(markup) });
}, 120_000);

test("markup in a name appears as text on the page", () => {
  expect(withMarkup.ok).toBe(true);
  const html = withMarkup.site.read(page);
  expect(html).not.toContain("<img src=x");
  expect(html).not.toContain("<script>alert(2)");
  expect(html).not.toContain('href="https://evil.example"');
  expect(html).toContain("Acme &lt;img src=x onerror=alert(1)&gt;");
  expect(html).toContain("ID-1&lt;/code&gt;&lt;script&gt;alert(2)&lt;/script&gt;");
});

test.each(copies)("markup in a name stays inside a code span of %s", (address) => {
  const line = withMarkup.site
    .read(address)
    .split("\n")
    .find((candidate) => candidate.includes("Acme"));
  expect(line).toBe(
    "- `` Acme <img src=x onerror=alert(1)> `code` [link](https://evil.example) ``; integrations: Zigbee2MQTT; also sold as: `first line # A heading`, ``` two `` ticks ```, `<Popup> [a](/b)`; model IDs in Home Assistant: `ID-1</code><script>alert(2)</script>`",
  );
});

test("a mistake in the data file fails the build and the output names the entry", () => {
  const { ok, output } = buildSite({
    BT_DEVICES_FILE: deviceFile([
      { manufacturer: "Acme", model: "Valve One", model_ids: ["ACME-1"], integrations: ["zigbee"] },
    ]),
  });
  expect(ok).toBe(false);
  expect(output).toContain("Acme Valve One: integrations: 0: Invalid option");
}, 120_000);
