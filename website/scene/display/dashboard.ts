/**
 * The dashboard on the display in the room: the original cards of Better
 * Thermostat, one large and three small ones. `?shows=boost` says what the
 * living room does, `&language=de` what the cards speak. `scene/display.ts`
 * takes the picture.
 */
import { placeCard, type CardSize } from "../../src/demo/card";
import { homeAssistant, thermostat } from "../../src/demo/home-assistant";
import { evening, openWindow, setMode, setOutdoor, setPreset, type Display, type LivingRoom } from "../../src/demo/living-room";
import { languageOf, type Words } from "../../src/language/languages";

const wanted = new URLSearchParams(location.search);
const language = languageOf(wanted.get("language") ?? "");
document.documentElement.lang = language;

const home = homeAssistant(() => undefined, language);
const summer = 24;

const warm: LivingRoom = { ...evening, room: 21, action: "idle" };
const livingRoom: Record<Display, LivingRoom> = {
  heating: evening,
  idle: warm,
  off: setMode(warm, "off"),
  boost: setPreset(evening, "boost"),
  away: setPreset({ ...warm, room: 18.6 }, "away"),
  sleep: setPreset({ ...warm, room: 18.2 }, "sleep"),
  airing: openWindow({ ...warm, room: 20.6 }, true),
  summer: setOutdoor({ ...warm, room: summer }, summer),
};

type Others = [name: Words, room: LivingRoom][];
const usual: Others = [
  [{ en: "Bedroom", de: "Schlafzimmer" }, setPreset({ ...warm, room: 18 }, "sleep")],
  [{ en: "Bathroom", de: "Badezimmer" }, { ...evening, room: 21.6, target: 23 }],
  [{ en: "Kitchen", de: "Küche" }, { ...warm, room: 20, target: 20 }],
];
const elsewhere: Partial<Record<Display, Others>> = {
  away: usual.map(([name, room]) => [name, setPreset({ ...room, room: 18 }, "away")]),
  sleep: usual.map(([name, room]) => [name, setPreset({ ...room, room: 18.4 }, "sleep")]),
  summer: usual.map(([name, room], index) => [name, setOutdoor({ ...room, room: summer - index / 2 }, summer)]),
};

/** The stand-in for Home Assistant knows one thermostat. Here it gets the name of another room. */
function homeWith(name: string, room: LivingRoom): ReturnType<typeof home> {
  const known = home(room);
  const entity = known.states[thermostat]!;
  return { ...known, states: { [thermostat]: { ...entity, attributes: { ...entity.attributes, friendly_name: name } } } };
}

async function show(size: CardSize, into: HTMLElement, name: Words, room: LivingRoom): Promise<void> {
  const card = await placeCard(size, into, homeWith(name[language], room));
  await (card as unknown as { updateComplete: Promise<unknown> }).updateComplete;
}

const shows = (wanted.get("shows") ?? "heating") as Display;

await show("normal", document.querySelector<HTMLElement>("#living-room")!, { en: "Living room", de: "Wohnzimmer" }, livingRoom[shows]);
for (const [name, room] of elsewhere[shows] ?? usual) {
  const place = document.createElement("div");
  document.querySelector("#others")!.append(place);
  await show("mini", place, name, room);
}
document.documentElement.dataset["ready"] = "";
