import notes from "./steering.json";

interface Run {
  /** How warm the room is in every frame of the shot. */
  room: readonly number[];
  /** How far the valve is open, in percent. */
  valve: readonly number[];
}

interface Steering {
  hours: number;
  target: number;
  outdoors: number;
  /** The valve on its own, which measures the temperature beside the radiator. */
  alone: Run;
  /** The same valve, steered by Better Thermostat. */
  better: Run;
}

/** How a cold room gets warm. `scene/steering.py` has calculated it with the simulator that tests the integration. */
export const steering: Steering = notes;

export const chart = { width: 300, height: 110, coldest: 17.5, warmest: 21.5 } as const;

/** How far under the upper edge of the chart a temperature stands, as a share of its height. */
export const heightOf = (degrees: number): number => (chart.warmest - degrees) / (chart.warmest - chart.coldest);

/** The line of a run in the chart, in the numbers of an SVG path. */
export function lineOf({ room }: Run): string {
  const points = room.map((degrees, frame) => `${((frame / (room.length - 1)) * chart.width).toFixed(1)} ${(heightOf(degrees) * chart.height).toFixed(1)}`);
  return `M${points.join("L")}`;
}
