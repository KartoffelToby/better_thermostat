/** The parts of the model, as `scene/live.py` names them. */
export const partNames = [
  "room", "wing", "cloth", "shade", "garden", "snow", "grass", "floor", "bricks", "leaves", "needles",
  "window", "scenery", "lantern", "glass", "wing glass", "screen", "crystal", "lights", "report", "sticker",
] as const;

export type PartName = (typeof partNames)[number];
