import { beforeAll, expect, test } from "bun:test";
import { nothing } from "lit";
import { parseFragment } from "parse5";
import german from "../../custom_components/better_thermostat/translations/de.json";
import english from "../../custom_components/better_thermostat/translations/en.json";
import { attribute, childrenOf, isElement, joinSpaces, type Element, type Node } from "../checks/page";
import { BtConfigurator } from "../src/components/Configurator";
import { inLanguage, type Language } from "../src/language/languages";

type Listener = (this: BtConfigurator) => unknown;
type Template = { strings: readonly string[]; values: readonly unknown[] };

const isTemplate = (value: unknown): value is Template => typeof value === "object" && value !== null && "strings" in value;
const isDirective = (value: unknown): value is { values: [Record<string, boolean>] } =>
  typeof value === "object" && value !== null && "_$litDirective$" in value;
const escaped = (text: string) => text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");

/** What the element renders, as HTML. A listener becomes its place in `listeners`. */
function htmlOf(value: unknown, listeners: Listener[]): string {
  if (value === nothing) return "";
  if (Array.isArray(value)) return value.map((part) => htmlOf(part, listeners)).join("");
  if (typeof value === "function") return String(listeners.push(value as Listener) - 1);
  if (isDirective(value)) return Object.entries(value.values[0]).flatMap(([name, on]) => (on ? [name] : [])).join(" ");
  if (!isTemplate(value)) return escaped(String(value));
  return value.strings
    .map((before, index) => {
      if (index === value.values.length) return before;
      const rendered = htmlOf(value.values[index], listeners);
      return before + (before.endsWith("=") ? `"${rendered}"` : rendered);
    })
    .join("");
}

const all = (nodes: Node[], matches: (element: Element) => boolean): Element[] =>
  nodes.flatMap((node) => [...(isElement(node) && matches(node) ? [node] : []), ...all(childrenOf(node), matches)]);
const withClass = (name: string) => (element: Element) => (attribute(element, "class") ?? "").split(/\s+/).includes(name);
const textNodes = (node: Node): string[] => ("value" in node ? [node.value] : childrenOf(node).flatMap(textNodes));
const textOf = (node: Node): string => joinSpaces(textNodes(node).join(""));

const parsed = new Map<string, Node[]>();

/** Parses a page once, because most visitors see the same ones on their way. */
function parse(page: string): Node[] {
  const nodes = parsed.get(page) ?? parseFragment(page).childNodes;
  parsed.set(page, nodes);
  return nodes;
}

/** A visitor on the page of one language, who sees and presses what the element shows. */
class Visitor {
  private readonly element = new BtConfigurator();
  private page?: { nodes: Node[]; listeners: Listener[] };

  constructor(language: Language) {
    this.element.attributeChangedCallback("language", null, language);
  }

  private look(): { nodes: Node[]; listeners: Listener[] } {
    const listeners: Listener[] = [];
    return (this.page ??= { nodes: parse(htmlOf(this.element.render(), listeners)), listeners });
  }

  sees(name: string): string[] {
    return all(this.look().nodes, withClass(name)).map(textOf);
  }

  links(): string[] {
    return all(this.look().nodes, ({ tagName }) => tagName === "a").map((link) => attribute(link, "href") ?? "");
  }

  /** Every text on the page, and every one that only a screen reader says. */
  reads(): string[] {
    const { nodes } = this.look();
    const spoken = all(nodes, (element) => attribute(element, "aria-label") !== undefined).map((element) => attribute(element, "aria-label")!);
    return [...nodes.flatMap(textNodes).map(joinSpaces), ...spoken].filter((text) => /\p{L}/u.test(text));
  }

  async press(name: string, place = 0): Promise<void> {
    const { nodes, listeners } = this.look();
    const button = all(nodes, withClass(name))[place];
    if (!button) throw new Error(`There is no .${name} number ${place} to press.`);
    await listeners[Number(attribute(button, "@click"))]!.call(this.element);
    this.page = undefined;
  }
}

/** The place of each answer in its step, and the places of the extras that are switched on. */
interface Choice {
  answers: readonly number[];
  extras: readonly number[];
}

/** What a visitor gets for their answers, on the page and in the clipboard. */
interface Result {
  sees: Record<"setting-field" | "setting-pill" | "setting-hint" | "verdict-value" | "verdict-alt" | "why-text" | "checklist", string[]>;
  links: string[];
  reads: string[];
  copied: string;
}

