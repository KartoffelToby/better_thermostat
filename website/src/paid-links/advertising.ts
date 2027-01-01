import type { Words } from "../language/languages";

/** Stands right after every paid link, so that a visitor recognises it as advertising. */
export const advertisingMark: Words = { en: "paid link", de: "Anzeige" };

/** Amazon asks for this sentence on every page with a paid link, in the language of the page. */
export const requiredSentence: Words = {
  en: "As an Amazon Associate I earn from qualifying purchases.",
  de: "Als Amazon-Partner verdiene ich an qualifizierten Verkäufen.",
};
