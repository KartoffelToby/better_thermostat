/**
 * Draws the live model beside the page, not in it. Loading the model and drawing
 * it would stop the page from scrolling for a moment again and again. Here it
 * only slows down itself.
 */
import type { FromTheModel, ToTheModel } from "./messages";
import { differs, towards, type Mood } from "./mood";
import { fresh, paced } from "./pace";
import { Stage } from "./stage";
import { angleOf, dragged, grabbed, isHome, released, sentHome, standing, still, turnAfter } from "./turn";
import { sees } from "./view";
import type { Size } from "../story/framing";

/** After a pause the model goes on where it was, and does not catch up. Only on the way back to the film it does, because the film waits. */
const longestMoment = 0.05;
const longestWayBack = 0.5;
/** The numbers in the shaders get coarse when somebody leaves the page open for hours. */
const secondsUntilItBeginsAgain = 3600;
/** While only snow falls and the table sways, half of the pictures are enough. It saves the battery. */
const smallestTurn = 0.0008;
const lively = { milliseconds: 2500, betweenPictures: 28 };

const tell = (message: FromTheModel): void => postMessage(message);

let stage: Stage | undefined;
let box: Size = { width: 1, height: 1 };
let sharpness = 1;
let pace = fresh;
let [mood, target]: (Mood | undefined)[] = [];
let turn = standing;
let calm = false;
let running = false;
let arrived = false;
let reported = angleOf(standing);
let frame = 0;
let shownAt = 0;
let livelyUntil = 0;
let seconds = 0;

function move(sinceTheLast: number): void {
  const passed = Math.min(longestMoment, sinceTheLast);
  mood = towards(mood ?? target!, target!, passed);
  turn = turnAfter(turn, turn.home ? sinceTheLast : passed);
  seconds = (seconds + passed) % secondsUntilItBeginsAgain;
}

/** Draws more coarsely on a device that cannot keep up. */
function keepUp(milliseconds: number): void {
  const { share } = pace;
  pace = paced(pace, milliseconds);
  if (pace.share !== share) stage!.resize(box, sharpness * pace.share);
}

function reportTheTurn(): void {
  const angle = angleOf(turn);
  if (Math.hypot(angle.around - reported.around, angle.above - reported.above) < smallestTurn) return;
  reported = angle;
  tell({ kind: "turned", angle });
}

function next(now: number): void {
  frame = 0;
  if (!stage || !running) return;
  if (now > livelyUntil && now - shownAt < lively.betweenPictures) return wake();
  const passed = Math.min(longestWayBack, Math.max(0.001, (now - shownAt) / 1000));
  keepUp(now - shownAt);
  shownAt = now;
  if (calm) [mood, turn] = [target, still(turn)];
  else move(passed);
  stage.show(mood!, angleOf(turn), seconds);
  reportTheTurn();
  if (isHome(turn) && !arrived) tell({ kind: "home" });
  arrived = isHome(turn);
  if (!calm) wake();
}

/** Asks for the next picture. A calm model only draws when something has changed. */
function wake(): void {
  if (frame === 0 && running) frame = requestAnimationFrame(next);
}

const answers: { [Kind in ToTheModel["kind"]]: (message: Extract<ToTheModel, { kind: Kind }>) => void } = {
  start(wish) {
    ({ box, sharpness, calm } = wish);
    target = wish.mood;
    wish.canvas.addEventListener("webglcontextlost", () => tell({ kind: "failed", reason: "The browser took the graphics card away." }));
    Stage.load(wish)
      .then((loaded) => {
        stage = loaded;
        stage.resize(box, sharpness * pace.share);
        stage.show(target!, angleOf(turn), seconds);
        stage.finish();
        requestAnimationFrame(() => tell({ kind: "ready" }));
        wake();
      })
      .catch((reason: unknown) => tell({ kind: "failed", reason: String(reason) }));
  },
  resize(size) {
    ({ box, sharpness } = size);
    stage?.resize(box, sharpness * pace.share);
  },
  run({ on }) {
    running = on;
  },
  mood({ mood: wanted }) {
    target = wanted;
  },
  hand({ does }) {
    turn = does === "grab" ? grabbed(turn) : released(turn);
  },
  drag({ way }) {
    turn = dragged(turn, way);
  },
  home({ on }) {
    turn = sentHome(turn, on);
  },
  point({ at, taps }) {
    tell({ kind: taps ? "tapped" : "over", thing: at && sees(at, box, angleOf(turn)) });
  },
};

addEventListener("message", ({ data }: MessageEvent<ToTheModel>) => {
  (answers[data.kind] as (message: ToTheModel) => void)(data);
  if (data.kind !== "mood" || (mood && differs(mood, data.mood))) livelyUntil = performance.now() + lively.milliseconds;
  wake();
});
