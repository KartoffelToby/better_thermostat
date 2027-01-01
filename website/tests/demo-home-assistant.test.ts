import { expect, test } from "bun:test";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { called, homeAssistant, thermostat } from "../src/demo/home-assistant";
import { evening, openWindow, setPreset } from "../src/demo/living-room";
import { finishedSite } from "./site";

const home = homeAssistant(() => undefined, "en");
const attributes = (room = evening) => home(room).states[thermostat]!.attributes;

test("the card sees the room as a Better Thermostat entity", () => {
  expect(attributes()).toMatchObject({ temperature: 21, current_temperature: 19, hvac_action: "heating", call_for_heat: true });
  expect(attributes(openWindow(evening, true))).toMatchObject({ window_open: true, hvac_action: "idle" });
  expect(attributes(setPreset(evening, "away"))).toMatchObject({ preset_mode: "away", temperature: 16 });
});

test("what the card asks for changes the room", () => {
  expect(called(evening, "set_temperature", { temperature: 22.5 }).target).toBe(22.5);
  expect(called(evening, "set_preset_mode", { preset_mode: "boost" }).preset).toBe("boost");
  expect(called(evening, "set_hvac_mode", { hvac_mode: "off" }).action).toBe("off");
  expect(called(called(evening, "turn_off", {}), "turn_on", {}).mode).toBe("heat");
  expect(called(evening, "something_else", {})).toBe(evening);
});

test("Home Assistant hands the calls of the card on", async () => {
  const calls: unknown[] = [];
  await homeAssistant((service, data) => calls.push([service, data]), "en")(evening).callService("climate", "set_temperature", { temperature: 20 });
  expect(calls).toEqual([["set_temperature", { temperature: 20 }]]);
});

test("numbers and words read as in Home Assistant", () => {
  const { formatEntityAttributeValue, formatEntityState, states } = home(evening);
  const entity = states[thermostat]!;
  expect(formatEntityAttributeValue(entity, "current_temperature")).toBe("19.0 °C");
  expect(formatEntityAttributeValue(entity, "hvac_action")).toBe("Heating");
  expect(formatEntityState(entity)).toBe("Heat");
});

test("the card speaks German on a German page", () => {
  const { formatEntityAttributeValue, formatEntityState, language, locale, states } = homeAssistant(() => undefined, "de")(evening);
  const entity = states[thermostat]!;
  expect([language, locale.language]).toEqual(["de", "de"]);
  expect(entity.attributes.friendly_name).toBe("Wohnzimmer");
  expect(formatEntityAttributeValue(entity, "current_temperature")).toBe("19,0 °C");
  expect(formatEntityAttributeValue(entity, "hvac_action")).toBe("Heizt");
  expect(formatEntityState(entity)).toBe("Heizen");
});

test("the site ships the original cards and the original dial", () => {
  const cards = join(finishedSite().directory, "cards");
  const code = (file: string) => (existsSync(join(cards, file)) ? readFileSync(join(cards, file), "utf8") : "");
  for (const name of ["better-thermostat-normal", "better-thermostat-mini"]) expect(code("better-thermostat-ui-card.min.js")).toContain(name);
  expect(code("home-assistant-dial.min.js")).toContain("ha-control-circular-slider");
  expect(code("home-assistant-dial.min.js")).not.toContain("dev mode");
});
