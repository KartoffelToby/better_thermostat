import { beforeAll, expect, test } from "bun:test";
import { amazonAddressesInFiles } from "../checks/paid-links";
import { deviceFile } from "./device-file";
import { passedTest, withdrawal } from "./made-up";
import { buildSite, siteFrom } from "./site";

const page = "/working-devices/works-with/";
const germanPage = `/de${page}`;

const valve = (model: string, integrations = ["mqtt"]) => ({
  manufacturer: "Acme",
  model,
  model_ids: [model.toUpperCase().replaceAll(" ", "-")],
  integrations,
});
const tested = { tests: [passedTest({ integration: "mqtt" })] };

const devices = [
  { ...valve("Valve Seven"), ...tested, product_numbers: { gb: "B0GGGGGGG7" } },
  {
    ...valve("Valve Withdrawn"),
    ...tested,
    withdrawals: [withdrawal({ integration: "mqtt" })],
    product_numbers: { de: "B0WWWWWWW1", gb: "B0WWWWWWW2" },
  },
  { ...valve("Valve Untested"), product_numbers: { de: "B0UUUUUUU1", gb: "B0UUUUUUU2" } },
  { ...valve("Valve Two"), ...tested },
  { ...valve("Valve Three", ["zha", "mqtt"]), ...tested, product_numbers: { gb: "B0CCCCCCC2", de: "B0CCCCCCC1" } },
  { ...valve("Valve One"), ...tested, product_numbers: { de: "B0AAAAAAA1" } },
];

/** The rows of the tested and withdrawn entries, each with its name and its links out of the website to a shop. */
function rows(html: string) {
  const [entries = ""] = html.split(/<h2[^>]*id="built-in-support"/);
  return [...entries.matchAll(/<tr[^>]*>\s*<th[^>]*role="rowheader"[\s\S]*?<\/tr>/g)].map(([row]) => ({
    name: textOf(/<th[\s\S]*?<\/th>/.exec(row)?.[0] ?? ""),
    links: [...row.matchAll(/<a\b([^>]*\bsponsored\b[^>]*)>([\s\S]*?)<\/a>\s*<small[^>]*>([\s\S]*?)<\/small>/g)].map(
      ([, attributes = "", text = "", mark = ""]) => ({
        href: /\bhref="([^"]*)"/.exec(attributes)?.[1],
        rel: /\brel="([^"]*)"/.exec(attributes)?.[1],
        text: textOf(text),
        mark: textOf(mark),
      }),
    ),
  }));
}

const textOf = (html: string) =>
  html
    .replace(/<[^>]*>/g, "")
    .replace(/\s+/g, " ")
    .trim();

const paid = (productNumber: string, text: string, host = "www.amazon.de", trackingId = "haber01-21") => ({
  href: `https://${host}/dp/${productNumber}?tag=${trackingId}`,
  rel: "sponsored nofollow noopener",
  text,
  mark: "paid link",
});

// Tested entries and numbers, but no row that could carry a link.
const linkless = devices.filter(({ model }) => !["Valve One", "Valve Three"].includes(model));

let built: ReturnType<typeof buildSite>;
let withoutLinks: ReturnType<typeof buildSite>;
let withBritain: ReturnType<typeof buildSite>;
beforeAll(() => {
  const data = deviceFile(devices);
  built = buildSite({ BT_DEVICES_FILE: data });
  withoutLinks = buildSite({ BT_DEVICES_FILE: deviceFile(linkless) });
  withBritain = buildSite({ BT_DEVICES_FILE: data, BT_TEST_TRACKING_IDS: JSON.stringify({ gb: "made-up-gb-21" }) });
}, 300_000);

const linksOf = (site: ReturnType<typeof buildSite>, name: string) =>
  rows(site.site.read(page)).find((row) => row.name === name)?.links;

test("a tested entry with a product number shows a marked paid link in its row", () => {
  expect(built.output).not.toContain("is not valid");
  expect(built.ok ? "" : built.output.slice(-1500)).toBe("");
  expect(linksOf(built, "Acme Valve One")).toEqual([paid("B0AAAAAAA1", "Acme Valve One on Amazon.de")]);
});

/** The paid links of the thermostats: the page without its section of proven sensors, which carry links of their own. */
const sponsoredLinks = (html: string) => {
  expect(html).toContain('id="proven-sensors"');
  const thermostats = html.replace(/<h2[^>]*id="proven-sensors"[\s\S]*?(?=<h2)/, "");
  return [...thermostats.matchAll(/<a\b[^>]*\bsponsored\b[^>]*>/g)];
};

test("built-in support and withdrawn entries show no paid link, although the data file has their numbers", () => {
  const html = built.site.read(page);
  expect(html).toContain("Acme Valve Untested");
  expect(linksOf(built, "Acme Valve Withdrawn")).toEqual([]);
  expect(sponsoredLinks(html)).toHaveLength(2);
  expect(html).not.toMatch(/B0WWWWWWW|B0UUUUUUU/);
});

