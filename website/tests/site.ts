import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

const website = resolve(import.meta.dir, "..");
const temporaryDirectories: string[] = [];

// Astro moves assets into the output folder by renaming them, which fails
// across file systems. So the folder lies in the package, where git ignores it.
function temporaryDirectory(): string {
  const parent = join(website, ".astro", "test-sites");
  mkdirSync(parent, { recursive: true });
  const directory = mkdtempSync(join(parent, "site-"));
  temporaryDirectories.push(directory);
  return directory;
}

/** Removes every website the tests built or made up; `tests/setup.ts` runs it after the last test. */
export function removeTemporarySites(): void {
  for (const directory of temporaryDirectories) rmSync(directory, { recursive: true, force: true });
}

/** A built website on disk, read by the addresses a visitor opens. */
interface Site {
  /** The folder of the build, for checks that read a whole site. */
  directory: string;
  /** Whether an address such as `/support/` or `/llms.txt` is served. */
  has(address: string): boolean;
  /** The text behind an address. Throws when nothing is served there. */
  read(address: string): string;
  /** The address of every HTML page, redirects and `/404.html` included. */
  pages(): string[];
}

function siteAt(directory: string): Site {
  const fileOf = (address: string) =>
    join(directory, address.endsWith("/") ? `${address}index.html` : address);
  const has = (address: string) => statSync(fileOf(address), { throwIfNoEntry: false })?.isFile() ?? false;
  return {
    directory,
    has,
    read(address) {
      if (!has(address)) throw new Error(`The website serves nothing at ${address} (${fileOf(address)}).`);
      return readFileSync(fileOf(address), "utf-8");
    },
    pages: () =>
      [...new Bun.Glob("**/*.html").scanSync(directory)]
        .map((file) => `/${file.replace(/(^|\/)index\.html$/, "$1")}`)
        .sort(),
  };
}

/** The website as `bun run build` left it in `dist/`. */
export function finishedSite(): Site {
  const directory = join(website, "dist");
  if (!existsSync(join(directory, "index.html"))) {
    throw new Error("There is no finished website. Run `bun run build` in website/ first.");
  }
  return siteAt(directory);
}

/** A made-up website from a map of address to content, to feed a check a broken page. */
export function siteFrom(contents: Record<string, string>): Site {
  const site = siteAt(temporaryDirectory());
  for (const [address, content] of Object.entries(contents)) {
    const file = join(site.directory, address.endsWith("/") ? `${address}index.html` : address);
    mkdirSync(dirname(file), { recursive: true });
    writeFileSync(file, content);
  }
  return site;
}

/**
 * Builds the real website into a folder of its own, with extra environment
 * variables such as the path of a data file. `dist/` stays as it is. A build
 * takes about ten seconds: share one between tests through `beforeAll`.
 */
export function buildSite(environment: Record<string, string>): { ok: boolean; output: string; site: Site } {
  const directory = temporaryDirectory();
  const build = spawnSync("bun", ["run", "build"], {
    cwd: website,
    env: { ...process.env, NODE_ENV: "production", ...environment, BT_WEBSITE_OUT_DIR: directory },
    encoding: "utf-8",
  });
  return { ok: build.status === 0, output: `${build.stdout}${build.stderr}`, site: siteAt(directory) };
}

/** Neutralises the variables that tell a deployment, so that a test reads the same on a machine and in CI. */
export const onAMachine = { BT_DEPLOY: "", GITHUB_ACTIONS: "", GITHUB_EVENT_NAME: "", GITHUB_REF: "" };

/** Runs the check of the finished website on a folder, as `bun run build` does after Astro. */
export function runCheck(directory: string, environment: Record<string, string> = {}) {
  const { status, stdout, stderr } = spawnSync("bun", ["checks/site.ts"], {
    cwd: website,
    env: { ...process.env, ...onAMachine, ...environment, BT_WEBSITE_OUT_DIR: directory },
    encoding: "utf-8",
  });
  return { status, output: `${stdout}${stderr}` };
}
