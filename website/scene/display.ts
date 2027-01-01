/**
 * Takes the pictures that the display in the room shows:
 *
 *     bun scene/display.ts <folder>
 *
 * They are photographs of the original cards from `public/cards/`, one for each
 * thing that the living room can do, in every language of the website:
 * `screen-boost.png` is in English, `screen-boost.de.png` in German. It needs Chrome.
 */
import { mkdirSync } from "node:fs";
import { basename, join, resolve } from "node:path";
import { displays } from "../src/demo/living-room";
import { languageCodes, mainLanguage } from "../src/language/languages";
import dashboard from "./display/index.html";

const [folder] = process.argv.slice(2);
if (!folder) throw new Error("Name the folder of the scene: bun scene/display.ts <folder>");
mkdirSync(folder, { recursive: true });

/** 16 by 10, like the display. */
const size = { width: 720, height: 450 };
const sharpness = 2.5;
const cards = resolve(import.meta.dir, "../public/cards");
const millisecondsToDraw = { step: 100, most: 10_000 };

const server = Bun.serve({
  port: 0,
  routes: { "/": dashboard, "/cards/:file": ({ params }) => new Response(Bun.file(join(cards, basename(params.file)))) },
});
const view = new Bun.WebView({ ...size, backend: { type: "chrome", argv: ["--hide-scrollbars"] } });

async function untilDrawn(): Promise<void> {
  for (let waited = 0; waited < millisecondsToDraw.most; waited += millisecondsToDraw.step) {
    if (await view.evaluate<boolean>("'ready' in document.documentElement.dataset")) return;
    await Bun.sleep(millisecondsToDraw.step);
  }
  throw new Error("The cards did not appear on the dashboard. Build them again with: bun cards/build.ts");
}

try {
  await view.navigate("about:blank");
  await view.cdp("Emulation.setDeviceMetricsOverride", { ...size, deviceScaleFactor: sharpness, mobile: false });
  for (const language of languageCodes) {
    for (const shows of displays) {
      await view.navigate(`${server.url.href}?shows=${shows}&language=${language}`);
      await untilDrawn();
      await Bun.sleep(1000);
      const { data } = (await view.cdp("Page.captureScreenshot", { format: "png" })) as { data: string };
      const file = join(folder, language === mainLanguage ? `screen-${shows}.png` : `screen-${shows}.${language}.png`);
      await Bun.write(file, Buffer.from(data, "base64"));
      console.log(file);
    }
  }
} finally {
  view.close();
  await server.stop(true);
}
