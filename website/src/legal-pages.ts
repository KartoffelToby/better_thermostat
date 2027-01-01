import type { Words } from "./language/languages";

export const legalPages: readonly { id: string; name: Words }[] = [
  { id: "imprint", name: { en: "Imprint", de: "Impressum" } },
  { id: "privacy", name: { en: "Privacy", de: "Datenschutz" } },
  { id: "contact", name: { en: "Contact", de: "Kontakt" } },
];
