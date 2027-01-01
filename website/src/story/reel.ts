/**
 * A reel holds one shot of the film in a single file: H.264 video, cut into its
 * frames. Most frames only say what has changed since the one before. Every
 * `framesPerKey`-th one is a key that stands on its own, so that the film can be
 * wound to any place.
 *
 * Every frame starts with its place in the shot and its size, two numbers of
 * four bytes each. Its video data follows.
 */
export interface Frame {
  index: number;
  data: Uint8Array<ArrayBuffer>;
}

/** H.264, High profile, level 4.0: every browser with WebCodecs can play that. */
export const codec = "avc1.640028";

/** How far it is from one key to the next. A browser unpacks at most this many frames to show one. */
export const framesPerKey = 12;

export const keyBefore = (index: number): number => index - (index % framesPerKey);

const headLength = 8;

export function writeReel(frames: readonly Frame[]): Uint8Array {
  const reel = new Uint8Array(frames.reduce((size, { data }) => size + headLength + data.length, 0));
  const numbers = new DataView(reel.buffer);
  let at = 0;
  for (const { index, data } of frames) {
    numbers.setUint32(at, index);
    numbers.setUint32(at + 4, data.length);
    reel.set(data, at + headLength);
    at += headLength + data.length;
  }
  return reel;
}

/** Hands out every frame as soon as it has arrived completely. */
export async function* readReel(stream: ReadableStream<Uint8Array>): AsyncGenerator<Frame> {
  let waiting = new Uint8Array(0);
  for await (const piece of piecesOf(stream)) {
    const joined = new Uint8Array(waiting.length + piece.length);
    joined.set(waiting);
    joined.set(piece, waiting.length);
    waiting = joined;
    for (let frame = firstOf(waiting); frame; frame = firstOf(waiting)) {
      waiting = waiting.slice(headLength + frame.data.length);
      yield frame;
    }
  }
  if (waiting.length > 0) throw new Error("The reel ends in the middle of a frame.");
}

async function* piecesOf(stream: ReadableStream<Uint8Array>): AsyncGenerator<Uint8Array> {
  const reader = stream.getReader();
  for (let piece = await reader.read(); !piece.done; piece = await reader.read()) yield piece.value;
}

function firstOf(bytes: Uint8Array<ArrayBuffer>): Frame | undefined {
  if (bytes.length < headLength) return undefined;
  const numbers = new DataView(bytes.buffer, bytes.byteOffset);
  const end = headLength + numbers.getUint32(4);
  return bytes.length < end ? undefined : { index: numbers.getUint32(0), data: bytes.slice(headLength, end) };
}
