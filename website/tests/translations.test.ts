import { afterAll, expect, test } from "bun:test";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { markTranslated, translationProblems } from "../checks/translations";

const made: string[] = [];
afterAll(() => made.forEach((folder) => rmSync(folder, { recursive: true })));

const english = `---
title: Window
description: About windows.
---

Open it. See [delays](/faq/door/#delays) and [Shelly](https://shelly.com/).

## How long

### Delays
`;
const german = `---
title: Fenster
description: Über Fenster.
---

Öffne es. Siehe [Verzögerungen](/de/faq/door/#delays) und [Shelly](https://shelly.com/).

## Wie lange

### Verzögerungen
`;

/** A docs folder with one translated page, changed as the test asks. */
function docsWith(files: Record<string, string>): string {
  const docs = mkdtempSync(join(tmpdir(), "docs-"));
  made.push(docs);
  for (const [name, content] of Object.entries({ "faq/window.md": english, "de/faq/window.md": german, ...files })) {
    mkdirSync(dirname(join(docs, name)), { recursive: true });
    writeFileSync(join(docs, name), content);
  }
  markTranslated(docs, ["faq/window.md"]);
  return docs;
}

const change = (docs: string, file: string, how: (text: string) => string) =>
  writeFileSync(join(docs, file), how(readFileSync(join(docs, file), "utf-8")));

test("a page and its translation that fit are no problem", () => {
  expect(translationProblems(docsWith({}))).toEqual([]);
});

test("a change of the English page makes the translation outdated until somebody says it is done", () => {
  const docs = docsWith({});
  change(docs, "faq/window.md", (text) => text.replace("Open it.", "Shut it."));
  const problems = translationProblems(docs);
  expect(problems).toHaveLength(1);
  expect(problems[0]).toStartWith("de/faq/window.md: ");
  expect(problems[0]).toContain("faq/window.md has changed");
  markTranslated(docs, ["faq/window.md"]);
  expect(translationProblems(docs)).toEqual([]);
});

test("a checkout with Windows line ends is no change", () => {
  const docs = docsWith({});
  change(docs, "faq/window.md", (text) => text.replaceAll("\n", "\r\n"));
  expect(translationProblems(docs)).toEqual([]);
});

test("a new page needs a translation, except for the developer pages", () => {
  const problems = translationProblems(docsWith({ "faq/new.md": english, "internals/new.md": english }));
  expect(problems).toEqual([expect.stringMatching(/^faq\/new\.md: /)]);
});

test("a translation without its English page is left over", () => {
  expect(translationProblems(docsWith({ "de/faq/old.md": german }))).toEqual([expect.stringMatching(/^de\/faq\/old\.md: /)]);
});

test.each([
  ["a heading that is missing", (text: string) => text.replace("### Verzögerungen\n", "")],
  ["a heading at another level", (text: string) => text.replace("### Verzögerungen", "## Verzögerungen")],
  ["a link that leaves the language", (text: string) => text.replace("/de/faq/door/", "/faq/door/")],
  ["a link to another place", (text: string) => text.replace("#delays", "#verzögerungen")],
  ["a link that is missing", (text: string) => text.replace("[Shelly](https://shelly.com/)", "Shelly")],
  ["an address of its own", (text: string) => text.replace("title:", "slug: fenster\ntitle:")],
])("%s is a problem", (_, how) => {
  const docs = docsWith({});
  change(docs, "de/faq/window.md", how);
  const problems = translationProblems(docs);
  expect(problems).not.toEqual([]);
  expect(problems.filter((problem) => !problem.startsWith("de/faq/window.md: "))).toEqual([]);
});

test("a link to a file is the same in every language", () => {
  const page = (text: string) => text.replace("https://shelly.com/", "/llms.txt");
  expect(translationProblems(docsWith({ "faq/window.md": page(english), "de/faq/window.md": page(german) }))).toEqual([]);
});

test("a heading or a link inside a block of code is none", () => {
  const docs = docsWith({});
  change(docs, "de/faq/window.md", (text) => `${text}\n\`\`\`yaml\n# [x](/y/)\n\`\`\`\n`);
  expect(translationProblems(docs)).toEqual([]);
});

test("every page of the website is translated and up to date", () => {
  expect(translationProblems(resolve(import.meta.dir, "../../docs"))).toEqual([]);
});
