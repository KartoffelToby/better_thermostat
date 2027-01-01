/** Input and output of the contrast curve, from black to white. */
const contrast = [[0, 0], [0.12, 0.098], [0.5, 0.5], [0.8, 0.845], [1, 0.99]] as const;

/** Gives a tone the contrast of the finished pictures. Tones run from 0 to 1. */
export function curved(value: number): number {
  const next = contrast.findIndex(([input]) => input >= value);
  if (next <= 0) return contrast[0][1];
  const [[low, from], [high, to]] = [contrast[next - 1]!, contrast[next]!];
  return from + ((value - low) / (high - low)) * (to - from);
}
