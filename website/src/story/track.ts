import notes from "./film/track.json";
import type { PinPlace } from "./pins";
import type { ChapterName } from "./timeline";

/** Where a place in the room is seen in every frame of a shot, as shares of the picture from its left top corner. */
export interface Way {
  x: readonly number[];
  y: readonly number[];
}

interface Notes {
  /** The middle of the square picture for phones, as a share of the width. */
  focus: number;
  /** How warm it is on the sofa in every frame. */
  sofa: readonly number[];
  /** Only the places that a label of this chapter points at. */
  places: Partial<Record<PinPlace, Way>>;
}

/** What `scene/film.py` has written down about every shot. */
export const track = notes as Record<ChapterName, Notes>;

export function wayOf(chapter: ChapterName, place: PinPlace): Way {
  const way = track[chapter].places[place];
  if (!way) throw new Error(`The film does not say where "${place}" is in "${chapter}". Run scene/pack.ts.`);
  return way;
}
