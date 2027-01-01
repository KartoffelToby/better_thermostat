import { expect, test } from "bun:test";
import { finishedSite } from "./site";

const recommendations = "/working-devices/recommended-devices/";
const support = "/support/";
const germanRecommendations = `/de${recommendations}`;
const germanSupport = `/de${support}`;
const english = { mark: "paid link", sentence: "As an Amazon Associate I earn from qualifying purchases." };
const german = { mark: "Anzeige", sentence: "Als Amazon-Partner verdiene ich an qualifizierten Verkäufen." };

const temperatureSensor = "https://www.amazon.de/dp/B07D37FKGY?tag=haber01-21";
const contactSensor = "https://www.amazon.de/dp/B07D37VDM3?tag=haber01-21";
const paidLinks = {
  [recommendations]: [
    ["https://www.amazon.de/dp/B09KXTCMSC?tag=haber01-21", "SONOFF Zigbee 3.0 USB Dongle Plus"],
    [temperatureSensor, "Aqara Temperature & Humidity Sensor WSDCGQ11LM"],
    [contactSensor, "Aqara Door & Window Sensor MCCGQ11LM"],
    [temperatureSensor, "Aqara Temperature & Humidity Sensor WSDCGQ11LM"],
    [contactSensor, "Aqara Door & Window Sensor MCCGQ11LM"],
  ],
  [support]: [
    ["https://www.amazon.de/s?k=smarter+heizk%C3%B6rperthermostat&tag=haber01-21", "TRV / smart radiator thermostat"],
    ["https://www.amazon.de/s?k=zigbee+hub+koordinator&tag=haber01-21", "Zigbee hub / coordinator"],
    ["https://www.amazon.de/s?k=zigbee+temperatursensor&tag=haber01-21", "Zigbee temperature sensor"],
    ["https://www.amazon.de/s?k=zigbee+t%C3%BCr+fenstersensor&tag=haber01-21", "Zigbee door/window sensor"],
    ["https://www.amazon.de/s?k=wiederaufladbare+aa+batterien&tag=haber01-21", "Rechargeable AA batteries"],
  ],
};
const pages = Object.keys(paidLinks) as (keyof typeof paidLinks)[];
const germanNames = ["TRV / smartes Heizkörperthermostat", "Zigbee-Hub / Koordinator", "Zigbee-Temperatursensor", "Zigbee-Tür-/Fenstersensor", "Wiederaufladbare AA-Batterien"];

const main = (address: string) => /<main[\s\S]*<\/main>/.exec(finishedSite().read(address))?.[0] ?? "";
const decoded = (html: string) => html.replaceAll("&#38;", "&").replaceAll("&amp;", "&").replace(/\s+/g, " ").trim();
const text = (html: string) => decoded(html.replace(/<[^>]*>/g, ""));

/** Every link out of the main content that carries a relation, with the text that follows it in its line. */
function sponsored(address: string) {
  return [...main(address).matchAll(/<a\b([^>]*\bsponsored\b[^>]*)>([\s\S]*?)<\/a>([\s\S]*?)<\/li>/g)].map(
    ([, attributes = "", label = "", rest = ""]) => ({
      href: decoded(/\bhref="([^"]*)"/.exec(attributes)?.[1] ?? ""),
      rel: /\brel="([^"]*)"/.exec(attributes)?.[1],
      label: text(label),
      rest: text(rest),
    }),
  );
}

test.each(pages)("%s shows each paid link with its name, its relation and the mark right after it", (address) => {
  const links = sponsored(address);
  expect(links.map(({ href, label }) => [href, label])).toEqual(paidLinks[address]);
  for (const { rel, rest } of links) {
    expect(rel).toBe("sponsored nofollow noopener");
    expect(rest).toStartWith(english.mark);
  }
});

test.each(pages)("%s has no other link to Amazon", (address) => {
  const hosts: string[] = main(address).match(/(?:amazon\.[a-z.]+|amzn\.[a-z]+)(?=\/)/g) ?? [];
  expect(hosts).toEqual(paidLinks[address].map(() => "amazon.de"));
});

