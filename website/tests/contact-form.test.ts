import { expect, test } from "bun:test";
import { finishedSite } from "./site";

const page = "/contact/";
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
test("the form posts the two fields the server reads, within its limits", () => {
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

test("every field has a label", () => {
  const fields = [...elements(page, "main form input"), ...elements(page, "main form textarea")];
  const labels = elements(page, "main form label").map((label) => label["for"]);
  expect(labels.toSorted()).toEqual(fields.map((field) => field["id"]).toSorted());
});

test("the field for robots is out of the way of people", () => {
  const [trap] = elements(page, 'main form input[name="website"]');
  expect(trap).toMatchObject({ tabindex: "-1", autocomplete: "off" });
  expect(trap).not.toHaveProperty("required");
  const [wrapper] = elements(page, "main form .robots");
  expect(wrapper).toBeDefined();
  const styles = [...read(page).matchAll(/<link[^>]*rel="stylesheet"[^>]*href="([^"]+)"/g)].map(([, file = ""]) => read(file));
  expect([read(page), ...styles].join("\n")).toMatch(/\.robots[^{},]*\{display:none\}/);
});

test("the page holds both answers the server leads back to, in both languages", () => {
  for (const [id, german, english] of [
    ["sent", "Danke, deine Nachricht ist verschickt.", "Thank you, your message has been sent."],
    ["not-sent", "Deine Nachricht wurde nicht verschickt.", "Your message was not sent."],
  ]) {
    expect(elements(page, `main #${id}`)).toHaveLength(1);
    expect(textOf(page, `main #${id}`)).toContain(german ?? "");
    expect(textOf(page, `main #${id}`)).toContain(english ?? "");
  }
  expect(textOf(page, "main #not-sent")).toContain("kontakt@t-haber.de");
});

test.each([
  ["de", "Kontaktformular"],
  ["en", "Contact form"],
])("the privacy page says in %s what happens to a message", (language, heading) => {
  const text = textOf("/privacy/", `main div[lang="${language}"]`);
  const section = text.slice(text.indexOf(heading));
  expect(text).toContain(heading);
  expect(section).toContain("badge.t-haber.de");
});

test("the imprint and the footer of every page lead to the form", () => {
  for (const language of ["de", "en"]) {
    expect(elements("/imprint/", `main div[lang="${language}"] a[href="${page}"]`)).toHaveLength(1);
  }
  for (const address of ["/", "/faq/debugging/", "/imprint/"]) {
    expect(elements(address, `nav[aria-label="Legal"] a[href="${page}"]`)).toHaveLength(1);
  }
});

test("the form is no part of the documentation for language models", () => {
  for (const file of ["/llms.txt", "/llms-full.txt"]) {
    expect(read(file)).not.toContain("https://better-thermostat.org/contact");
  }
});
