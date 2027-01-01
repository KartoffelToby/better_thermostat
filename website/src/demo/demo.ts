import { placeCard, type CardSize, type DashboardCard } from "./card";
import { called, homeAssistant } from "./home-assistant";
import { after, evening, openWindow, setOutdoor, setPreset, type LivingRoom, type Preset } from "./living-room";
import type { RoomModel } from "../diorama/diorama";
import "../diorama/diorama";
import type { Touchable } from "../diorama/view";
import { pageLanguage } from "../language/page-language";

const minutesPerSecond = 5;
const ticksPerSecond = 4;
/** How long the page has to stand still before the room goes on. */
const millisecondsOfRest = 200;
const littleRoom = matchMedia("(max-width: 63.99rem), (max-aspect-ratio: 5/4), (max-height: 43rem), (max-width: 75rem) and (max-height: 50rem)");

/** What a tap on a thing in the model does. The buttons beside it do the same. */
const reactions: Record<Touchable, DOMStringMap> = { window: { window: "true" }, radiator: { preset: "boost" }, lamp: { preset: "sleep" } };

/** A button beside the model opens the window or selects a preset. Pressed again, it takes that back. */
const isOn = (room: LivingRoom, { preset }: DOMStringMap): boolean => (preset ? room.preset === preset : room.windowOpen);

function pressed(room: LivingRoom, moment: DOMStringMap): LivingRoom {
  const on = isOn(room, moment);
  return moment.preset ? setPreset(room, on ? "none" : (moment.preset as Preset)) : openWindow(room, !on);
}

/** The demo at the top of the home page: the visitor turns the card, and the model of the room follows. */
class CardDemo extends HTMLElement {
  private readonly place = this.querySelector<HTMLElement>("[data-part=card]")!;
  private readonly outdoor = this.querySelector<HTMLInputElement>("[name=outdoor]")!;
  private readonly degrees = this.querySelector<HTMLElement>("[data-part=outdoor]")!;
  private readonly moments = [...this.querySelectorAll<HTMLButtonElement>(".moments button")];
  private readonly models = document.querySelectorAll<RoomModel>("bt-diorama");
  private readonly home = homeAssistant((service, data) => this.change((room) => called(room, service, data)), pageLanguage());
  private room = evening;
  private card: DashboardCard | undefined;
  private clock = 0;
  private pause = 0;
  private inSight = false;
  private sight: IntersectionObserver | undefined;

  connectedCallback(): void {
    for (const moment of this.moments) moment.addEventListener("click", () => this.change((room) => pressed(room, moment.dataset)));
    for (const model of this.models) model.addEventListener("tapped", this.react);
    this.outdoor.addEventListener("input", () => this.change((room) => setOutdoor(room, this.outdoor.valueAsNumber)));
    for (const choice of this.querySelectorAll<HTMLInputElement>("[name=size]")) {
      choice.addEventListener("change", () => void this.showCard(choice.value as CardSize));
    }
    this.sight = new IntersectionObserver((entries) => {
      this.inSight = entries.at(-1)!.isIntersecting;
      this.run();
    });
    this.sight.observe(this);
    addEventListener("scroll", this.wait, { passive: true });
    void this.showCard(this.firstSize());
  }

  disconnectedCallback(): void {
    this.sight?.disconnect();
    removeEventListener("scroll", this.wait);
    for (const model of this.models) model.removeEventListener("tapped", this.react);
    clearTimeout(this.pause);
    this.rest();
  }

  private readonly react = (event: Event): void => {
    this.change((room) => pressed(room, reactions[(event as CustomEvent<Touchable>).detail]));
  };

  /** Drawing the card again costs a phone more time than there is between two pictures of a smooth scroll. */
  private readonly wait = (): void => {
    if (!this.inSight) return;
    this.rest();
    clearTimeout(this.pause);
    this.pause = window.setTimeout(() => this.run(), millisecondsOfRest);
  };

  private firstSize(): CardSize {
    const size = littleRoom.matches ? "mini" : "normal";
    this.querySelector<HTMLInputElement>(`[value=${size}]`)!.checked = true;
    return size;
  }

  private async showCard(size: CardSize): Promise<void> {
    try {
      this.card = await placeCard(size, this.place, this.home(this.room));
      this.classList.add("ready");
      this.show();
    } catch (reason) {
      console.warn("The card could not be loaded.", reason);
      this.hidden = true;
    }
  }

  private run(): void {
    this.rest();
    if (!this.inSight) return;
    this.clock = window.setInterval(() => this.change((room) => after(room, minutesPerSecond / ticksPerSecond)), 1000 / ticksPerSecond);
  }

  private rest(): void {
    clearInterval(this.clock);
  }

  private change(how: (room: LivingRoom) => LivingRoom): void {
    this.room = how(this.room);
    this.show();
  }

  private show(): void {
    if (this.card) this.card.hass = this.home(this.room);
    this.degrees.textContent = `${this.room.outdoor} °C`;
    for (const moment of this.moments) moment.setAttribute("aria-pressed", String(isOn(this.room, moment.dataset)));
    for (const model of this.models) model.show(this.room);
  }
}

customElements.define("bt-demo", CardDemo);
