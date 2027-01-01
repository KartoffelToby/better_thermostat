/**
 * Builds the dashboard cards that the home page lets a visitor play with:
 *
 *     bun cards/build.ts
 *
 * Both files are the originals, each from a fixed commit. The cards come from
 * better-thermostat-ui (AGPL-3.0), the dial they turn from the Home Assistant
 * frontend (Apache-2.0). `src/demo/` stands in for the rest of Home Assistant.
 */
import { spawnSync } from "node:child_process";
import { copyFileSync, mkdirSync, mkdtempSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";

const cards = { repository: "https://github.com/KartoffelToby/better-thermostat-ui.git", commit: "831784e941f29e89c9c176fc220bd4045188bddf" };
const frontend = { repository: "home-assistant/frontend", commit: "0f331ca77510a1a2f9f2aa90c9dadabe5d82072b" };
const dial = "components/ha-control-circular-slider.ts";
const dialNeeds = ["common/dom/fire_event.ts", "common/number/clamp.ts", "resources/svg-arc.ts", "util/is_touch.ts"];

const to = resolve(import.meta.dir, "../public/cards");
const work = mkdtempSync(join(tmpdir(), "cards-"));
mkdirSync(to, { recursive: true });

function run(folder: string, command: string, ...options: string[]): void {
  const { status } = spawnSync(command, options, { cwd: folder, stdio: "inherit" });
  if (status !== 0) throw new Error(`"${command} ${options.join(" ")}" failed in ${folder}.`);
}

function buildCards(): void {
  const folder = join(work, "cards");
  mkdirSync(folder);
  run(folder, "git", "init", "--quiet");
  run(folder, "git", "fetch", "--quiet", "--depth", "1", cards.repository, cards.commit);
  run(folder, "git", "checkout", "--quiet", "FETCH_HEAD");
  run(folder, "bun", "install", "--frozen-lockfile", "--silent");
  run(folder, "bun", "run", "build");
  copyFileSync(join(folder, "dist/better-thermostat-ui-card.js"), join(to, "better-thermostat-ui-card.min.js"));
}

async function buildDial(): Promise<void> {
  const folder = join(work, "dial");
  for (const file of [dial, ...dialNeeds]) {
    const answer = await fetch(`https://raw.githubusercontent.com/${frontend.repository}/${frontend.commit}/src/${file}`);
    if (!answer.ok) throw new Error(`The Home Assistant frontend has no src/${file} (${answer.status}).`);
    mkdirSync(dirname(join(folder, file)), { recursive: true });
    writeFileSync(join(folder, file), await answer.text());
  }
  writeFileSync(join(folder, "package.json"), JSON.stringify({ private: true, dependencies: { lit: "3.3.3", "@egjs/hammerjs": "2.0.17" } }));
  writeFileSync(join(folder, "tsconfig.json"), JSON.stringify({ compilerOptions: { experimentalDecorators: true, useDefineForClassFields: false } }));
  run(folder, "bun", "install", "--silent");
  const built = await Bun.build({
    entrypoints: [join(folder, dial)],
    minify: true,
    target: "browser",
    conditions: ["production"],
    define: { "process.env.NODE_ENV": '"production"' },
    banner: `/* ha-control-circular-slider, (c) Home Assistant, Apache-2.0, github.com/${frontend.repository}/tree/${frontend.commit} */`,
    plugins: [
      {
        name: "lit without file endings",
        setup: (build) =>
          void build.onResolve({ filter: /^lit\/(decorators|directives\/[a-z-]+)$/ }, ({ path }) => ({
            path: Bun.resolveSync(`${path}.js`, folder),
          })),
      },
    ],
  });
  await Bun.write(join(to, "home-assistant-dial.min.js"), built.outputs[0]!);
}

try {
  buildCards();
  await buildDial();
} finally {
  rmSync(work, { recursive: true });
}
for (const file of ["better-thermostat-ui-card.min.js", "home-assistant-dial.min.js"]) {
  console.log(`${file}: ${Math.round(statSync(join(to, file)).size / 1024)} KB`);
}
