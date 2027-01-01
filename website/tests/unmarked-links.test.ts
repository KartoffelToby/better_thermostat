import { expect, test } from "bun:test";
import { paidLinksInPages } from "../checks/paid-links";
import { siteFrom } from "./site";

const notice = "<p>As an Amazon Associate I earn from qualifying purchases.</p>";
const germanNotice = "<p>Als Amazon-Partner verdiene ich an qualifizierten Verkäufen.</p>";
const address = "https://www.amazon.de/dp/B07D37FKGY?tag=haber01-21";
const mark = "<small>paid link</small>";
const germanMark = "<small>Anzeige</small>";
const rel = "sponsored nofollow noopener";
const anchor = (href: string, relation = rel) => `<a href="${href}" rel="${relation}">Sensor</a>`;
const marked = `${anchor(address)} ${mark}`;

const problemsOf = (body: string, head = "", language = "en") =>
  paidLinksInPages(
    siteFrom({
      "/faq/broken/": `<!doctype html><html lang="${language}"><head>${head}</head><body><main>${body}</main></body></html>`,
      "/faq/sound/": "<p>Amazon Alexa and the shop Amazon.de are only names.</p>",
    }).directory,
  );

test.each([
  ["a product", marked],
  ["a search", `${anchor("https://www.amazon.de/s?k=zigbee+t%C3%BCr&amp;tag=haber01-21")} ${mark}`],
  ["a mark on the next source line", `${anchor(address)}\n\t<small>paid\n &nbsp;link</small>`],
  ["two links", `<ul><li>${marked}</li><li>${marked}</li></ul>`],
])("%s with mark, rel, tracking ID and sentence passes", (_, body) => {
  expect(problemsOf(notice + body)).toEqual([]);
});

test.each([
  ["no mark", anchor(address), "has no visible mark"],
  ["a mark before the link", `${mark} ${anchor(address)}`, "has no visible mark"],
  ["a mark in the next paragraph", `<p>${anchor(address)}</p><p>${mark}</p>`, "has no visible mark"],
  ["words between link and mark", `${anchor(address)} is great ${mark}`, "has no visible mark"],
  ["a mark on a line of its own", `${anchor(address)}<div>paid link</div>`, "has no visible mark"],
  ["one mark for two links", `${anchor(address)} ${anchor(address)} ${mark}`, "has no visible mark"],
  ["half a mark", `${anchor(address)} <small>link</small>`, "has no visible mark"],
  ["a mark in a comment", `${anchor(address)} <!-- paid link -->`, "has no visible mark"],
  ["a mark that is a tooltip", `${anchor(address)} <small title="paid link"></small>`, "has no visible mark"],
  ["no rel", `<a href="${address}">Sensor</a> ${mark}`, 'rel="sponsored nofollow noopener"'],
  ["no sponsored", `${anchor(address, "nofollow noopener")} ${mark}`, 'rel="sponsored nofollow noopener"'],
  ["sponsored inside a word", `${anchor(address, "unsponsored nofollow noopener")} ${mark}`, 'rel="sponsored'],
  ["another tracking ID", `${anchor("https://www.amazon.de/dp/B07D37FKGY?tag=other-21")} ${mark}`, "tracking ID"],
  ["no tracking ID", `${anchor("https://www.amazon.de/dp/B07D37FKGY")} ${mark}`, "tracking ID"],
  ["two tracking IDs", `${anchor(`${address}&amp;tag=other-21`)} ${mark}`, "was not built by"],
  ["another parameter", `${anchor(`${address}&amp;psc=1`)} ${mark}`, "was not built by"],
  ["a page that is no product", `${anchor("https://www.amazon.de/gp/cart?tag=haber01-21")} ${mark}`, "was not built by"],
  ["a malformed product number", `${anchor("https://www.amazon.de/dp/123?tag=haber01-21")} ${mark}`, "was not built by"],
  ["no encryption", `${anchor(address.replace("https", "http"))} ${mark}`, "was not built by"],
])("a link with %s is a problem of its page", (_, body, expected) => {
  const problems = problemsOf(notice + body);
  expect(problems).toHaveLength(1);
  expect(problems[0]).toStartWith("/faq/broken/: ");
  expect(problems[0]).toContain(expected);
});

