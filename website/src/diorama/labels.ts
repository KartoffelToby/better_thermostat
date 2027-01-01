import type { Words } from "../language/languages";
import type { Spot } from "./view";

interface Label {
  spot: Spot;
  tone: "cold" | "calm" | "good" | "hot";
  /** What it says, and what it says while the window is open. */
  says: readonly { value: Words; label: Words }[];
  below?: boolean;
  /** Keeps its second line while all labels show. */
  tells?: boolean;
  /** Shows only while a finger holds the model, and has no ring that waits for a mouse. */
  onlyHeld?: boolean;
}

/** The labels of the model: one for every sensor and every device of the heating. */
export const labels: readonly Label[] = [
  {
    spot: "contact",
    tone: "cold",
    says: [
      { value: { en: "Window sensor", de: "Fenstersensor" }, label: { en: "watches the window", de: "achtet auf das Fenster" } },
      { value: { en: "Window open", de: "Fenster offen" }, label: { en: "the heating pauses", de: "die Heizung pausiert" } },
    ],
  },
  { spot: "display", tone: "calm", says: [{ value: { en: "Smart display", de: "Smart Display" }, label: { en: "shows the card", de: "zeigt die Karte" } }], onlyHeld: true },
  { spot: "sensor", tone: "cold", says: [{ value: { en: "Room sensor", de: "Raumsensor" }, label: { en: "measures where you sit", de: "misst, wo du sitzt" } }], onlyHeld: true },
  { spot: "valve", tone: "good", says: [{ value: { en: "Radiator valve", de: "Heizungsventil" }, label: { en: "lets the hot water in", de: "lässt das heiße Wasser ein" } }], below: true, onlyHeld: true },
  {
    spot: "hub",
    tone: "calm",
    says: [{ value: { en: "Better Thermostat", de: "Better Thermostat" }, label: { en: "runs on Home Assistant Green", de: "auf Home Assistant Green" } }],
    below: true,
    tells: true,
  },
];
