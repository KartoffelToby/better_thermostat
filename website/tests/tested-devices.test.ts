import { beforeAll, describe, expect, test } from "bun:test";
import { deviceFile, siteWithoutRecords } from "./device-file";
import { passedTest, tado, withdrawal } from "./made-up";
import { buildSite } from "./site";

const page = "/working-devices/works-with/";
const copies = ["/working-devices/works-with.md", "/llms-full.txt"];
const badge = "Works with Better Thermostat";
const issues = "https://github.com/KartoffelToby/better_thermostat/issues";

const valve = (model: string, integrations = ["mqtt"]) => ({
  manufacturer: "Acme",
  model,
  model_ids: [model.toUpperCase().replace(" ", "-")],
  integrations,
});
const zigbeeTest = (fields = {}) => passedTest({ integration: "mqtt", ...fields });
const firmwareWithMarkup = "91.0 <img src=x onerror=alert(1)>";
const reasonWithMarkup = "Shut.\n\n## A heading `<script>alert(2)</script>` [link](https://evil.example)";

const devices = [
  { ...valve("Valve Two"), tests: [zigbeeTest()], withdrawals: [withdrawal({ integration: "mqtt", reason: reasonWithMarkup })] },
  { ...tado, tests: [passedTest()] },
  {
    ...valve("Valve One", ["mqtt", "zha"]),
    other_names: ["Globex 100"],
    tests: [
      zigbeeTest({ issue: `${issues}/13` }),
      zigbeeTest({ calibration_type: "target_temp_based", firmware: firmwareWithMarkup, date: "2026-12-30" }),
    ],
  },
  valve("Valve Three"),
];

type Row = { name: string; text: string; html: string };

/** The part of a page under one heading of the second level, or nothing when the page has no such heading. */
function section(html: string, title: string): string | undefined {
  const parts = html.slice(0, html.indexOf("</main>")).split(/(?=<h2[\s>])/);
  return parts.find((part) => /<h2[^>]*>([^<]*)<\/h2>/.exec(part)?.[1] === title);
}

const head = (html: string) => html.slice(html.indexOf("<main"), html.indexOf("<h2", html.indexOf("<main")));

const joined = (text: string) => text.replace(/\s+/g, " ").trim();

function textOf(html: string): string {
  let content = "";
  new HTMLRewriter().on("*", { text: (chunk) => void (content += chunk.text ? `${chunk.text} ` : "") }).transform(
    `<div>${html}</div>`,
  );
  return joined(content);
}

const rows = (html = ""): Row[] =>
  [...html.matchAll(/<tr[^>]*>\s*<th[^>]*role="rowheader"[\s\S]*?<\/tr>/g)].map(([row]) => ({
    name: textOf(/<th[\s\S]*?<\/th>/.exec(row)?.[0] ?? ""),
    text: textOf(row),
    html: row,
  }));

const attributes = (html: string, selector: string, name: string): string[] => {
  const values: string[] = [];
  new HTMLRewriter()
    .on(selector, { element: (element) => void values.push((element.getAttribute(name) ?? "").replaceAll("&lt;", "<")) })
    .transform(html);
  return values;
};

const contents = (html: string) => attributes(html, "starlight-toc a", "href");

const integrationsOf = (html = ""): Record<string, string> =>
  Object.fromEntries(rows(html).map(({ name, html }) => [name, textOf(/<td[\s\S]*?<\/td>/.exec(html)?.[0] ?? "")]));

let built: ReturnType<typeof buildSite>;
let untested: ReturnType<typeof siteWithoutRecords>;
let onlyWithdrawn: ReturnType<typeof buildSite>;
beforeAll(() => {
  built = buildSite({ BT_DEVICES_FILE: deviceFile(devices) });
  untested = siteWithoutRecords();
  onlyWithdrawn = buildSite({ BT_DEVICES_FILE: deviceFile([devices[0]]) });
}, 300_000);

