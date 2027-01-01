import { expect, test } from "bun:test";
import { framesPerKey, keyBefore, readReel, writeReel, type Frame } from "../src/story/reel";

const frames: Frame[] = [
  { index: 0, data: new Uint8Array([1, 2, 3]) },
  { index: 7, data: new Uint8Array([]) },
  { index: 3, data: new Uint8Array(300).fill(9) },
];

function arrivingIn(pieces: Uint8Array[]): ReadableStream<Uint8Array> {
  return new ReadableStream({
    start(controller) {
      for (const piece of pieces) controller.enqueue(piece);
      controller.close();
    },
  });
}

function cutInto(reel: Uint8Array, size: number): Uint8Array[] {
  return Array.from({ length: Math.ceil(reel.length / size) }, (_, index) => reel.slice(index * size, (index + 1) * size));
}

test("a reel gives back every frame, however the network cuts it", async () => {
  const reel = writeReel(frames);
  for (const size of [1, 5, 8, 11, 100, reel.length]) {
    expect(await Array.fromAsync(readReel(arrivingIn(cutInto(reel, size))))).toEqual(frames);
  }
});

test("a frame can be shown before the rest of the reel has arrived", async () => {
  const reel = writeReel(frames);
  let send: ReadableStreamDefaultController<Uint8Array>;
  const arriving = readReel(new ReadableStream({ start: (controller) => void (send = controller) }));
  send!.enqueue(reel.slice(0, 12));
  expect((await arriving.next()).value).toEqual(frames[0]!);
});

test("a reel that breaks off is an error", async () => {
  const broken = writeReel(frames).slice(0, -1);
  expect(Array.fromAsync(readReel(arrivingIn([broken])))).rejects.toThrow("in the middle of a frame");
});

test("the way to any frame starts at a key close before it", () => {
  expect([0, 1, framesPerKey - 1, framesPerKey, framesPerKey + 5].map(keyBefore)).toEqual([0, 0, 0, framesPerKey, framesPerKey]);
  expect(framesPerKey).toBeLessThanOrEqual(15);
});
