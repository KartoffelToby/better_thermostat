import { expect, test } from "bun:test";
import { finishedSite } from "./site";

const page = "/working-devices/works-with/";
const germanPage = "/de/working-devices/works-with/";
const recommendations = "/working-devices/recommended-devices/";
const heading = "Proven sensors";

// Written by hand on 29 December 2026, by manufacturer and model.
const sensors = [
  ["Aqara Temperature & Humidity Sensor WSDCGQ11LM", "B07D37FKGY"],
  ["Shelly BLU H&T", "B0CXN27GXZ"],
  ["Shelly H&T Gen3", "B0CY3DLHWR"],
  ["Sonoff SNZB-02D", "B0BYZP8NK2"],
  ["Sonoff SNZB-02P", "B0CLLVHGWN"],
  ["Xiaomi Mijia LYWSD03MMC", undefined],
] as const;

const textOf = (html: string) =>
  html
    .replace(/<[^>]*>/g, "")
    .replaceAll("&#38;", "&")
    .replaceAll("&amp;", "&")
    .replace(/\s+/g, " ")
    .trim();

/** The page from the heading of the sensors to the next heading of its level. */
const section = (address: string) =>
  /<h[23] id="proven-sensors"[\s\S]*?(?=<h2|<\/main>)/.exec(finishedSite().read(address))?.[0] ?? "";

const items = (html: string) => [...html.matchAll(/<li>([\s\S]*?)<\/li>/g)].map(([, item = ""]) => item);

test("the page lists the proven sensors by manufacturer and model", () => {
  const listed = items(section(page)).map(textOf);
  expect(listed).toHaveLength(sensors.length);
  for (const [position, [name]] of sensors.entries()) expect(listed[position]).toStartWith(name);
});

test.each([
  [page, "paid link"],
  [germanPage, "Anzeige"],
])("on %s a proven sensor with a product number has one paid link with the mark %s", (address, expected) => {
  const links = items(section(address)).map((item) =>
    [...item.matchAll(/<a\b[^>]*href="([^"]*)"[^>]*rel="([^"]*)"[^>]*>[\s\S]*?<\/a>\s*<small[^>]*>([\s\S]*?)<\/small>/g)].map(
      ([, href, rel, mark = ""]) => [href, rel, textOf(mark)],
    ),
  );
  expect(links).toEqual(
    sensors.map(([, productNumber]) =>
      productNumber
        ? [
            [
              `https://www.amazon.de/dp/${productNumber}?tag=haber01-21`,
              "sponsored nofollow noopener",
              expected,
            ],
          ]
        : [],
    ),
  );
});

test("the section says that no sensor was tested, and shows no badge", () => {
  expect(textOf(section(page))).toContain("They have not been through a device test and carry no badge.");
  expect(section(page)).not.toContain("<img");
});

test("each sensor says how it connects, and four say at which change they report", () => {
  const listed = items(section(page)).map(textOf);
  expect(listed.filter((item) => /Zigbee|Bluetooth|Wi-Fi/.test(item))).toHaveLength(sensors.length);
  expect(listed.filter((item) => /change of 0\.[25] °C/.test(item))).toHaveLength(4);
});

test.each(["/working-devices/works-with.md", "/llms-full.txt"])("%s lists the sensors without a paid link", (address) => {
  const [, after = ""] = finishedSite().read(address).split(`\n## ${heading}\n`);
  const [list = ""] = after.split("\n## ");
  const lines = list.split("\n").filter((line) => line.startsWith("- "));
  expect(lines).toHaveLength(sensors.length);
  for (const [position, [name]] of sensors.entries()) {
    expect(lines[position]?.replaceAll("`", "")).toStartWith(`- ${name}`);
  }
  expect(list).not.toMatch(/amazon|PaidLink|productNumber/i);
});

test("the recommendations lead to the list and hold no second one", () => {
  expect(section(recommendations)).toContain(`href="${page}#proven-sensors"`);
  expect(items(section(recommendations))).toEqual([]);
});
