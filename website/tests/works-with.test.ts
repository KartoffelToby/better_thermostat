import { beforeAll, expect, test } from "bun:test";
import { siteWithoutRecords } from "./device-file";
import { finishedSite } from "./site";

const address = "/working-devices/works-with/";

/** The visible text of each cell, row by row, with the spaces of the source joined. */
function rows(html: string): string[][] {
  const table: string[][] = [];
  new HTMLRewriter()
    .on("table.devices tbody tr", { element: () => void table.push([]) })
    .on("table.devices tbody tr > *", {
      element: () => void table.at(-1)?.push(""),
      text(chunk) {
        const row = table.at(-1);
        if (row) row[row.length - 1] += chunk.text;
      },
    })
    .transform(html);
  return table.map((row) => row.map((cell) => cell.replace(/\s+/g, " ").trim()));
}

// Written by hand on 27 December 2026 from the quirk modules, their aliases,
// Zigbee2MQTT's and ZHA's device definitions and the list this page replaces.
// A device added later needs no line here.
const devices = [
  ["Aqara Radiator Thermostat W600", "Zigbee2MQTT, Matter"],
  ["Aqara Smart Radiator Thermostat E1", "Zigbee2MQTT, ZHA"],
  ["Avatto ME167", "Zigbee2MQTT"],
  ["Bosch Radiator Thermostat II", "Zigbee2MQTT, ZHA"],
  ["Bosch Room Thermostat II", "Zigbee2MQTT, ZHA"],
  ["Bosch Room Thermostat II 230V", "Zigbee2MQTT, ZHA"],
  ["Danfoss Ally", "Zigbee2MQTT, ZHA"],
  ["Eurotronic Comet Zigbee", "Zigbee2MQTT, ZHA"],
  ["Eurotronic Spirit Z", "Z-Wave JS"],
  ["Eurotronic Spirit Zigbee", "Zigbee2MQTT, ZHA"],
  ["Eurotronic STELLA Z", "Z-Wave JS"],
  ["Eve Thermo", "HomeKit Device"],
  ["IKEA LILJEBAGGE", "Matter"],
  ["Kasa KE100", "Matter"],
  ["Moes BHT-002", "Zigbee2MQTT"],
  ["Nous H1Z", "Zigbee2MQTT, ZHA"],
  ["Saswell SEA801 / SEA802", "Zigbee2MQTT, ZHA"],
  ["Shelly BLU TRV", "Shelly"],
  ["Shelly TRV (Gen1)", "Shelly"],
  ["Sonoff TRV-ZBT", "Zigbee2MQTT, ZHA"],
  ["Sonoff TRVZB", "Zigbee2MQTT, ZHA"],
  ["TermoWeb Electric radiator", "TermoWeb"],
  ["Tink Basics TRV", "Matter"],
  ["Tuya TS0601", "ZHA"],
  ["Tuya TS0601_thermostat", "Zigbee2MQTT"],
  ["Tuya TV02-Zigbee", "Zigbee2MQTT"],
];

let site: ReturnType<typeof siteWithoutRecords>;
beforeAll(() => {
  site = siteWithoutRecords();
}, 120_000);

test("the page lists each model once with its integrations, by manufacturer and model", () => {
  const listed = rows(site.read(address)).map(([device, integrations]) => [device, integrations]);
  const known = new Set(devices.map(([device]) => device));
  expect(listed.filter(([device]) => known.has(device))).toEqual(devices);
  expect(new Set(listed.map(([device]) => device)).size).toBe(listed.length);
});

test("a row names the other names of the model and the model IDs Home Assistant shows", () => {
  const ally = rows(site.read(address)).find(([device]) => device === "Danfoss Ally");
  expect(ally?.[2]).toBe("Popp 701721, Hive UK7004240");
  expect(ally?.[3]).toBe(
    "014G2461, 014G2463, 701721, UK7004240, eTRV0100, eTRV0101, eTRV0103, eT093WRO, eT093WRG, TRV001, TRV003",
  );
});

test("the page is the first entry of the group Hardware & Compatibility", () => {
  const html = finishedSite().read("/support/");
  const group = html.slice(html.indexOf("Hardware &amp; Compatibility"));
  expect(/<a href="([^"]+)"/.exec(group)?.[1]).toBe(address);
});
