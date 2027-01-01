import { languageOf, type Language } from "./languages";

/** The language of the page that a script runs in. */
export const pageLanguage = (): Language => languageOf(document.documentElement.lang);