test.each([
  [germanRecommendations, recommendations],
  [germanSupport, support],
] as const)("%s has the same paid links as %s, marked in German", (address, twin) => {
  const links = sponsored(address);
  expect(links.map(({ href }) => href)).toEqual(paidLinks[twin].map(([href = ""]) => href));
  for (const { rel, rest } of links) {
    expect(rel).toBe("sponsored nofollow noopener");
    expect(rest).toStartWith(german.mark);
  }
  if (twin === support) expect(links.map(({ label }) => label)).toEqual(germanNames);
});

test.each([
  [recommendations, english, german],
  [support, english, german],
  [germanRecommendations, german, english],
  [germanSupport, german, english],
])("%s shows the required sentence once, in its own language, above the first paid link", (address, own, other) => {
  const above = text(main(address).split(/<a\b[^>]*\bsponsored\b/)[0] ?? "");
  expect(above.split(own.sentence)).toHaveLength(2);
  expect(text(main(address))).not.toContain(other.sentence);
});

test("the Eurotronic Spirit Zigbee has no paid link", () => {
  const row = /<li>(?:(?!<\/li>)[\s\S])*Eurotronic Spirit Zigbee <code[^>]*>SPZB0001[\s\S]*?<\/li>/.exec(main(recommendations));
  expect(row?.[0]).toContain("TRVZB");
  expect(row?.[0]).not.toContain("<a ");
});

test.each([
  [recommendations, "docs/working-devices/recommended-devices.mdx"],
  [support, "docs/support.mdx"],
  [germanSupport, "docs/de/support.mdx"],
])("the link Edit page of %s opens %s", (address, file) => {
  expect(finishedSite().read(address)).toContain(
    `href="https://github.com/KartoffelToby/better_thermostat/edit/develop/${file}"`,
  );
});

test("the headings of both pages keep their anchors", () => {
  const anchors = (address: string) => [...main(address).matchAll(/<h[2-4] id="([^"]+)"/g)].map(([, id]) => id);
  expect(anchors(support)).toEqual([
    "-useful-products-for-better-thermostat",
  ]);
  expect(anchors(recommendations)).toEqual([
    "what-makes-a-radiator-valve-trv-shine-with-better-thermostat",
    "recommended-trvs",
    "1-sonoff-trvzb-best-overall-zigbee-value--supports-direct-valve",
    "2-shelly-blu-trv-best-non-zigbee-direct-valve-choice",
    "3-eurotronic-spirit-zigbee-spzb0001--spirit-z-wave-zwa021",
    "4-homematicip-hmip-etrv-series--tado",
    "5-budget-tuya--saswell-sea801--sea802--ts0601--avatto-me167",
    "external-room-temperature-sensors-mandatory",
    "what-to-look-for",
    "proven-sensors",
    "window--door-contact-sensors-optional-big-energy-saver",
    "zigbee2mqtt-vs-zha--which-zigbee-integration-should-i-use",
    "recommended-starter-setups",
    "setup-1-budget-friendly--silent-sea801--sea802",
    "setup-2-direct-valve-control-eurotronic-spirit-zigbee",
  ]);
});

test.each([
  ["/support.md", paidLinks[support]],
  ["/working-devices/recommended-devices.md", paidLinks[recommendations]],
  ["/llms-full.txt", [...paidLinks[support], ...paidLinks[recommendations]]],
])("%s keeps the name of each paid link in its own line and drops the rest", (address, links) => {
  const copy = finishedSite().read(address);
  const lines = copy.split("\n").filter((line) => line.startsWith("- ")).map((line) => line.replaceAll("`", ""));
  for (const [, label = ""] of links) {
    expect(lines.filter((line) => line.replace(/\*\*/g, "").includes(label)).length).toBeGreaterThan(0);
  }
  expect(copy).not.toMatch(/^- *$/m);
  expect(copy).not.toMatch(/PaidLink|productNumber|searchTerm|Anzeige \/ paid link/);
});

test("the Markdown copy of the support page lists the five searches one per line", () => {
  const lines = finishedSite().read("/support.md").split("\n").filter((line) => line.startsWith("- "));
  expect(lines).toEqual(paidLinks[support].map(([, label]) => `- ${label}`));
});