test.each([
  "https://www.amazon.com/dp/B07D37FKGY?tag=haber01-21",
  "https://www.amazon.co.uk/dp/B07D37FKGY?tag=haber01-21",
  "https://amzn.to/4rt9aWt",
  "https://amzn.eu/d/abc",
  "https://a.co/d/abc",
  "https://link.amazon/abc",
  "HTTPS://AMZN.TO/4rt9aWt",
  "//amazon.de/dp/B07D37FKGY",
  "https://user@smile.amazon.de./dp/B07D37FKGY",
  "https://www.am&#97;zon.fr/dp/B07D37FKGY",
  "https://www.ama%7Aon.fr/dp/B07D37FKGY",
  "https://www.ama&#10;zon.fr/dp/B07D37FKGY",
])("a marked link to %s is a problem, because no store there is configured", (href) => {
  const problems = problemsOf(`${notice}${anchor(href)} ${mark}`);
  expect(problems).toHaveLength(1);
  expect(problems[0]).toContain("no store with a tracking ID");
});

test.each(["https://data.co/x", "https://amazon.de.example.org/", "https://amazonite.de/", "https://example.org/amazon"])(
  "%s is no Amazon address",
  (href) => {
    expect(problemsOf(`<a href="${href}">x</a>`)).toEqual([]);
  },
);

test.each([
  ["an image map", `<map><area href="${address}" rel="${rel}"></map> ${mark}`, "<area href>"],
  ["a form", `<form action="https://www.amazon.de/s"><button>Buy</button></form>`, "<form action>"],
  ["an image", '<img src="https://m.media-amazon.com/images/I/1.jpg">', "<img src>"],
  ["a frame", '<iframe src="https://ws-eu.amazon-adsystem.com/widgets/q"></iframe>', "<iframe src>"],
  ["an event handler", `<button onclick="location='https://amzn.to/x'">Buy</button>`, "<button onclick>"],
  ["a data attribute", '<button data-shop="amazon.de/dp/B07D37FKGY">Buy</button>', "<button data-shop>"],
  ["a redirect service", '<a href="https://example.org/?to=https%3A%2F%2Famzn.to%2Fx">Buy</a>', "<a href>"],
  ["a drawing", `<svg><a xlink:href="${address}"><text>Buy</text></a></svg>`, "<a href>"],
  ["a script", "<script>open('https://amzn.to/x')</script>", "<script>"],
  ["a noscript", '<noscript><img src="https://www.amazon.de/x.png"></noscript>', "<img src>"],
  ["a template", '<template><img src="https://www.amazon.de/x.png"></template>', "<img src>"],
])("an Amazon address in %s is a problem", (_, body, place) => {
  const problems = problemsOf(notice + body);
  expect(problems).toHaveLength(1);
  expect(problems[0]).toContain(place);
});

test("a redirect page to Amazon is a problem", () => {
  const redirect = `<meta http-equiv="refresh" content="0;url=${address}">`;
  expect(problemsOf(notice, redirect).join()).toContain("<meta content>");
});

test.each([
  ["without the sentence", marked],
  ["with the sentence below the link", marked + notice],
  ["with the sentence in another language", germanNotice + marked],
  ["with the sentence in a hidden block", `<div hidden>${notice}</div>${marked}`],
  ["with the sentence in a closed fold", `<details><summary>Info</summary>${notice}</details>${marked}`],
  ["with the sentence for browsers without scripts", `<noscript>${notice}</noscript>${marked}`],
  ["with the sentence in an attribute", `<p title="${notice.replace(/<.*?>/g, "")}"></p>${marked}`],
])("a page %s is a problem", (_, body) => {
  const problems = problemsOf(body);
  expect(problems).toHaveLength(1);
  expect(problems[0]).toContain("required sentence");
});

test.each([
  ["the attribute hidden", "<small hidden>"],
  ["aria-hidden", '<small aria-hidden="true">'],
])("a mark hidden through %s does not count", (_, tag) => {
  const problems = problemsOf(`${notice}${anchor(address)} ${tag}paid link</small>`);
  expect(problems).toHaveLength(1);
  expect(problems[0]).toContain("has no visible mark");
});

test("a German page marks and explains its links in German", () => {
  const body = `${anchor(address)} ${germanMark}`;
  expect(problemsOf(germanNotice + body, "", "de")).toEqual([]);
  expect(problemsOf(germanNotice + marked, "", "de").join()).toContain('has no visible mark "Anzeige"');
  expect(problemsOf(notice + body, "", "de").join()).toContain("required sentence");
  expect(problemsOf(notice + body).join()).toContain('has no visible mark "paid link"');
});
