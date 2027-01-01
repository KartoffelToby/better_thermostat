import { expect, test } from "bun:test";
import { finishedSite } from "./site";

const page = "/contact/";
const germanPage = "/de/contact/";
const pages = [page, germanPage];
const read = (address: string) => finishedSite().read(address);

/** The attributes of each element the selector finds, in the order of the page. */
function elements(address: string, selector: string): Record<string, string>[] {
  const found: Record<string, string>[] = [];
  new HTMLRewriter()
    .on(selector, { element: (element) => void found.push(Object.fromEntries(element.attributes)) })
    .transform(read(address));
  return found;
}

function textOf(address: string, selector: string): string {
  let text = "";
  new HTMLRewriter().on(selector, { text: (chunk) => void (text += chunk.text) }).transform(read(address));
  return text.replace(/\s+/g, " ").trim();
}

// The server reads exactly these names and limits: contact.js in
// https://github.com/KartoffelToby/hacs-statistics-badge.
test.each(pages)("the form of %s posts the two fields the server reads, within its limits", (page) => {
  const [form, ...more] = elements(page, "main form");
  expect(more).toEqual([]);
  expect(form).toMatchObject({ method: "post", action: "https://badge.t-haber.de/contact" });
  const [email, ...otherAddresses] = elements(page, 'main form input[type="email"]');
  expect(otherAddresses).toEqual([]);
  expect(email).toMatchObject({ name: "email", maxlength: "254", autocomplete: "email" });
  const [message] = elements(page, "main form textarea");
  expect(message).toMatchObject({ name: "message", maxlength: "5000" });
  for (const field of [email, message]) expect(field).toHaveProperty("required");
  expect(elements(page, 'main form button[type="submit"]')).toHaveLength(1);
});

test.each(pages)("every field of %s has a label", (page) => {
  const fields = [...elements(page, "main form input"), ...elements(page, "main form textarea")];
  const labels = elements(page, "main form label").map((label) => label["for"]);
  expect(labels.toSorted()).toEqual(fields.map((field) => field["id"]).toSorted());
});

test.each(pages)("the field for robots on %s is out of the way of people", (page) => {
  const [trap] = elements(page, 'main form input[name="website"]');
  expect(trap).toMatchObject({ tabindex: "-1", autocomplete: "off" });
  expect(trap).not.toHaveProperty("required");
  const [wrapper] = elements(page, "main form .robots");
  expect(wrapper).toBeDefined();
  const styles = [...read(page).matchAll(/<link[^>]*rel="stylesheet"[^>]*href="([^"]+)"/g)].map(([, file = ""]) => read(file));
  expect([read(page), ...styles].join("\n")).toMatch(/\.robots[^{},]*\{display:none\}/);
});

test.each([
  [page, "Thank you, your message has been sent.", "Your message was not sent."],
  [germanPage, "Danke, deine Nachricht ist verschickt.", "Deine Nachricht wurde nicht verschickt."],
])("%s holds both answers the server leads back to, in its own language only", (address, sent, notSent) => {
  for (const [id, answer] of [["sent", sent], ["not-sent", notSent]] as const) {
    expect(elements(address, `main #${id}`)).toHaveLength(1);
    expect(textOf(address, `main #${id}`)).toStartWith(answer);
  }
  expect(textOf(address, "main #not-sent")).toContain("kontakt@t-haber.de");
});

test("a German form says that its answer is wanted in German, because the server leads back to an English address", () => {
  expect(elements(germanPage, "main form")[0]).toMatchObject({ "data-answer-in": "de" });
});

test.each([
  ["/privacy/", "Contact form"],
  ["/de/privacy/", "Kontaktformular"],
])("%s says what happens to a message", (address, heading) => {
  const [, section = ""] = /(<h2 id="contact-form"[\s\S]*?)(?=<h2)/.exec(read(address)) ?? [];
  expect(section).toContain(heading);
  expect(section).toContain("badge.t-haber.de");
});

test("the imprint and the footer of every page lead to the form in the same language", () => {
  expect(elements("/imprint/", `main .sl-markdown-content a[href="${page}"]`)).toHaveLength(1);
  expect(elements("/de/imprint/", `main .sl-markdown-content a[href="${germanPage}"]`)).toHaveLength(1);
  for (const address of ["/", "/faq/debugging/", "/imprint/"]) {
    expect(elements(address, `nav[aria-label="Legal"] a[href="${page}"]`)).toHaveLength(1);
    expect(elements(`/de${address}`, `nav[aria-label="Rechtliches"] a[href="${germanPage}"]`)).toHaveLength(1);
  }
});

test("the form is no part of the documentation for language models", () => {
  for (const file of ["/llms.txt", "/llms-full.txt"]) {
    expect(read(file)).not.toContain("https://better-thermostat.org/contact");
  }
});
