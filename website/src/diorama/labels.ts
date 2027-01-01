import type { Spot } from "./view";

interface Label {
  spot: Spot;
  tone: "cold" | "calm" | "good" | "hot";
  /** What it says, and what it says while the window is open. */
  says: readonly (readonly [value: string, label: string])[];
  below?: boolean;
  /** Keeps its second line while all labels show. */
  tells?: boolean;
  /** Shows only while a finger holds the model, and has no ring that waits for a mouse. */
  onlyHeld?: boolean;
}

/** The labels of the model: one for every sensor and every device of the heating. */
export const labels: readonly Label[] = [
  { spot: "contact", tone: "cold", says: [["Window sensor", "watches the window"], ["Window open", "the heating pauses"]] },
  { spot: "display", tone: "calm", says: [["Smart display", "shows the card"]], onlyHeld: true },
  { spot: "sensor", tone: "cold", says: [["Room sensor", "measures where you sit"]], onlyHeld: true },
  { spot: "valve", tone: "good", says: [["Radiator valve", "lets the hot water in"]], below: true, onlyHeld: true },
  { spot: "hub", tone: "calm", says: [["Better Thermostat", "runs on Home Assistant Green"]], below: true, tells: true },
];
