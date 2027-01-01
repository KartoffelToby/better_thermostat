/** How well the device keeps up with the model, and how finely the model is drawn for that. */
export interface Pace {
  /** The share of the wished sharpness. */
  share: number;
  /** How long the last pictures took, in milliseconds. */
  took: readonly number[];
  /** How many of the next pictures do not count, because the graphics card has just got something new. */
  ignores: number;
  /** How long a picture took before the model became coarser. */
  before?: number;
  /** A coarser model was no faster here, so something else is slow. */
  settled?: true;
}

const steps = [1, 0.7, 0.5] as const;
const pictures = { toIgnore: 30, toJudge: 24 };
const slowestThatLooksSmooth = 45;
/** A coarser model has to be this much faster, or it is not worth its blur. */
const worthwhile = 0.85;
/** After a longer gap nothing was slow: the tab was in the background, or the model was out of sight. */
const pause = 400;

export const fresh: Pace = { share: steps[0], took: [], ignores: pictures.toIgnore };

const middleOf = (numbers: readonly number[]): number => numbers.toSorted((one, other) => one - other)[numbers.length >> 1]!;

function judged({ share, before }: Pace, middle: number): Pace {
  if (before !== undefined && middle > before * worthwhile) {
    return { ...fresh, share: steps.findLast((step) => step > share)!, settled: true };
  }
  const coarser = steps.find((step) => step < share);
  if (middle <= slowestThatLooksSmooth || !coarser) return { share, took: [], ignores: 0 };
  return { ...fresh, share: coarser, before: middle };
}

/**
 * Another picture has come, so many milliseconds after the last one. A device
 * that is too slow gets a coarser model, because that looks better than one that
 * jerks. It never gets finer again, unless the coarser one is no faster.
 */
export function paced(pace: Pace, milliseconds: number): Pace {
  if (pace.settled || milliseconds > pause) return pace;
  if (pace.ignores > 0) return { ...pace, ignores: pace.ignores - 1 };
  const took = [...pace.took, milliseconds];
  return took.length < pictures.toJudge ? { ...pace, took } : judged(pace, middleOf(took));
}