let clipboard: (text: string) => Promise<void>;
Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: (text: string) => clipboard(text) } });

async function atTheResult(language: Language, { answers, extras }: Choice): Promise<Visitor> {
  const visitor = new Visitor(language);
  for (const answer of answers) await visitor.press("option-card", answer);
  for (const extra of extras) await visitor.press("option-card", extra);
  await visitor.press("btn-primary");
  return visitor;
}

async function resultOf(language: Language, choice: Choice): Promise<Result> {
  const visitor = await atTheResult(language, choice);
  let copied = "";
  clipboard = async (text) => void (copied = text);
  await visitor.press("btn-primary");
  const seen = (name: string) => visitor.sees(name);
  return {
    sees: {
      "setting-field": seen("setting-field"),
      "setting-pill": seen("setting-pill"),
      "setting-hint": seen("setting-hint"),
      "verdict-value": seen("verdict-value"),
      "verdict-alt": seen("verdict-alt"),
      "why-text": seen("why-text"),
      checklist: seen("checklist"),
    },
    links: visitor.links(),
    reads: visitor.reads(),
    copied,
  };
}

const optionCounts = [6, 5, 6, 3, 4];
const extraCount = 8;
const combinations = optionCounts.reduce((product, count) => product * count, 1);

/** The answers behind a number, as digits of a number whose places count to 6, 5, 6, 3 and 4. */
function choiceNumber(number: number): Choice {
  let rest = number;
  const answers = optionCounts.map((count) => {
    const answer = rest % count;
    rest = Math.floor(rest / count);
    return answer;
  });
  const switches = (number * 37) % 2 ** extraCount;
  return { answers, extras: Array.from({ length: extraCount }, (_, extra) => extra).filter((extra) => switches & (1 << extra)) };
}

/** 29 shares no divisor with the option counts, so steps of 29 mix every answer with many others. */
const sample = Array.from({ length: Math.ceil(combinations / 29) }, (_, index) => choiceNumber(index * 29));
const pairs: { choice: Choice; en: Result; de: Result }[] = [];
const onTheWay: Record<Language, string[]> = { en: [], de: [] };

/** Everything that a visitor reads before the result, also after they went back to an answered step. */
async function textsOfTheSteps(language: Language): Promise<string[]> {
  const visitor = new Visitor(language);
  const texts: string[] = [];
  for (const _ of optionCounts) {
    texts.push(...visitor.reads());
    await visitor.press("option-card");
  }
  texts.push(...visitor.reads());
  await visitor.press("step-pill");
  return [...texts, ...visitor.reads()];
}

beforeAll(async () => {
  for (const language of ["en", "de"] as const) onTheWay[language] = await textsOfTheSteps(language);
  for (const choice of sample) pairs.push({ choice, en: await resultOf("en", choice), de: await resultOf("de", choice) });
}, 60_000);

const settingsIn = ({ config }: typeof english): Record<string, string> => ({ ...config.step.user.data, ...config.step.advanced.data });
const optionsIn = ({ selector, entity }: typeof english): Record<string, string> => ({
  ...selector.calibration_output.options,
  ...selector.calibration_mode.options,
  ...Object.fromEntries(Object.entries(selector.mpc_v2_plant_preset.options).map(([key, name]) => [`room_${key}`, name])),
  ...Object.fromEntries(Object.entries(selector.presets.options).map(([key, name]) => [`preset_${key}`, name])),
  ...Object.fromEntries(Object.entries(selector.target_temp_step.options).map(([key, name]) => [`step_${key}`, name])),
  valve_max_opening: entity.number.valve_max_opening_no_trv.name,
  pause_learning: entity.switch.pause_learning.name,
});

/** Every name of the integration in English, with the one that a German visitor sees in its place. */
const settingNames = new Map(Object.entries(settingsIn(english)).map(([key, name]) => [name, settingsIn(german as typeof english)[key]!]));
const optionNames = new Map(Object.entries(optionsIn(english)).map(([key, name]) => [name, optionsIn(german as typeof english)[key]!]));
const names = [...settingNames, ...optionNames];

const isWordCharacter = (character = " ") => /[\p{L}\p{N}]/u.test(character);

