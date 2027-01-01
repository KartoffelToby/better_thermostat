import { frame, pictureIn, type Size } from "../story/framing";
import scene from "./model/scene.json";
import type { Angle } from "./turn";

/** A place in the room, as Blender counts: to the right, towards the window, up. */
type Place = readonly [x: number, y: number, z: number];

interface Camera {
  at: Place;
  aim: Place;
}

/** The things in the room that react to a tap. */
const touchable = ["window", "radiator", "lamp"] as const;
export type Touchable = (typeof touchable)[number];

/** The middle of the wooden base, around which the model turns. */
const axis = { x: 0.27, y: 2.2 };

const filmWidth = 36;
const { lens, aside } = scene.camera;
/** How wide and how high the picture is, one metre in front of the camera. */
const opening = { width: filmWidth / lens, height: ((filmWidth / lens) * frame.height) / frame.width };

/** The height of what the camera sees, in degrees. */
export const fieldOfView = (2 * Math.atan(opening.height / 2) * 180) / Math.PI;

const add = (one: Place, two: Place): Place => [one[0] + two[0], one[1] + two[1], one[2] + two[2]];
const minus = (one: Place, two: Place): Place => [one[0] - two[0], one[1] - two[1], one[2] - two[2]];
const times = ([x, y, z]: Place, factor: number): Place => [x * factor, y * factor, z * factor];
const cross = (one: Place, two: Place): Place => [
  one[1] * two[2] - one[2] * two[1],
  one[2] * two[0] - one[0] * two[2],
  one[0] * two[1] - one[1] * two[0],
];
const unit = (place: Place): Place => times(place, 1 / Math.hypot(...place));

function around([x, y, z]: Place, angle: number): Place {
  const [aside, ahead] = [x - axis.x, y - axis.y];
  const [cos, sin] = [Math.cos(angle), Math.sin(angle)];
  return [axis.x + aside * cos - ahead * sin, axis.y + aside * sin + ahead * cos, z];
}

/** Lifts the camera without coming closer to what it looks at. */
function lifted(at: Place, aim: Place, angle: number): Place {
  const [x, y, z] = minus(at, aim);
  const level = Math.hypot(x, y);
  const [far, steep] = [Math.hypot(level, z), Math.atan2(z, level) + angle];
  const closer = (far * Math.cos(steep)) / level;
  return add(aim, [x * closer, y * closer, far * Math.sin(steep)]);
}

/** Where the camera stands when the model has been turned. */
export function cameraAt(angle: Angle): Camera {
  const [at, aim] = [scene.camera.at, scene.camera.aim] as unknown as [Place, Place];
  const turnedAim = around(aim, angle.around);
  return { aim: turnedAim, at: lifted(around(at, angle.around), turnedAim, angle.above) };
}

/** Which part of the whole picture a box shows. The camera aims beside the middle, because the card stands on the left. */
export function cutOut(box: Size): Size & { left: number; top: number } {
  const picture = pictureIn(box);
  return { ...picture, left: -picture.left - aside * picture.width, top: -picture.top };
}

type Block = readonly [low: Place, high: Place];

const { window: hole, radiator, lamp, wall } = scene;
const shade = 0.26;
const [lampX, lampY, lampZ] = lamp as unknown as Place;
const blocks: Record<Touchable, Block> = {
  window: [[hole.left, wall - 0.05, hole.low], [hole.right, wall + 0.2, hole.top]],
  radiator: [[radiator.left - 0.2, radiator.front, radiator.low], [radiator.right, wall, radiator.top + 0.03]],
  lamp: [[lampX - shade, lampY - shade, lampZ - 0.22], [lampX + shade, lampY + shade, lampZ + 0.22]],
};

/** How far a line of sight runs until it meets a block. */
function meets(at: Place, way: Place, [low, high]: Block): number {
  const walls = at.map((start, axis) => [(low[axis]! - start) / way[axis]!, (high[axis]! - start) / way[axis]!] as const);
  const enters = Math.max(...walls.map((pair) => Math.min(...pair)));
  const leaves = Math.min(...walls.map((pair) => Math.max(...pair)));
  return enters <= leaves && leaves > 0 ? enters : Infinity;
}

/** The directions of a camera: ahead, to its right and up. */
function directionsOf({ at, aim }: Camera): { ahead: Place; right: Place; up: Place } {
  const ahead = unit(minus(aim, at));
  const right = unit(cross(ahead, [0, 0, 1]));
  return { ahead, right, up: cross(right, ahead) };
}

/** The devices that a label of the model points at. */
const spots = {
  contact: add(scene.contact as unknown as Place, [0, -0.02, 0.05]),
  hub: add(scene.hub as unknown as Place, [0, 0, 0.055]),
  sensor: add(scene.sensor as unknown as Place, [0, 0, 0.056]),
  valve: add(scene.valve as unknown as Place, [0, -0.09, 0.027]),
  display: add(scene.tablet as unknown as Place, [0, 0, 0.085]),
} as const;
export type Spot = keyof typeof spots;

const metresToFade = 2;

/** Where a device is seen in the box, in pixels from its left top corner, and how well: the walls hide it from behind. */
export function seenAt(spot: Spot, box: Size, angle: Angle): { x: number; y: number; share: number } {
  const camera = cameraAt(angle);
  const { ahead, right, up } = directionsOf(camera);
  const { width, height, left, top } = cutOut(box);
  const way = minus(spots[spot], camera.at);
  const along = (direction: Place) => way[0] * direction[0] + way[1] * direction[1] + way[2] * direction[2];
  const far = along(ahead);
  const inFrontOf = (metres: number) => Math.min(1, Math.max(0, metres / metresToFade));
  return {
    x: (along(right) / far / opening.width + 0.5) * width - left,
    y: (0.5 - along(up) / far / opening.height) * height - top,
    share: inFrontOf(scene.right - camera.at[0]) * inFrontOf(scene.wall - camera.at[1]),
  };
}

/** What stands at a point of the box, in pixels from its left top corner. */
export function sees({ x, y }: { x: number; y: number }, box: Size, angle: Angle): Touchable | undefined {
  const camera = cameraAt(angle);
  const { ahead, right, up } = directionsOf(camera);
  const { width, height, left, top } = cutOut(box);
  const across = ((x + left) / width - 0.5) * opening.width;
  const down = ((y + top) / height - 0.5) * opening.height;
  const way = add(ahead, add(times(right, across), times(up, -down)));
  const distances = touchable.map((name) => ({ name, far: meets(camera.at, way, blocks[name]) }));
  const nearest = distances.reduce((one, two) => (two.far < one.far ? two : one));
  return nearest.far === Infinity ? undefined : nearest.name;
}
