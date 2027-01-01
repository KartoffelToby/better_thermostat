import { expect, test } from "bun:test";
import { unnamedHosts } from "../checks/foreign-hosts";
import { finishedSite, runCheck, siteFrom } from "./site";

const privacy = (german: string, english = german) => ({
  "/privacy/": `<html lang="en"><main>${english}</main></html>`,
  "/de/privacy/": `<html lang="de"><main>${german}</main></html>`,
});
const problemsOf = (contents: Record<string, string>) => unnamedHosts(siteFrom(contents).directory);
const nothingNamed = privacy("<p>Nothing.</p>");

test.each([
  '<img src="https://other.example/a.png">',
  '<img src="//other.example/a.png">',
  '<img src=" HTTPS://Other.Example:8443/a.png">',
  '<img srcset="/a.png 1x, https://other.example/b.png 2x">',
  '<img srcset="/a.png 1x,//other.example/b.png 2x">',
  '<picture><source srcset="https://other.example/a.avif"></picture>',
  '<video poster="https://other.example/a.jpg"></video>',
  '<input type="image" src="https://other.example/a.png">',
  `<div style="background-image:url('https://other.example/a.png')"></div>`,
  "<style>body{background:url(//other.example/a.png)}</style>",
  '<style>a{background:image-set("https://other.example/a.png" 1x)}</style>',
  '<style>@import "https://other.example/a.css";</style>',
  '<svg><image href="https://other.example/a.png"/></svg>',
  '<svg><use xlink:href="https://other.example/a.svg#x"></use></svg>',
  '<noscript><img src="https://other.example/a.png"></noscript>',
  "<template><img src='https://other.example/a.png'></template>",
  '<script src="https://other.example/a.js"></script>',
  '<iframe src="https://other.example/"></iframe>',
  '<link rel="stylesheet" href="https://other.example/a.css">',
  '<link rel="preconnect" href="https://other.example">',
])("a host the privacy page does not name is a problem: %s", (content) => {
  expect(problemsOf({ "/faq/x/": content, ...nothingNamed })).toEqual([
    "/faq/x/: loads from other.example, which /privacy/ does not name",
    "/faq/x/: loads from other.example, which /de/privacy/ does not name",
  ]);
});

test("a stylesheet counts as well", () => {
  expect(problemsOf({ "/_astro/a.css": "a{background:url(https://other.example/a.png)}", ...nothingNamed })).toEqual([
    "/_astro/a.css: loads from other.example, which /privacy/ does not name",
    "/_astro/a.css: loads from other.example, which /de/privacy/ does not name",
  ]);
});

test.each([
  '<img src="/a.png"><img src="a.png"><img src="https://better-thermostat.org/a.png">',
  '<img src="data:image/png;base64,//8AAA"><img srcset="data:image/png;base64,//8AAA 1x, /a.png 2x">',
  `<style>a{background:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg'%3E%3C/svg%3E")}</style>`,
  '<a href="https://other.example/">https://other.example/a.png</a>',
  '<link rel="canonical" href="https://other.example/"><meta property="og:image" content="https://other.example/a.png">',
])("what a browser loads from no foreign host is no problem: %s", (content) => {
  expect(problemsOf({ "/": content, ...nothingNamed })).toEqual([]);
});

const image = '<img src="https://other.example/a.png">';
const name = "<code>other.example</code>:";

test("a host named in German and in English is no problem", () => {
  expect(problemsOf({ "/": image, ...privacy(name) })).toEqual([]);
});

test.each([
  ["only in German", privacy(name, "nothing"), ["/privacy/"]],
  ["only in English", privacy("nothing", name), ["/de/privacy/"]],
  ["only as part of a longer name", privacy("cdn.other.example, other.example.org, another.example"), ["/privacy/", "/de/privacy/"]],
  ["only hidden", privacy("<span hidden>other.example</span>"), ["/privacy/", "/de/privacy/"]],
  ["nowhere, because there is no privacy page", {}, ["/privacy/", "/de/privacy/"]],
])("a host named %s is a problem", (_, pages, lacking) => {
  expect(problemsOf({ "/": image, ...pages })).toEqual(lacking.map((page) => `/: loads from other.example, which ${page} does not name`));
});

test("the build fails on a page that loads from an unnamed host, and says what to write", () => {
  const { directory } = siteFrom({ "/": image, ...nothingNamed });
  const { status, output } = runCheck(directory);
  expect(status).toBe(1);
  expect(output).toContain("- /: loads from other.example");
  expect(output).toContain("docs/privacy.md");
  expect(output).toContain("docs/de/privacy.md");
});

test("the finished website loads only from hosts its privacy page names", () => {
  expect(unnamedHosts(finishedSite().directory)).toEqual([]);
});
