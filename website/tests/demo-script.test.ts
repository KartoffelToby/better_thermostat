import { expect, test } from "bun:test";
import { runScript } from "../src/demo/script";

interface Tag extends EventTarget {
  type: string;
  src: string;
}

function pageWithoutScripts() {
  const tags: Tag[] = [];
  const page = {
    createElement: () => new EventTarget() as Tag,
    head: { append: (tag: Tag) => tags.push(tag) },
  };
  return { page: page as unknown as Document, tags };
}

test("a script from public/ gets a tag of its own, because the dev server refuses to import it", async () => {
  const { page, tags } = pageWithoutScripts();
  const done = runScript("/cards/dial.js", page);
  expect(tags).toMatchObject([{ type: "module", src: "/cards/dial.js" }]);
  tags[0]!.dispatchEvent(new Event("load"));
  expect(await done).toBeUndefined();
});

test("a script that does not arrive is named in the error", () => {
  const { page, tags } = pageWithoutScripts();
  const done = runScript("/cards/dial.js", page);
  tags[0]!.dispatchEvent(new Event("error"));
  expect(done).rejects.toThrow("/cards/dial.js");
});