/** Whether a text holds a name as words of its own. "Home Assistant" is no preset Home. */
function namesIt(text: string, name: string): boolean {
  const plain = text.replaceAll("Home Assistant", "HA");
  const at = plain.indexOf(name);
  return at >= 0 && !isWordCharacter(plain[at - 1]) && !isWordCharacter(plain[at + name.length]);
}

test("the questions and their answers are the same in both languages", async () => {
  const visitors = { en: new Visitor("en"), de: new Visitor("de") };
  const counts = { en: [] as number[], de: [] as number[] };
  for (const language of ["en", "de"] as const) {
    for (const _ of optionCounts) {
      counts[language].push(visitors[language].sees("option-title").length);
      await visitors[language].press("option-card");
    }
    counts[language].push(visitors[language].sees("option-title").length);
  }
  expect(counts.en).toEqual([...optionCounts, extraCount]);
  expect(counts.de).toEqual(counts.en);
});

test("a setting carries the name that Home Assistant shows, in both languages", () => {
  for (const { en, de } of pairs) {
    const fields = en.sees["setting-field"];
    expect(fields.length).toBeGreaterThan(5);
    const parts = fields.map((field) => field.split(" / "));
    expect(parts.flat().filter((name) => !settingNames.has(name))).toEqual([]);
    expect(de.sees["setting-field"]).toEqual(parts.map((field) => field.map((name) => settingNames.get(name)!).join(" / ")));
  }
});

test("both languages recommend the same options, under the names that Home Assistant shows", () => {
  for (const { choice, en, de } of pairs) {
    for (const part of ["setting-pill", "verdict-value", "verdict-alt", "setting-hint", "why-text", "checklist"] as const) {
      expect(de.sees[part].length).toBe(en.sees[part].length);
      en.sees[part].forEach((text, index) => {
        const missing = names.filter(([name, translated]) => namesIt(text, name) && !de.sees[part][index]!.includes(translated));
        expect({ choice, part, text, missing }).toEqual({ choice, part, text, missing: [] });
      });
    }
    const [type, mode] = en.sees["verdict-value"];
    expect(de.sees["verdict-value"]).toEqual([optionNames.get(type!)!, optionNames.get(mode!)!]);
  }
});

const textsIn = (language: Language): string[] => [
  ...new Set([...onTheWay[language], ...pairs.flatMap((pair) => [...pair[language].reads, ...pair[language].copied.split("\n")])]),
];
const germanTexts = (): string[] => textsIn("de");

const numbersIn = (text: string, point: string) =>
  (text.match(/\d+(?:[.,]\d+)?/g) ?? []).map((number) => number.replace(point, ".")).sort();

test("every recommended value holds the same numbers, with a decimal comma in German", () => {
  for (const { en, de } of pairs) {
    expect(de.sees["setting-pill"].map((value) => numbersIn(value, ","))).toEqual(en.sees["setting-pill"].map((value) => numbersIn(value, ".")));
  }
  expect(germanTexts().filter((text) => /\d\.\d+\s*(?:–|°|K\b)/.test(text))).toEqual([]);
});

const shortNames = ["Screen", "Controller", "Time Based", "(AI)", "Direct Valve", "MPC Predictive", "Summer Mode"];

test("no German text uses an English name of a setting or an option", () => {
  const untranslated = [...names.filter(([name, translated]) => name !== translated).map(([name]) => name), ...shortNames];
  const found = germanTexts().flatMap((text) => untranslated.filter((name) => namesIt(text, name)).map((name) => `${name}: ${text}`));
  expect(found).toEqual([]);
});

/** Product names, identifiers and words that German borrows. */
const sameInBothLanguages = [
  "0–100 %",
  "Boost",
  "Eco",
  "Eco, Comfort",
  "Extras & v2",
  "Extras & v2:",
  "HomematicIP / OpenCCU",
  "HomematicIP / OpenCCU (868 MHz)",
  "Ideal",
  "Shelly BLU TRV",
  "TRV & Integration",
  "TRV & Integration:",
  "TRVZB",
  "BHT-002",
  "TS0601",
  "auto",
  "heat",
  "invalid_valve_calibration",
  "select.<trv>_temperature_offset",
  "switch.<room>_pause_learning",
];
const isMeasure = (text: string) => /^[\d\s:.,~–()/]*(?:(?:min|s|°C|°F|%)[\d\s:.,~–()/]*)+$/.test(text);

