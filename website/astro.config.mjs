// @ts-check
import { existsSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { defineConfig } from "astro/config";
import sitemap from "@astrojs/sitemap";
import starlight from "@astrojs/starlight";
import mermaid from "astro-mermaid";
import starlightThemeFlexoki from "starlight-theme-flexoki";
import starlightLinksValidator from "starlight-links-validator";
import { freshPictures } from "./src/fresh-pictures.mjs";
import { languageOf, languages, mainLanguage, onlyInEnglish, pageOf } from "./src/language/languages.ts";
import { sameAnchors } from "./src/language/same-anchors.ts";
import { sidebar } from "./src/sidebar.mjs";

/** @param {string} address */
const hasNoTranslation = (address) => {
  const id = new URL(address).pathname.slice(1);
  return languageOf(id) !== mainLanguage && onlyInEnglish.test(pageOf(id));
};

const outDir = resolve(process.env.BT_WEBSITE_OUT_DIR ?? "dist");

// https://astro.build/config
export default defineConfig({
  site: "https://better-thermostat.org",
  outDir,
  // The component styles rely on the zero specificity of :where() scoping
  // to stay below Starlight's own rules.
  scopedStyleStrategy: "where",

  // src/content/docs is a symlink to the repository's docs/ directory.
  // Resolving imports from the link's path lets those pages import the
  // packages installed here.
  vite: {
    resolve: { preserveSymlinks: true },
    plugins: [freshPictures()],
  },

  // Old URLs that are linked from released integration versions and
  // external sites; keep them working after a page moves or is merged
  // into another one. The targets end in a slash like the pages' canonical
  // URLs, so a redirect lands on the page without a second hop.
  redirects: {
    "/schedule": "/deep-explanations/schedule-and-night-mode/",
    "/qanda": "/faq/common-questions/",
    "/qanda/supported": "/working-devices/compatibility/",
    "/qanda/modes": "/faq/common-questions/",
    "/qanda/debugging": "/faq/debugging/",
    "/qanda/missing_entity": "/faq/missing-entity/",
    "/qanda/degraded_mode": "/faq/degraded-mode/",
    "/qanda/window_sensor": "/faq/window-sensor/",
    "/hydraulic": "/deep-explanations/hydraulic-balance/",
  },

  integrations: [
    // Starlight adds the sitemap on its own, but without dates. Listing it
    // here replaces that one. The sitemap is written after the pages, so
    // each <lastmod> is read from the date src/routeData.ts put in the page.
    sitemap({
      i18n: { defaultLocale: mainLanguage, locales: Object.fromEntries(Object.keys(languages).map((code) => [code, code])) },
      // Nobody translates the developer pages. Their other addresses show the English text.
      filter: (address) => !hasNoTranslation(address),
      serialize(item) {
        const page = join(outDir, new URL(item.url).pathname, "index.html");
        if (!existsSync(page)) return item;
        const lastmod =
          /property="article:modified_time" content="([^"]+)"/.exec(
            readFileSync(page, "utf-8"),
          )?.[1];
        return lastmod ? { ...item, lastmod } : item;
      },
    }),
    mermaid({ theme: "neutral" }),
    sameAnchors(),
    starlight({
      title: "Better Thermostat",
      locales: Object.fromEntries(
        Object.entries(languages).map(([code, label]) => [code === mainLanguage ? "root" : code, { label, lang: code }]),
      ),
      favicon: "/favicon.png",
      head: [
        {
          tag: "meta",
          attrs: {
            property: "og:image",
            content: "https://better-thermostat.org/og.png",
          },
        },
        {
          tag: "meta",
          attrs: { property: "og:image:width", content: "1200" },
        },
        {
          tag: "meta",
          attrs: { property: "og:image:height", content: "630" },
        },
        // Lets search results show the full-size preview image.
        {
          tag: "meta",
          attrs: { name: "robots", content: "max-image-preview:large" },
        },
        {
          tag: "link",
          attrs: { rel: "apple-touch-icon", href: "/apple-touch-icon.png" },
        },
      ],
      // Pull requests target develop, so edits start there.
      editLink: {
        baseUrl:
          "https://github.com/KartoffelToby/better_thermostat/edit/develop/",
      },
      routeMiddleware: "./src/routeData.ts",
      social: [
        {
          icon: "github",
          label: "GitHub",
          href: "https://github.com/KartoffelToby/better_thermostat",
        },
      ],
      sidebar,
      plugins: [
        starlightThemeFlexoki(),
        starlightLinksValidator({ errorOnInconsistentLocale: true, errorOnFallbackPages: false }),
      ],
      components: {
        Head: "./src/components/starlight/Head.astro",
        Hero: "./src/components/starlight/Hero.astro",
        LanguageSelect: "./src/components/starlight/LanguageSwitch.astro",
        Pagination: "./src/components/starlight/PaginationAndLegalLinks.astro",
        Search: "./src/components/starlight/SearchAndLanguage.astro",
      },
    }),
  ],
});
