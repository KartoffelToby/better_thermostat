import type { Size } from "../story/framing";
import type { Mood } from "./mood";
import type { Angle } from "./turn";
import type { Touchable } from "./view";

interface Point {
  x: number;
  y: number;
}

/** What the page tells the model that runs beside it. */
export type ToTheModel =
  | { kind: "start"; canvas: OffscreenCanvas; box: Size; sharpness: number; lightSide?: number; calm: boolean; mood: Mood }
  | { kind: "resize"; box: Size; sharpness: number }
  | { kind: "run"; on: boolean }
  | { kind: "mood"; mood: Mood }
  | { kind: "hand"; does: "grab" | "release" }
  /** Both ways are shares of the width of the picture. */
  | { kind: "drag"; way: Point }
  | { kind: "home"; on: boolean }
  /** Asks what stands at a point of the canvas. */
  | { kind: "point"; at: Point | undefined; taps: boolean };

export type FromTheModel =
  | { kind: "ready" }
  /** The model stands as the film begins. */
  | { kind: "home" }
  /** The model has turned, and the labels have to follow. */
  | { kind: "turned"; angle: Angle }
  | { kind: "failed"; reason: string }
  | { kind: "over" | "tapped"; thing: Touchable | undefined };
