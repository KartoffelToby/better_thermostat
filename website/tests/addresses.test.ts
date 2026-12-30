import { expect, test } from "bun:test";
import { finishedSite } from "./site";

// Written by hand on 27 December 2026. Other sites and released versions of
// the integration link to these addresses. Add new ones; never derive the
// list from the build, which would agree with whatever the build produced.
const pages = [
  "/",
  "/support/",
  "/configuration/",
  "/calibration_algorithms/",
  "/deep-explanations/central-heating-thermostat/",
  "/deep-explanations/data-updates/",
  "/deep-explanations/hydraulic-balance/",
  "/deep-explanations/schedule-and-night-mode/",
  "/deep-explanations/summer-mode/",
  "/faq/anomaly-detection/",
  "/faq/calibration-offset-at-limit/",
  "/faq/common-questions/",
  "/faq/debugging/",
  "/faq/degraded-mode/",
  "/faq/door-sensor/",
  "/faq/invalid-external-temperature/",
  "/faq/missing-entity/",
  "/faq/setpoint-not-applied/",
  "/faq/shared-trv/",
  "/faq/window-sensor/",
  "/internals/architecture/",
  "/internals/calibration/",
  "/internals/design-decisions/",
  "/internals/observability-and-testing/",
  "/internals/persistence/",
  "/internals/regions/",
  "/internals/safety-and-degradation/",
  "/internals/writes-and-reconciliation/",
  "/optimal-settings/algorithm-selection/",
  "/optimal-settings/recommended-settings/",
  "/setup/actions-and-conditions/",
  "/setup/automation-blueprints/",
  "/setup/automation-recipes/",
  "/setup/configuration-walkthrough/",
  "/setup/configurator/",
  "/setup/entities/",
  "/setup/getting-started/",
  "/setup/pause-learning/",
  "/setup/presence/",
  "/setup/presets/",
  "/setup/releasing-devices/",
  "/setup/removing/",
  "/setup/upgrading-to-2-0/",
  "/setup/use-cases/",
  "/working-devices/compatibility/",
  "/working-devices/recommended-devices/",
  "/working-devices/works-with/",
];

const redirects = [
  ["/schedule/", "/deep-explanations/schedule-and-night-mode/"],
  ["/qanda/", "/faq/common-questions/"],
  ["/qanda/supported/", "/working-devices/compatibility/"],
  ["/qanda/modes/", "/faq/common-questions/"],
  ["/qanda/debugging/", "/faq/debugging/"],
  ["/qanda/missing_entity/", "/faq/missing-entity/"],
  ["/qanda/degraded_mode/", "/faq/degraded-mode/"],
  ["/qanda/window_sensor/", "/faq/window-sensor/"],
  ["/hydraulic/", "/deep-explanations/hydraulic-balance/"],
] as const;

const files = [
  "/404.html",
  "/llms.txt",
  "/llms-full.txt",
  "/robots.txt",
  "/sitemap-index.xml",
  "/og.png",
  "/favicon.png",
  "/apple-touch-icon.png",
];

const markdownCopy = (page: string) => (page === "/" ? "/index.md" : page.replace(/\/$/, ".md"));

test.each(pages)("the page %s and its Markdown copy exist", (page) => {
  const site = finishedSite();
  expect(site.read(page)).toContain(`<link rel="canonical" href="https://better-thermostat.org${page}"`);
  expect(site.read(markdownCopy(page))).toStartWith("# ");
});

test.each(redirects)("%s redirects to %s", (address, target) => {
  expect(finishedSite().read(address)).toContain(`<meta http-equiv="refresh" content="0;url=${target}">`);
});

test.each(files)("the file %s exists", (file) => {
  expect(finishedSite().has(file)).toBe(true);
});
