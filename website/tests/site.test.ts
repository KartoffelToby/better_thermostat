import { expect, test } from "bun:test";
import { siteFrom } from "./site";

test("a made-up website serves exactly the pages it was given", () => {
  const site = siteFrom({ "/": "home", "/faq/broken/": "<a>no mark</a>", "/404.html": "gone" });

  expect(site.pages()).toEqual(["/", "/404.html", "/faq/broken/"]);
  expect(site.read("/faq/broken/")).toBe("<a>no mark</a>");
  expect(site.has("/support/")).toBe(false);
  expect(() => site.read("/support/")).toThrow("serves nothing at /support/");
});
