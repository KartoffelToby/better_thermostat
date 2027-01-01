import { expect, test } from "bun:test";
import { freshPictures } from "../src/fresh-pictures.mjs";

const aYear = { "cache-control": "public, max-age=31536000", "content-type": "image/webp" };

/** Sends headers the way Astro's development server does, and returns what the browser gets. */
function headersFor(address: string): Record<string, string> {
  let sent: Record<string, string> = {};
  const response = { writeHead: (_status: number, headers: Record<string, string>) => (sent = headers) };
  let handle: ((request: object, answer: typeof response, next: () => void) => void) | undefined;
  freshPictures().configureServer({ middlewares: { use: (added: typeof handle) => (handle = added) } });
  handle!({ url: address }, response, () => response.writeHead(200, { ...aYear }));
  return sent;
}

test("the development server lets the browser ask for a picture again, because its address stays when the picture changes", () => {
  expect(headersFor("/_image?href=%2Fstart.webp&w=900")).toEqual({ ...aYear, "cache-control": "no-cache" });
});

test("everything else keeps its headers", () => {
  expect(headersFor("/src/story/clips/start.mp4")).toEqual(aYear);
});

test("the built site is not touched", () => {
  expect(freshPictures().apply).toBe("serve");
});
