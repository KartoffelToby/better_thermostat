import { expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { partNames } from "../src/diorama/parts";

interface Model {
  meshes: { name: string; primitives: { indices: number; attributes: Record<string, number> }[] }[];
  accessors: { count: number }[];
  nodes: { name: string }[];
}

/** Reads the description at the start of a binary glTF file. */
function modelIn(file: string): Model {
  const bytes = readFileSync(join(import.meta.dir, "../src/diorama/model", file));
  const [start, length] = [20, bytes.readUInt32LE(12)];
  return JSON.parse(bytes.subarray(start, start + length).toString()) as Model;
}

const { nodes, meshes, accessors } = modelIn("room.glb");
const lit = meshes.filter(({ primitives }) => primitives.every(({ attributes }) => "TEXCOORD_1" in attributes));

test("the model has every part that the page moves or colours, and no other", () => {
  expect(nodes.map(({ name }) => name).sort()).toEqual([...partNames].sort());
});

test("a phone can draw its triangles", () => {
  const triangles = meshes.flatMap(({ primitives }) => primitives).reduce((sum, { indices }) => sum + accessors[indices]!.count / 3, 0);
  expect(triangles).toBeGreaterThan(20_000);
  expect(triangles).toBeLessThan(110_000);
});

test("every lit part says how dull and how metallic it is", () => {
  expect(lit.length).toBeGreaterThan(8);
  for (const { primitives } of lit) for (const { attributes } of primitives) expect(Object.keys(attributes)).toContain("COLOR_0");
});
