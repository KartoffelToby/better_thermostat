import { beforeAll, expect, test } from "bun:test";
import { join } from "node:path";
import { amazonAddressesInFiles, paidLinksInPages } from "../checks/paid-links";
import { deviceFile } from "./device-file";
import { buildSite, finishedSite, runCheck, siteFrom } from "./site";

test("a link to another port of Amazon is no way around the check", () => {
  const { directory } = siteFrom({ "/": '<a href="https://www.amazon.de:8443/dp/B07D37FKGY">x</a>' });
  expect(paidLinksInPages(directory).join()).toContain("no store with a tracking ID");
});

test.each([
  ["/support.md", "- [Sensor](https://www.amazon.de/dp/B07D37FKGY?tag=haber01-21)"],
  ["/support.md", "- [Sensor](//amzn.eu/d/x)"],
  ["/support.md", "<HTTPS://WWW.AMAZON.CO.UK/dp/x>"],
  ["/support.md", "See www.amazon.de for more."],
  ["/support.md", "See amzn.to/4rt9aWt for more."],
  ["/support.md", "[Sensor](https&colon;//www&period;amazon&#46;de/x)"],
  ["/support.md", "[Sensor](https://www\\.amazon\\.de/x)"],
  ["/support.md", "[Sensor](https://www.ama%7aon.de/x)"],
  ["/support.md", "[Sensor](<https://a.co/d/x>)"],
  ["/llms.txt", "`https://amzn.to/x`"],
  ["/llms-full.txt", "https://amazon.de"],
  ["/_astro/page.js", 'location.href="https:\\/\\/www.amazon.de\\/dp\\/x"'],
  ["/_astro/page.css", "a{background:url(https://m.media-amazon.com/images/I/1.jpg)}"],
  ["/sitemap-0.xml", "<loc>https://amzn.to/x</loc>"],
  ["/feed", "https://amzn.to/x"],
])("an Amazon address in %s is a problem: %s", (address, content) => {
  const problems = amazonAddressesInFiles(siteFrom({ [address]: content }).directory);
  expect(problems).toHaveLength(1);
  expect(problems[0]).toStartWith(`${address}: `);
});

test("the names of Amazon and of its services are no addresses", () => {
  const { directory } = siteFrom({
    "/support.md": "Amazon Alexa. Buy at Amazon.de (Amazon.co.uk in Great Britain). See https://data.co/x and /amazon/.",
    "/logo.png": "//a.co/ in the bytes of a picture",
  });
  expect(amazonAddressesInFiles(directory)).toEqual([]);
});

// A placeholder of the legal pages is only a warning on a machine.
test("the finished website passes the check", () => {
  const { status, output } = runCheck(finishedSite().directory);
  expect(status).toBe(0);
  const problems = output.split("\n").filter((line) => line.startsWith("- "));
  expect(problems.filter((line) => !line.includes("[[PLACEHOLDER: "))).toEqual([]);
});

test("the check fails on a broken website and names each page with its problem and the correction", () => {
  const { directory } = siteFrom({
    "/": "<p>Home</p>",
    "/faq/broken/": '<a href="https://amzn.to/x">x</a>',
    "/support.md": "https://amzn.to/x",
  });
  const { status, output } = runCheck(directory);
  expect(status).toBe(1);
  expect(output).toContain("- /faq/broken/: the link https://amzn.to/x");
  expect(output).toContain("- /support.md: ");
  expect(output).toContain("<PaidLink productNumber=");
  expect(output).not.toContain("- /: ");
});

test("the check fails on a folder without a website", () => {
  const { directory } = siteFrom({ "/notes.txt": "nothing" });
  expect(runCheck(directory).status).toBe(1);
  expect(runCheck(join(directory, "missing")).status).toBe(1);
});

let withAddress: ReturnType<typeof buildSite>;
beforeAll(() => {
  withAddress = buildSite({
    BT_DEVICES_FILE: deviceFile([
      {
        manufacturer: "Acme",
        model: "Valve One",
        model_ids: ["ACME-1"],
        other_names: ["https://amzn.to/4rt9aWt"],
        integrations: ["mqtt"],
      },
    ]),
  });
}, 120_000);

test("every build runs the check on the folder it wrote", () => {
  expect(withAddress.output).toContain("- /working-devices/works-with.md: ");
  expect(withAddress.output).toContain("- /llms-full.txt: ");
  expect(withAddress.ok).toBe(false);
});
