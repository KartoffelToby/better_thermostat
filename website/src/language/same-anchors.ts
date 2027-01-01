import type { AstroIntegration } from "astro";
import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { translatedLanguages } from "./languages";

interface Heading {
  depth: number;
  slug: string;
}

const translated = new RegExp(`/docs/(?:${translatedLanguages.join("|")})/(?!.*/docs/)`);

/** The English page behind a translated one, or nothing for a file that is no translation. */
function originalOf(file: string): string | undefined {
  const original = file.replace(translated, "/docs/");
  return original !== file && existsSync(original) ? original : undefined;
}

/**
 * Gives the headings of a translated page the anchors of the English page. A
 * link keeps its anchor in every language then, also one from the integration
 * or from another website that leads a German visitor to the German page.
 *
 * It pairs the headings in their order. `checks/translations.ts` makes sure
 * that both pages have the same ones. List this integration before Starlight,
 * which builds the links beside the headings from the anchors.
 */
export function sameAnchors(): AstroIntegration {
  return {
    name: "same-anchors",
    hooks: {
      "astro:config:setup": async ({ config }) => {
        const { processor } = config.markdown;
        if (!processor || !("hastPlugins" in processor.options) || !Array.isArray(processor.options.hastPlugins)) {
          throw new Error("The Markdown processor takes no plugins for its HTML, so the translated headings cannot get the anchors of the English ones. Write this plugin anew for the processor of astro.config.mjs.");
        }
        const renderer = await processor.createRenderer({ ...config.markdown, syntaxHighlight: false });
        const known = new Map<string, Promise<Heading[]>>();
        const headingsOf = (page: string): Promise<Heading[]> => {
          const source = readFileSync(page, "utf-8").replace(/^---\n[\s\S]*?\n---\n/, "");
          const headings = known.get(source) ?? renderer.render(source).then(({ metadata }) => metadata.headings);
          known.set(source, headings);
          return headings;
        };
        processor.options.hastPlugins.push(({ fileURL }: { fileURL?: URL }) => {
          const original = fileURL && originalOf(fileURLToPath(fileURL));
          if (!original) return undefined;
          let passed = 0;
          return {
            name: "same-anchors",
            element: {
              filter: ["h1", "h2", "h3", "h4", "h5", "h6"],
              async visit(node: { tagName: string }, context: { setProperty(node: unknown, name: string, value: string): void }) {
                const twin = (await headingsOf(original))[passed++];
                if (twin && `h${twin.depth}` === node.tagName) context.setProperty(node, "id", twin.slug);
              },
            },
          };
        });
      },
    },
  };
}
