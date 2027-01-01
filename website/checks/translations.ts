/**
 * Compares the translated pages in `docs/` with their English originals.
 *
 *     bun run translations                                 lists what is missing or outdated
 *     bun run translations --done faq/window-sensor.md     says that this translation is up to date
 */
import { createHash } from "node:crypto";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { inLanguage, onlyInEnglish, translatedLanguages, type Language } from "../src/language/languages";
import { filesOf } from "./files";

const versionLine = /^englishVersion: "([0-9a-f]+)"$/m;
const isFile = /^[^?#]*\.[a-z]+(?:[?#]|$)/;
const fencedCode = /^[ \t]*(`{3,}|~{3,})[^\n]*\n[\s\S]*?^[ \t]*\1[ \t]*$/gm;

const textOf = (docs: string, page: string): string => readFileSync(join(docs, page), "utf-8").replaceAll("\r\n", "\n");
const versionOf = (docs: string, page: string): string => createHash("sha256").update(textOf(docs, page)).digest("hex").slice(0, 12);

interface Skeleton {
  slug: string | undefined;
  /** The level of every heading, in order. */
  headings: string;
  links: string[];
}

function skeletonOf(text: string): Skeleton {
  const prose = text.replace(fencedCode, "");
  return {
    slug: /^slug: (.+)$/m.exec(prose)?.[1],
    headings: [...prose.matchAll(/^(#{2,6}) /gm)].map(([, signs = ""]) => signs.length).join(" "),
    links: [...prose.matchAll(/\]\(([^)\s]+)\)|href="([^"]+)"|^ +link: (\S+)$/gm)].map(([, ...found]) => found.find(Boolean) ?? ""),
  };
}

function linkIn(language: Language, link: string): string {
  if (link.startsWith("../")) return `../${link}`;
  return link.startsWith("/") && !isFile.test(link) ? inLanguage(language, link) : link;
}

/** The links of one list that the other one lacks, each as often as it is missing. */
function lackedBy(others: string[], links: string[]): string[] {
  const left = [...others];
  return links.filter((link) => {
    const at = left.indexOf(link);
    if (at >= 0) left.splice(at, 1);
    return at < 0;
  });
}

function differences(language: Language, english: Skeleton, translated: Skeleton): string[] {
  const links = english.links.map((link) => linkIn(language, link));
  const slug = english.slug && `${language}/${english.slug}`;
  return [
    ...(translated.slug === slug ? [] : [slug ? `needs the line "slug: ${slug}"` : "has a slug, and the English page has none"]),
    ...(translated.headings === english.headings
      ? []
      : [`has headings of the levels ${translated.headings}, the English page ${english.headings}. Write the same headings in the same order, because they share their anchors`]),
    ...lackedBy(translated.links, links).map((link) => `lacks the link ${link}`),
    ...lackedBy(links, translated.links).map((link) => `has the link ${link}, and the English page has nothing like it`),
  ];
}

function problemsOf(docs: string, language: Language, page: string): string[] {
  const translation = `${language}/${page}`;
  if (!existsSync(join(docs, translation))) {
    return [`${page}: has no translation. Write it into ${translation}, then run \`bun run translations --done ${page}\``];
  }
  const text = textOf(docs, translation);
  const outdated = versionLine.exec(text)?.[1] !== versionOf(docs, page);
  return [
    ...(outdated ? [`${page} has changed since it was translated. Translate the change, then run \`bun run translations --done ${page}\``] : []),
    ...differences(language, skeletonOf(textOf(docs, page)), skeletonOf(text)),
  ].map((problem) => `${translation}: ${problem}`);
}

const isTranslation = (file: string): boolean => translatedLanguages.some((language) => file.startsWith(`${language}/`));

/** What is wrong with the translations in a folder like `docs/`, one line for each problem. */
export function translationProblems(docs: string): string[] {
  const files = filesOf(docs, "**/*.{md,mdx}");
  const pages = files.filter((file) => !isTranslation(file) && !onlyInEnglish.test(file));
  return translatedLanguages.flatMap((language) => [
    ...pages.flatMap((page) => problemsOf(docs, language, page)),
    ...files
      .filter((file) => file.startsWith(`${language}/`) && !pages.includes(file.slice(language.length + 1)))
      .map((file) => `${file}: translates a page that is gone. Delete it, or move it to where the English page is now`),
  ]);
}

/** Notes in the translations of these pages that they say what the English page says today. */
export function markTranslated(docs: string, pages: string[]): void {
  for (const page of pages) {
    const line = `englishVersion: "${versionOf(docs, page)}"`;
    for (const language of translatedLanguages) {
      const file = join(docs, language, page);
      const text = textOf(docs, `${language}/${page}`);
      writeFileSync(file, versionLine.test(text) ? text.replace(versionLine, line) : text.replace("---\n", `---\n${line}\n`));
    }
  }
}

if (import.meta.main) {
  const docs = resolve(import.meta.dir, "../../docs");
  const [option, ...pages] = process.argv.slice(2);
  if (option === "--done") markTranslated(docs, pages);
  const problems = translationProblems(docs);
  console.log(problems.join("\n") || "Every page is translated and up to date.");
  process.exit(problems.length > 0 ? 1 : 0);
}
