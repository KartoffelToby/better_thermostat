import { defineElements } from "./elements";
import { runScript } from "./script";
import { thermostat, type homeAssistant } from "./home-assistant";

const scripts = ["/cards/home-assistant-dial.min.js", "/cards/better-thermostat-ui-card.min.js"];
const tags = { normal: "better-thermostat-normal-climate-card", mini: "better-thermostat-mini-climate-card" } as const;
export type CardSize = keyof typeof tags;

type HomeAssistant = ReturnType<ReturnType<typeof homeAssistant>>;

export interface DashboardCard extends HTMLElement {
  hass: HomeAssistant;
  setConfig(config: object): void;
}

let loaded: Promise<void> | undefined;

/** Loads the original cards and what they need around them. */
function loadCards(): Promise<void> {
  defineElements();
  loaded ??= scripts.reduce((before, address) => before.then(() => runScript(address)), Promise.resolve());
  return loaded;
}

/** Puts one of the cards on the page. It draws itself at once, so it gets its Home Assistant here and not later. */
export async function placeCard(size: CardSize, into: HTMLElement, hass: HomeAssistant): Promise<DashboardCard> {
  await loadCards();
  const card = document.createElement(tags[size]) as DashboardCard;
  card.setConfig({
    type: `custom:${tags[size]}`,
    entity: thermostat,
    disable_menu: true,
    disable_buttons: false,
    show_temperature_control: true,
  });
  card.hass = hass;
  into.replaceChildren(card);
  return card;
}
