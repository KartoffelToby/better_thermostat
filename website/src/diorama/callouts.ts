interface Point {
  x: number;
  y: number;
}

/** A label and the device it belongs to, in pixels of the model. */
export interface Callout {
  device: Point;
  width: number;
  height: number;
  /** Stands in the row under the devices. */
  below: boolean;
}

interface Placed {
  left: number;
  top: number;
  /** The line from the device to the label. It tilts clockwise, and without a tilt it points up. */
  long: number;
  tilt: number;
}

interface Room {
  left: number;
  right: number;
}

const toTheEdge = 4;
const between = 4;
const shortestLine = 16;
/** The line meets the label beside its round corner. */
const corner = 9;

const sum = (numbers: readonly number[]): number => numbers.reduce((one, two) => one + two, 0);
const mean = (numbers: readonly number[]): number => sum(numbers) / numbers.length;
const within = (value: number, lowest: number, highest: number): number => Math.max(lowest, Math.min(highest, value));

/**
 * Puts the labels of one row side by side. Each stands as close to its device as
 * the others let it. Labels that want the same place meet in the middle, so that
 * they glide along while the model turns.
 */
function sideBySide(row: readonly Callout[], room: Room): number[] {
  const before = row.map((_, index) => sum(row.slice(0, index).map(({ width }) => width + between)));
  const wanted = row.map(({ device, width }, index) => device.x - width / 2 - before[index]!);
  const last = room.right - toTheEdge - (before.at(-1)! + row.at(-1)!.width);
  return row.map((_, index) => {
    const starts = wanted.slice(0, index + 1).map((_, from) => Math.min(...wanted.slice(index).map((_, more) => mean(wanted.slice(from, index + more + 1)))));
    return within(Math.max(...starts), room.left + toTheEdge, last) + before[index]!;
  });
}

function lineTo({ device, width }: Callout, left: number, edge: number): Pick<Placed, "long" | "tilt"> {
  const across = within(device.x, left + corner, left + width - corner) - device.x;
  const up = device.y - edge;
  return { long: Math.hypot(across, up), tilt: Math.atan2(across, up) };
}

/**
 * Where the labels stand while all of them show: in one row over all devices and
 * in one under them, so that none covers a device or another label.
 */
export function arranged(callouts: readonly Callout[], room: Room): Placed[] {
  const heights = callouts.map(({ device }) => device.y);
  const [over, under] = [Math.min(...heights) - shortestLine, Math.max(...heights) + shortestLine];
  const placed = new Map<Callout, Placed>();
  for (const row of [callouts.filter(({ below }) => !below), callouts.filter(({ below }) => below)]) {
    const inOrder = row.toSorted((one, two) => one.device.x - two.device.x);
    for (const [index, left] of sideBySide(inOrder, room).entries()) {
      const callout = inOrder[index]!;
      const edge = callout.below ? under : over;
      placed.set(callout, { left, top: callout.below ? edge : edge - callout.height, ...lineTo(callout, left, edge) });
    }
  }
  return callouts.map((callout) => placed.get(callout)!);
}
