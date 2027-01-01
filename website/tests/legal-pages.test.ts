import { expect, test } from "bun:test";
import { finishedSite } from "./site";

const read = (address: string) => finishedSite().read(address);
const footerOf = (address: string) => /<footer[\s\S]*<\/footer>/.exec(read(address))?.[0] ?? "";
const documentPages = () => finishedSite().pages().filter((address) => !read(address).includes('http-equiv="refresh"'));

const legalNav = /<nav[^>]*aria-label="(?:Legal|Rechtliches)"[^>]*>[\s\S]*?<\/nav>/;

test("every page, the start page and the 404 page included, links the legal pages in its footer", () => {
  const pages = documentPages();
  expect(pages).toEqual(expect.arrayContaining(["/", "/404.html", "/faq/debugging/", "/imprint/", "/privacy/"]));
  const withoutLinks = pages.filter((address) => {
    const nav = legalNav.exec(footerOf(address))?.[0] ?? "";
    const language = address.startsWith("/de/") ? "/de" : "";
    return !(nav.includes(`href="${language}/imprint/"`) && nav.includes(`href="${language}/privacy/"`));
  });
  expect(withoutLinks).toEqual([]);
});

test("the footer keeps edit link, date, previous and next, and the legal links come after them", () => {
  const footer = footerOf("/faq/debugging/");
  const positions = [
    'href="https://github.com/KartoffelToby/better_thermostat/edit/develop/docs/faq/debugging.md"',
    "<time datetime=",
    'rel="prev"',
    'rel="next"',
    'aria-label="Legal"',
  ].map((part) => footer.indexOf(part));
  expect(positions).not.toContain(-1);
  expect(positions).toEqual([...positions].sort((a, b) => a - b));
});

function textOf(address: string, selector: string): string {
  let text = "";
  new HTMLRewriter()
    .on(selector, {
      text(chunk) {
        text += chunk.text;
      },
    })
    .transform(read(address));
  return text;
}

test.each([
  ["/imprint/", "Imprint", "Provider"],
  ["/de/imprint/", "Impressum", "Anbieter"],
])("%s gives the full name, the postal address and the email on its own", (address, title, heading) => {
  expect(textOf(address, "h1")).toContain(title);
  const text = textOf(address, "main");
  for (const part of [heading, "Tobias Haber", "c/o IP-Management #3476", "Ludwig-Erhard-Str. 18", "20459 Hamburg", "kontakt@t-haber.de"]) {
    expect(text).toContain(part);
  }
});

test.each([
  ["/privacy/", "“paid link”"],
  ["/de/privacy/", "„Anzeige“"],
])("%s names the hosting, each image host, the remembered language and the mark of the paid links", (address, mark) => {
  const text = textOf(address, "main");
  for (const name of ["GitHub Pages", "badge.t-haber.de", "img.shields.io", "my.home-assistant.io", "bt-language", mark]) {
    expect(text).toContain(name);
  }
});

test("the support page loads no foreign image and keeps the coffee link as text", () => {
  const html = read("/support/");
  expect(html).not.toMatch(/<img[^>]*src="(https?:)?\/\//);
  expect(html).toMatch(/<a href="https:\/\/www\.buymeacoffee\.com\/kartoffeltoby"[^>]*><strong>buy a coffee here<\/strong><\/a>/);
});

test.each(["/imprint/", "/privacy/", "/de/imprint/", "/de/privacy/"])("%s is a page of the website and no part of the documentation", (address) => {
  expect(read(address)).toContain(`<link rel="canonical" href="https://better-thermostat.org${address}"`);
  expect(read(address.replace(/\/$/, ".md"))).toStartWith("# ");
  expect(read("/sitemap-0.xml")).toContain(`<loc>https://better-thermostat.org${address}</loc>`);
  expect(read(address)).not.toContain("data-pagefind-body");
  for (const other of ["/", "/faq/debugging/", "/de/", "/de/faq/debugging/"]) {
    expect(textOf(other, "nav.sidebar")).not.toMatch(/Imprint|Privacy|Impressum|Datenschutz/);
  }
  for (const file of ["/llms.txt", "/llms-full.txt"]) {
    expect(read(file)).not.toContain(`https://better-thermostat.org${address.replace(/\/$/, "")}`);
  }
});