const read = () => built.site.read(page);
const works = () => rows(section(read(), badge));
const row = (name: string) => works().find((candidate) => candidate.name === name);

describe("with tested, withdrawn and untested devices", () => {
  test("each tested entry stands once in the first section, by manufacturer and model", () => {
    expect(built.output).not.toContain("is not valid");
    expect(works().map(({ name }) => name)).toEqual(["Acme Cloud Head", "Acme Valve One"]);
    expect(read().indexOf(`>${badge}</h2>`)).toBeLessThan(read().indexOf(">Built-in support</h2>"));
  });

  test("a tested row shows integration, calibration type, firmware, date and evidence", () => {
    expect(row("Acme Cloud Head")?.text).toContain(
      "Integration tado° Calibration type Offset Based Firmware 92.1 Tested 2027-01-05 Evidence Issue #12",
    );
    expect(attributes(row("Acme Cloud Head")?.html ?? "", "a", "href")).toEqual([`${issues}/12`]);
  });

  test("a row names every calibration type that was passed, the latest first", () => {
    expect(row("Acme Valve One")?.text).toContain(
      "Integration Zigbee2MQTT Calibration type Offset Based Firmware 92.1 Tested 2027-01-05 Evidence Issue #13 " +
        "Calibration type Target Temperature Based Firmware 91.0 &lt;img src=x onerror=alert(1)&gt; Tested 2026-12-30",
    );
  });

  test("a tested row keeps the other names and the model IDs, to be found by them", () => {
    expect(row("Acme Valve One")?.text).toContain("Also sold as Globex 100 Model ID in Home Assistant VALVE-ONE");
  });

  test("each tested row carries the badge as a chip, and as the icon on a narrow screen", () => {
    for (const { html } of works()) {
      expect(attributes(html, "img", "alt")).toEqual([badge]);
      expect(html.split(badge)).toHaveLength(2);
      const [chip = ""] = attributes(html, "img", "src");
      const [icon = ""] = attributes(html, "picture > source", "srcset");
      expect(attributes(html, "picture > source", "media")).toEqual(["(width < 38rem)"]);
      expect(built.site.read(chip)).toContain('viewBox="0 0 868 112"');
      expect(built.site.read(icon)).toContain('viewBox="0 0 1024 1024"');
    }
    expect(works()).toHaveLength(2);
  });

  test("the head shows the seal, says what a device test is and names the programme it is not part of", () => {
    expect(attributes(head(read()), "img", "alt")).toEqual([badge]);
    const [seal = ""] = attributes(head(read()), "img", "src");
    expect(built.site.read(seal)).toContain('viewBox="0 0 1440 1440"');
    expect(textOf(head(read()))).toContain("A device test is seven days of normal operation");
    expect(textOf(head(read()))).toContain("not part of the “Works with Home Assistant” programme");
  });

  test("every image of the page loads from the website itself", () => {
    const main = read().slice(read().indexOf("<main"), read().indexOf("</main>"));
    const sources = [...attributes(main, "img", "src"), ...attributes(main, "source", "srcset")];
    expect(sources).toHaveLength(5);
    expect(sources.filter((source) => !source.startsWith("/_astro/"))).toEqual([]);
  });

  test("a test under one integration leaves the same model under the other at built-in support", () => {
    expect(integrationsOf(section(read(), "Built-in support"))).toEqual({
      "Acme Valve One": "ZHA",
      "Acme Valve Three": "Zigbee2MQTT",
    });
  });

  test("a withdrawn entry shows date, firmware and reason, and no badge", () => {
    const [withdrawn, ...more] = rows(section(read(), "Withdrawn"));
    expect(more).toEqual([]);
    expect(withdrawn?.name).toBe("Acme Valve Two");
    expect(withdrawn?.text).toContain(
      "Integration Zigbee2MQTT Withdrawn 2027-02-10 Firmware 93.0 Reason Shut.",
    );
    expect(withdrawn?.html).not.toContain("<img");
    expect(withdrawn?.html).not.toContain(badge);
  });

  test("markup in a firmware or a reason appears as text", () => {
    expect(read()).not.toContain("<img src=x");
    expect(read()).not.toContain("<script>alert(2)");
    expect(read()).not.toContain('href="https://evil.example"');
  });

  test("the table of contents leads to each section the page shows", () => {
    expect(contents(read())).toEqual(["#_top", "#works-with-better-thermostat", "#withdrawn", "#proven-sensors", "#built-in-support"]);
  });

  test("the page does not say that nothing was tested", () => {
    expect(read()).not.toContain("No device has been tested yet");
  });

  test.each(copies)("%s points to no picture it does not show", (address) => {
    expect(built.site.read(address)).toContain("A device test is seven days of normal operation");
    expect(built.site.read(address)).not.toContain("badge above");
  });

  test.each(copies)("%s lists the same entries and statuses", (address) => {
    const copy = built.site.read(address);
    const under = (title: string) =>
      (copy.split(`\n## ${title}\n`)[1] ?? "").split("\n## ")[0]?.split("\n").filter((line) => line.startsWith("- "));
    expect(under(badge)).toEqual([
      "- `Acme Cloud Head`; integration: tado°; tested: Offset Based, firmware `92.1`, 2027-01-05, " +
        `[issue #12](${issues}/12); model IDs in Home Assistant: \`ACME-CLOUD\``,
      "- `Acme Valve One`; integration: Zigbee2MQTT; tested: Offset Based, firmware `92.1`, 2027-01-05, " +
        `[issue #13](${issues}/13); tested: Target Temperature Based, firmware \`${firmwareWithMarkup}\`, 2026-12-30, ` +
        `[issue #12](${issues}/12); also sold as: \`Globex 100\`; model IDs in Home Assistant: \`VALVE-ONE\``,
    ]);
    expect(under("Withdrawn")).toEqual([
      "- `Acme Valve Two`; integration: Zigbee2MQTT; withdrawn: 2027-02-10, firmware `93.0`; " +
        "reason: `` Shut. ## A heading `<script>alert(2)</script>` [link](https://evil.example) ``; " +
        "model IDs in Home Assistant: `VALVE-TWO`",
    ]);
    expect(under("Built-in support")?.slice(0, 2)).toEqual([
      "- `Acme Valve One`; integrations: ZHA; also sold as: `Globex 100`; model IDs in Home Assistant: `VALVE-ONE`",
      "- `Acme Valve Three`; integrations: Zigbee2MQTT; model IDs in Home Assistant: `VALVE-THREE`",
    ]);
  });
});

describe("while nothing is tested", () => {
  test("the sections are absent and the page says that no device has been tested yet", () => {
    const html = untested.read(page);
    expect(section(html, badge)).toBeUndefined();
    expect(section(html, "Withdrawn")).toBeUndefined();
    expect(rows(section(html, "Built-in support")).length).toBeGreaterThan(1);
    expect(html).toContain("No device has been tested yet.");
    expect(contents(html)).toEqual(["#_top", "#proven-sensors", "#built-in-support"]);
  });

  test.each(copies)("%s says the same", (address) => {
    const copy = untested.read(address);
    expect(copy).toContain("No device has been tested yet.");
    expect(copy).not.toContain(`## ${badge}`);
    expect(copy).not.toContain("## Withdrawn");
  });
});

describe("while the only tested entry is withdrawn", () => {
  test("only the section Withdrawn stands above the built-in support", () => {
    const html = onlyWithdrawn.site.read(page);
    expect(section(html, badge)).toBeUndefined();
    expect(rows(section(html, "Withdrawn")).map(({ name }) => name)).toEqual(["Acme Valve Two"]);
    expect(html).not.toContain("No device has been tested yet");
  });
});
