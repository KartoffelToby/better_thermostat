import { beforeAll, describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { parse } from "yaml";
import { isDeployment, placeholdersIn } from "../checks/placeholders";
import { deviceFile } from "./device-file";
import { buildSite, finishedSite, onAMachine, runCheck, siteFrom } from "./site";

const problemsOf = (contents: Record<string, string>) => placeholdersIn(siteFrom(contents).directory);

test.each([
  ["/imprint/", "<p>[[PLACEHOLDER: name]]</p>"],
  ["/imprint/", "<p>[[<strong>PLACE</strong>HOLDER: <em>name</em>]]</p>"],
  ["/imprint/", "<p>[<span>[</span>PLACEHOLDER:<br> name]]</p>"],
  ["/imprint/", "<p>[[ Placeholder: name]]</p>"],
  ["/imprint/", '<a href="mailto:%5B%5BPLACEHOLDER: name]]">mail</a>'],
  ["/imprint/", '<meta name="description" content="[[PLACEHOLDER: name]]">'],
  ["/imprint.md", "[[PLACEHOLDER: name]]"],
  ["/imprint.md", "[[**PLACE**HOLDER: _name_]]"],
  ["/imprint.md", "\\[\\[PLACEHOLDER: name\\]\\]"],
  ["/imprint.md", "[<span>[PLACEHOLDER</span>: name]]"],
  ["/imprint.md", "&#91;&#91;PLACEHOLDER: name]]"],
  ["/llms-full.txt", "`[[PLACEHOLDER: name]]`"],
])("a placeholder in %s is found: %s", (address, content) => {
  const problems = problemsOf({ [address]: content });
  expect(problems).toHaveLength(1);
  expect(problems[0]).toStartWith(`${address}: [`);
  expect(problems[0]).toContain("name");
});

test("each placeholder of a page is named once", () => {
  const page = "<p>[[PLACEHOLDER: first and last name]]</p><p>[[PLACEHOLDER: country]]</p><p>[[PLACEHOLDER: country]]</p>";
  expect(problemsOf({ "/imprint/": page })).toEqual([
    "/imprint/: [[PLACEHOLDER: first and last name]]",
    "/imprint/: [[PLACEHOLDER: country]]",
  ]);
});

test("the word, a TOML table and the attribute of a form field are no placeholders", () => {
  const contents = {
    "/": '<p>A placeholder. [[rule]]</p><input placeholder="Search">',
    "/a.md": "[[rule]]\n\nThe PLACEHOLDER [1].",
  };
  expect(problemsOf(contents)).toEqual([]);
});

const actions = (event: string, ref: string) => ({
  GITHUB_ACTIONS: "true",
  GITHUB_EVENT_NAME: event,
  GITHUB_REF: ref,
});
const pullRequest = actions("pull_request", "refs/pull/1/merge");
const releasePush = actions("push", "refs/heads/master");

test.each([
  ["on a machine", {}],
  ["for a pull request", pullRequest],
  ["for a push to develop", actions("push", "refs/heads/develop")],
])("a build %s is no deployment", (_, environment) => {
  expect(isDeployment(environment)).toBe(false);
});

test.each([
  ["with the switch set", { BT_DEPLOY: "1" }],
  ["with the switch set to another word", { BT_DEPLOY: "true" }],
  ["with the switch set, whatever else says", { ...pullRequest, BT_DEPLOY: "1" }],
  ["for a push to master without the switch", releasePush],
  ["for a push to master with a misspelt switch", { ...releasePush, BT_DEPLOYMENT: "1" }],
  ["started by hand on develop", actions("workflow_dispatch", "refs/heads/develop")],
  ["on GitHub with nothing else known", { GITHUB_ACTIONS: "true" }],
])("a build %s is a deployment", (_, environment) => {
  expect(isDeployment(environment)).toBe(true);
});

describe("the build with a placeholder left", () => {
  const found = "- /working-devices/works-with/: [[PLACEHOLDER: something to fill in]]";
  let forPullRequest: ReturnType<typeof buildSite>;
  let deployment: ReturnType<typeof runCheck>;

  beforeAll(() => {
    const devices = deviceFile([
      {
        manufacturer: "Acme",
        model: "Valve One",
        model_ids: ["ACME-1"],
        other_names: ["[[PLACEHOLDER: something to fill in]]"],
        integrations: ["mqtt"],
      },
    ]);
    forPullRequest = buildSite({ ...onAMachine, ...pullRequest, BT_DEVICES_FILE: devices });
    deployment = runCheck(forPullRequest.site.directory, { BT_DEPLOY: "1" });
  }, 120_000);

  test("succeeds for a pull request and warns with page and placeholder", () => {
    expect(forPullRequest.ok).toBe(true);
    expect(forPullRequest.output).toContain("Warning");
    expect(forPullRequest.output).toContain(found);
  });

  test("fails for a deployment and names page, Markdown copy and placeholder", () => {
    expect(deployment.status).toBe(1);
    expect(deployment.output).toContain(found);
    expect(deployment.output).toContain("- /working-devices/works-with.md: [[PLACEHOLDER: something to fill in]]");
    expect(deployment.output).toContain("docs/imprint.mdx");
  });

  test("succeeds on a machine and warns", () => {
    const { status, output } = runCheck(forPullRequest.site.directory);
    expect(status).toBe(0);
    expect(output).toContain(found);
  });

  test("fails for a push to master even when the switch is missing", () => {
    expect(runCheck(forPullRequest.site.directory, releasePush).status).toBe(1);
  });
});

test("each placeholder left in the website lies on a legal page and says what belongs there", () => {
  for (const problem of placeholdersIn(finishedSite().directory)) {
    expect(problem).toMatch(/^\/(?:de\/)?(imprint|privacy)(\/|\.md): \[\[PLACEHOLDER: \S.{5,}\]\]$/);
  }
});

interface Step {
  run?: string;
  uses?: string;
  env?: Record<string, string>;
}

const workflow = (name: string) => readFileSync(resolve(import.meta.dir, "../../.github/workflows", name), "utf-8");

test("the deployment workflow sets the switch on the step that builds, ahead of the upload", () => {
  const steps: Step[] = parse(workflow("pages.yaml")).jobs.build.steps;
  const build = steps.findIndex((step) => step.run === "bun run build");
  const upload = steps.findIndex((step) => step.uses?.startsWith("actions/upload-pages-artifact@"));
  expect(build).toBeGreaterThan(-1);
  expect(upload).toBeGreaterThan(build);
  expect(steps[build]?.env).toEqual({ BT_DEPLOY: "1" });
  for (const step of [steps[build], steps[upload]]) {
    expect(step).not.toHaveProperty("continue-on-error");
    expect(step).not.toHaveProperty("if");
  }
});

test("a change of the deployment workflow runs these tests, and their workflow sets no switch", () => {
  expect(workflow("website.yaml").match(/"\.github\/workflows\/pages\.yaml"/g)).toHaveLength(2);
  expect(workflow("website.yaml")).not.toContain("BT_DEPLOY");
});