test("nothing that a visitor sees or hears stays in English", () => {
  const en = new Set(textsIn("en"));
  const shared = germanTexts().filter((text) => en.has(text) && /\p{L}/u.test(text));
  expect(shared.filter((text) => !isMeasure(text) && !sameInBothLanguages.includes(text)).sort()).toEqual([]);
  expect([...en, ...germanTexts()].filter((text) => /undefined|\[object/.test(text))).toEqual([]);
});

test("a German link leads to the German page of the English one", () => {
  const links = pairs.flatMap(({ en }) => en.links);
  expect(new Set(links).size).toBeGreaterThan(3);
  expect(pairs.flatMap(({ de }) => de.links)).toEqual(links.map((address) => inLanguage("de", address)));
});

test("the copied checklist holds every setting with its value, and one line per tip", () => {
  for (const { en, de } of pairs) {
    for (const { sees, copied } of [en, de]) {
      const rows = copied.split("\n").filter((line) => line.startsWith("- "));
      sees["setting-field"].forEach((field, index) => {
        expect(rows[index]).toBe(`- ${field.replace(/\.$/, "")}: ${sees["setting-pill"][index]}`);
      });
    }
    expect(de.copied.split("\n").length).toBe(en.copied.split("\n").length);
  }
});

/** The places of the answers whose English texts begin like this. */
async function placesIn(starts: readonly string[]): Promise<number[]> {
  const visitor = new Visitor("en");
  const places: number[] = [];
  for (const start of starts) {
    places.push(visitor.sees("option-title").findIndex((title) => title.startsWith(start)));
    await visitor.press("option-card", places.at(-1));
  }
  return places;
}

test.each([
  [["Zigbee2MQTT", "Single Open", "Living Room", "Standard Battery", "Balanced"], "local_calibration_based", "heating_power_calibration", "tpi_calibration", "0.3"],
  [["Zigbee2MQTT", "Covered", "Bedroom", "Standard Battery", "Balanced"], "target_temp_based", "tpi_calibration", "heating_power_calibration", "0.3"],
  [["Zigbee2MQTT", "Single Open", "Kitchen", "Fast", "Tightest"], "local_calibration_based", "pid_calibration", "tpi_calibration", "0.3"],
  [["ZHA", "Single Open", "Cold", "Standard Battery", "Balanced"], "target_temp_based", "fix_calibration", "heating_power_calibration", "0.3"],
  [["Keep Native", "Underfloor", "Modern", "Coarse", "Fastest"], "target_temp_based", "default", "tpi_calibration", "0.5"],
  [["HomematicIP", "Single Open", "Living Room", "Coarse", "Balanced"], "local_calibration_based", "tpi_calibration", "heating_power_calibration", "0.3"],
  [["Direct-Valve", "Multiple", "Living Room", "Fast", "Maximum Battery"], "direct_valve_based", "tpi_calibration", "mpc_v2_calibration", "0.3"],
  [["Direct-Valve", "Underfloor", "Living Room", "Fast", "Tightest"], "direct_valve_based", "mpc_v2_calibration", "room_large_room", "0.5"],
  [["Shelly BLU", "Oversized", "Kitchen", "Fast", "Tightest"], "direct_valve_based", "mpc_v2_calibration", "room_small_room", "0.2"],
  [["Shelly BLU", "Single Open", "Living Room", "Coarse", "Balanced"], "direct_valve_based", "mpc_v2_calibration", "room_auto", "0.3"],
  [["Shelly BLU", "Single Open", "Living Room", "Coarse", "Fastest"], "direct_valve_based", "mpc_v2_calibration", "room_medium_room", "0.3"],
] as const)("the answers %j lead to %s and %s in both languages", async (answers, type, mode, besideMode, tolerance) => {
  const choice = { answers: await placesIn(answers), extras: [] };
  for (const [language, translations, degrees] of [["en", english, tolerance], ["de", german, tolerance.replace(".", ",")]] as const) {
    const visitor = await atTheResult(language, choice);
    const options = optionsIn(translations as typeof english);
    expect(visitor.sees("verdict-value")).toEqual([options[type]!, options[mode]!]);
    expect(visitor.sees("verdict-alt")[1]).toEndWith(`: ${options[besideMode]!}`);
    expect(visitor.sees("setting-pill")[0]).toStartWith(`${degrees} °C (`);
  }
});

test("the English checklist is the one that visitors have copied so far", async () => {
  const { copied } = await resultOf("en", { answers: await placesIn(["HomematicIP", "Multiple", "Compact", "Coarse", "Maximum Battery"]), extras: [0, 1, 2, 3, 4, 5, 6, 7] });
  expect(copied.split("\n")).toEqual([
    "Better Thermostat 2.0 — Recommended Room Configuration",
    "======================================================",
    "",
    "Screen 1 (Room, Sensors & Presets):",
    "- The cooling device (optional): Select your AC climate.* entity",
    "- Tolerance, to prevent the thermostat from turning on and off too often: 0.3 °C (~0.5 °F)",
    "- Window sensor: Select your window sensor or group",
    "- Delay before the thermostat should turn off when the window is opened: 00:02:00 (2 min)",
    "- Delay before the thermostat should turn on when the window is closed: 00:03:00 (3 min)",
    "- Door sensor: Select your door sensor or group",
    "- Delay before the thermostat should turn off when the door is opened: 00:02:30 (2 min 30 s)",
    "- Delay before the thermostat should turn on when the door is closed: 00:01:30 (1 min 30 s)",
    "- Outdoor temperature sensor / Weather entity to get the outdoor temperature: Select your outdoor sensor or weather entity",
    "- The outdoor temperature when the thermostat should turn off: 17 °C (~63 °F)",
    "- Availability guard: Select circuit power switch / binary_sensor",
    "- Grace period after the availability guard turns on: 00:02:00 (2 min)",
    "- Enabled Presets: Eco, Comfort, Sleep, Away, Boost",
    "- Target temperature step: 0.5 °C (or Auto)",
    "",
    "Screen 2 (Per-TRV Hardware & Algorithm):",
    "- Calibration type: Offset Based",
    "- Calibration mode: TPI Controller",
    "- Overheating protection?: On",
    "- If you use HomematicIP, you should enable this to slow down the requests to prevent the duty cycle: On",
    "- Ignore all inputs on the TRV like a child lock: On",
    "- If your thermostat has no own maintenance mode, you can use this one: Off",
    "",
    "Post-Setup Checklist:",
    "- HomematicIP / OpenCCU: Un-ignore select.<trv>_temperature_offset for Offset Based, or use Target Temperature Based.",
    "- Multi-TRV Room: Select all TRVs in \"The real thermostat\" on Screen 1; Screen 2 repeats once per TRV.",
    "- Pause Learning: Automate switch.<room>_pause_learning during wood-stove heat or boiler DHW pauses.",
    "- Schedules: Configure preset temperatures on the device page and drive them via Weekly Schedule / Presence blueprints.",
    "- Multiple window/door sensors: Combine via a Home Assistant Binary sensor group Helper (All entities = Off).",
  ]);
});

test("the copied checklist reads as German", async () => {
  const { copied } = await resultOf("de", { answers: await placesIn(["Zigbee2MQTT", "Single Open", "Living Room", "Standard Battery", "Balanced"]), extras: [] });
  expect(copied.split("\n").slice(0, 7)).toEqual([
    "Better Thermostat 2.0: empfohlene Konfiguration für den Raum",
    "============================================================",
    "",
    "Seite 1 (Raum, Sensoren & Presets):",
    "- Toleranz, um zu verhindern, dass das Thermostat zu oft ein- und ausgeschaltet wird: 0,3 °C (~0,5 °F)",
    "- Aktivierte Presets: Eco, Komfort",
    "- Solltemperatur-Schritt: Automatisch",
  ]);
});

test.each([
  ["en", "Checklist copied to clipboard.", "Could not access clipboard."],
  ["de", "Checkliste in die Zwischenablage kopiert.", "Kein Zugriff auf die Zwischenablage."],
] as const)("in %s the copy button says whether it worked", async (language, done, failed) => {
  const visitor = await atTheResult(language, sample[0]!);
  clipboard = async () => undefined;
  await visitor.press("btn-primary");
  expect(visitor.sees("copy-status")).toEqual([done]);
  clipboard = () => Promise.reject(new DOMException("denied", "NotAllowedError"));
  await visitor.press("btn-primary");
  expect(visitor.sees("copy-status")).toEqual([failed]);
});
