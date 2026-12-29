import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { resolve } from "node:path";

// The tests give a second store a made-up tracking ID through
// BT_TEST_TRACKING_IDS. A build that could be deployed must never take it.

const website = resolve(import.meta.dir, "..");
const testFolder = resolve(website, ".astro/test-sites/site-made-up");
const britain = `amazonLink({ store: "gb", productNumber: "B07D37FKGY" })`;
const germany = `amazonLink({ store: "de", productNumber: "B07D37FKGY" })`;

function link(call: string, environment: Record<string, string | undefined>) {
  const script = `const { amazonLink } = await import("./src/paid-links/amazon.ts"); console.log(${call});`;
  const { status, stdout, stderr } = spawnSync("bun", ["-e", script], {
    cwd: website,
    env: { ...process.env, BT_WEBSITE_OUT_DIR: undefined, BT_TEST_TRACKING_IDS: undefined, ...environment },
    encoding: "utf-8",
  });
  return { ok: status === 0, output: `${stdout}${stderr}`.trim() };
}

const ids = JSON.stringify({ gb: "made-up-gb-21", de: "made-up-de-21" });

test("a test build gets a tracking ID for a store that has none", () => {
  expect(link(britain, { BT_WEBSITE_OUT_DIR: testFolder, BT_TEST_TRACKING_IDS: ids }).output).toBe(
    "https://www.amazon.co.uk/dp/B07D37FKGY?tag=made-up-gb-21",
  );
});

test("a test build cannot replace a tracking ID that is configured", () => {
  expect(link(germany, { BT_WEBSITE_OUT_DIR: testFolder, BT_TEST_TRACKING_IDS: ids }).output).toBe(
    "https://www.amazon.de/dp/B07D37FKGY?tag=haber01-21",
  );
});

test.each([undefined, "dist", "public-build", ".astro/test-sites/../../dist"])(
  "a build into %s refuses the tracking IDs of the tests",
  (folder) => {
    const result = link(germany, { BT_WEBSITE_OUT_DIR: folder, BT_TEST_TRACKING_IDS: ids });
    expect(result.ok).toBe(false);
    expect(result.output).toContain("Unset BT_TEST_TRACKING_IDS");
  },
);

test("without them a store that has no tracking ID takes no link", () => {
  const result = link(britain, { BT_WEBSITE_OUT_DIR: testFolder });
  expect(result.ok).toBe(false);
  expect(result.output).toContain('The store "gb" has no tracking ID');
});
