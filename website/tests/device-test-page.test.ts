import { expect, test } from "bun:test";
import { finishedSite } from "./site";

const page = "/working-devices/device-test/";
const list = "/working-devices/works-with/";
const form = "https://github.com/KartoffelToby/better_thermostat/issues/new?template=device_test.yml";
const script = "https://github.com/KartoffelToby/better_thermostat/blob/master/scripts/judge_device_test.py";

const read = (address: string) => finishedSite().read(address);
const mainOf = (address: string) => /<main[\s\S]*<\/main>/.exec(read(address))?.[0] ?? "";

function textsOf(html: string, selector: string): string[] {
  const texts: string[] = [];
  new HTMLRewriter()
    .on(selector, {
      element: () => void texts.push(""),
      text: (chunk) => void (texts[texts.length - 1] += chunk.text),
    })
    .transform(html);
  return texts.map((text) => text.replace(/\s+/g, " ").trim());
}

const textOfMain = () => textsOf(mainOf(page), "main")[0] ?? "";

test("the page lists the steps of a device test in order", () => {
  const steps = textsOf(mainOf(page), ".sl-markdown-content > ol > li");
  const expected = [
    /Better Thermostat 2\.1\.0 or newer/,
    /one calibration type/i,
    /seven days/,
    /at least 10 minutes/,
    /change the target temperature once/i,
    /Download diagnostics/,
    /form/,
  ];
  expect(steps).toHaveLength(expected.length);
  steps.forEach((step, index) => expect(step).toMatch(expected[index]!));
});

test.each([
  "day four, five or six",
  "without frost",
  "day eight or nine",
  "both times",
  "public",
  "entity and room names",
  "when somebody was at home",
])("the page tells the tester about: %s", (statement) => {
  expect(textOfMain()).toContain(statement);
});

test.each(["Zigbee2MQTT", "ZHA", "Matter", "Shelly"])("the page says how to read the firmware in %s", (name) => {
  expect(textsOf(mainOf(page), "h3")).toContain(name);
});

test("the list page, the device test page and the form are linked", () => {
  expect(mainOf(list)).toContain(`href="${page}"`);
  expect(mainOf(page)).toContain(`href="${list}"`);
  expect(mainOf(page)).toContain(`href="${form}"`);
});

test("the page names the limits only by linking the script", () => {
  expect(mainOf(page)).toContain(`href="${script}"`);
  expect(textOfMain()).toContain("see the script");
  expect(textOfMain()).not.toMatch(/\d\s?%|writes per day/i);
});

test("the page has its address, its Markdown copy and its place after the list pages", () => {
  expect(read(page)).toContain(`<link rel="canonical" href="https://better-thermostat.org${page}"`);
  expect(read("/working-devices/device-test.md")).toStartWith("# ");
  const sidebar = [...read("/llms.txt").matchAll(/\/working-devices\/([a-z-]+)\.md/g)].map(([, name]) => name);
  expect(sidebar).toEqual(["works-with", "compatibility", "recommended-devices", "device-test"]);
});
