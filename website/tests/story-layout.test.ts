import { expect, test } from "bun:test";
import { join } from "node:path";
import { filmLayout, wideLayout } from "../src/story/framing";

const styles = await Bun.file(join(import.meta.dir, "../src/components/story/story.css")).text();

test("the styles put the text beside the picture on the same screens for which the player loads the wide film", () => {
  expect(styles).toContain(`@media ${wideLayout} {`);
  expect(filmLayout.startsWith(wideLayout)).toBe(true);
});

test("the pictures of the model are positioned, or a half transparent one would cover an opaque one that comes after it", () => {
  const rule = /\n {2}\.model img \{([^}]*)\}/.exec(styles)?.[1];
  expect(rule).toContain("position: relative;");
});