test("a tested entry without a product number has no link and keeps its place in the order", () => {
  expect(rows(built.site.read(page)).map(({ name, links }) => [name, links.length])).toEqual([
    ["Acme Valve One", 1],
    ["Acme Valve Seven", 0],
    ["Acme Valve Three", 1],
    ["Acme Valve Two", 0],
    ["Acme Valve Withdrawn", 0],
  ]);
});

test("without a tracking ID for a store, its product number shows no link", () => {
  expect(linksOf(built, "Acme Valve Three")).toEqual([paid("B0CCCCCCC1", "Acme Valve Three on Amazon.de")]);
  expect(linksOf(built, "Acme Valve Seven")).toEqual([]);
  expect(built.site.read(page)).not.toMatch(/co\.uk|B0CCCCCCC2|B0GGGGGGG7/);
});

test("a second product number shows a second paid link that names the store, once it has a tracking ID", () => {
  expect(withBritain.ok ? "" : withBritain.output.slice(-1500)).toBe("");
  expect(linksOf(withBritain, "Acme Valve Three")).toEqual([
    paid("B0CCCCCCC1", "Acme Valve Three on Amazon.de"),
    paid("B0CCCCCCC2", "Acme Valve Three on Amazon.co.uk", "www.amazon.co.uk", "made-up-gb-21"),
  ]);
  expect(linksOf(withBritain, "Acme Valve Seven")).toEqual([
    paid("B0GGGGGGG7", "Acme Valve Seven on Amazon.co.uk", "www.amazon.co.uk", "made-up-gb-21"),
  ]);
  expect(linksOf(withBritain, "Acme Valve One")).toEqual([paid("B0AAAAAAA1", "Acme Valve One on Amazon.de")]);
  expect(linksOf(withBritain, "Acme Valve Withdrawn")).toEqual([]);
  expect(withBritain.site.read(page)).not.toMatch(/B0WWWWWWW|B0UUUUUUU/);
});

const german = "Als Amazon-Partner verdiene ich an qualifizierten Verkäufen.";
const english = "As an Amazon Associate I earn from qualifying purchases.";

test.each([
  [page, english, german],
  [germanPage, german, english],
])("the required sentence stands once on %s, in its own language, above the first paid link", (address, own, other) => {
  const html = built.site.read(address);
  const above = textOf(html.slice(html.indexOf("<main"), html.search(/<a\b[^>]*\bsponsored\b/)));
  expect(above.split(own)).toHaveLength(2);
  expect(above.indexOf(own)).toBeGreaterThan(above.indexOf("Works with Better Thermostat"));
  expect(html).not.toContain(other);
});

test("the German page shows the same tested entries in German", () => {
  const html = built.site.read(germanPage);
  expect(rows(html).find(({ name }) => name === "Acme Valve One")?.links).toEqual([{ ...paid("B0AAAAAAA1", "Acme Valve One bei Amazon.de"), mark: "Anzeige" }]);
  for (const word of ["Gerätetest", "Kalibrierungstyp", "Getestet", "Zurückgenommen", "Grund"]) expect(textOf(html)).toContain(word);
  expect(built.site.read("/de/working-devices/works-with.md")).toContain("`Acme Valve Three`; Integration: Zigbee2MQTT");
});

const head = (html: string) => textOf(html.slice(html.indexOf("<main"), html.indexOf("<h2", html.indexOf("<main"))));
const commissions = "Commissions decide neither the status of a thermostat nor the order of the list.";

test("the head of the page says that commissions decide neither the status nor the order", () => {
  expect(head(built.site.read(page))).toContain(commissions);
  expect(head(withoutLinks.site.read(page))).toContain(commissions);
  expect(built.site.read("/working-devices/works-with.md")).toContain(commissions);
});

test("without a product number no thermostat has a paid link, and the required sentence stands once for the sensors", () => {
  expect(withoutLinks.ok ? "" : withoutLinks.output.slice(-1500)).toBe("");
  const html = withoutLinks.site.read(page);
  expect(rows(html).map(({ name }) => name)).toContain("Acme Valve Two");
  expect(sponsoredLinks(html)).toEqual([]);
  expect(html.split(english)).toHaveLength(2);
});

test.each(["/working-devices/works-with.md", "/llms-full.txt"])("%s lists the tested entries without a paid link", (address) => {
  const copy = withBritain.site.read(address);
  expect(copy).toContain("`Acme Valve Three`; integration: Zigbee2MQTT");
  expect(copy).not.toMatch(/B0(AAAAAAA|CCCCCCC|GGGGGGG)|Acme Valve [A-Za-z]+ on Amazon|made-up-gb-21/);
});

test("the check of the finished website fails on a paid link in the Markdown copy of this page", () => {
  const copy = built.site.read("/working-devices/works-with.md");
  const broken = `${copy}- [Acme Valve One](https://www.amazon.de/dp/B0AAAAAAA1?tag=haber01-21)\n`;
  expect(amazonAddressesInFiles(built.site.directory)).toEqual([]);
  expect(amazonAddressesInFiles(siteFrom({ "/working-devices/works-with.md": broken }).directory)).toEqual([
    "/working-devices/works-with.md: holds the Amazon address www.amazon.de, and this file cannot mark it as advertising",
  ]);
});
