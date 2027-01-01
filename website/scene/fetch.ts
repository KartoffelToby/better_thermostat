/**
 * Downloads the scanned furniture, surfaces and skies that `scans.json` names:
 *
 *     bun scene/fetch.ts <folder>
 *
 * They come from Poly Haven, which gives them away under CC0. They stay out of
 * the repository, because the page only shows the pictures made from them.
 */
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import scans from "./scans.json";

interface Download {
  url: string;
  md5: string;
}
interface Model extends Download {
  include: Record<string, Download>;
}
type ByResolution<Entry> = Record<string, Record<string, Entry>>;

const resolution = "2k";
const skyResolution = "4k";
const surfaceMaps = { Diffuse: "colour", nor_gl: "normal", Rough: "rough", Displacement: "height" } as const;
const atOnce = 8;

const [folder] = process.argv.slice(2);
if (!folder) throw new Error("Name the folder for the scans: bun scene/fetch.ts <folder>");
const to = resolve(folder);
const headers = { "User-Agent": "scene-asset-fetcher" };

async function filesOf<Files>(scan: string): Promise<Files> {
  const answer = await fetch(`https://api.polyhaven.com/files/${scan}`, { headers });
  if (!answer.ok) throw new Error(`Poly Haven has no files for "${scan}" (${answer.status}). Check the name in scans.json.`);
  return (await answer.json()) as Files;
}

async function filesOfModel(name: string): Promise<[string, Download][]> {
  const { blend } = await filesOf<{ blend: ByResolution<Model> }>(name);
  const model = blend[resolution]!["blend"]!;
  const textures = Object.entries(model.include).map(([path, file]): [string, Download] => [join(name, path), file]);
  return [[join(name, `${name}.blend`), model], ...textures];
}

async function filesOfSurface(name: string): Promise<[string, Download][]> {
  const maps = await filesOf<Record<string, ByResolution<Download>>>(name);
  return Object.entries(surfaceMaps).flatMap(([map, short]): [string, Download][] => {
    const file = maps[map]?.[resolution]?.["jpg"];
    return file ? [[join(name, `${short}.jpg`), file]] : [];
  });
}

async function filesOfSky(name: string): Promise<[string, Download][]> {
  const { hdri } = await filesOf<{ hdri: ByResolution<Download> }>(name);
  return [[`${name}.hdr`, hdri[skyResolution]!["hdr"]!]];
}

const sumOf = (content: Uint8Array): string => createHash("md5").update(content).digest("hex");

async function download([path, { url, md5 }]: [string, Download]): Promise<void> {
  const file = join(to, path);
  if (existsSync(file) && sumOf(readFileSync(file)) === md5) return;
  const content = new Uint8Array(await (await fetch(url, { headers })).arrayBuffer());
  if (sumOf(content) !== md5) throw new Error(`${url} arrived damaged. Start the download again.`);
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, content);
}

const wanted = await Promise.all([
  ...scans.models.map(filesOfModel),
  ...scans.surfaces.map(filesOfSurface),
  ...scans.skies.map(filesOfSky),
]);
const queue = wanted.flat();
console.log(`${queue.length} files`);
await Promise.all(
  Array.from({ length: atOnce }, async () => {
    for (let next = queue.pop(); next; next = queue.pop()) await download(next);
  }),
);
