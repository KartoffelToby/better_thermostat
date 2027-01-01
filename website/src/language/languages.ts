/** The languages of the website. The first one lives at the root, every other one below a folder with its code. */
export const languages = { en: "English", de: "Deutsch" } as const;

export type Language = keyof typeof languages;

/** A text in every language of the website. */
export type Words = Readonly<Record<Language, string>>;

/** The pages that nobody translates, by their id or their path in `docs/`. */
export const onlyInEnglish = /^internals\//;

const isLanguage = (code: string): code is Language => Object.hasOwn(languages, code);

export const mainLanguage: Language = "en";
export const languageCodes = Object.keys(languages).filter(isLanguage);
export const translatedLanguages = languageCodes.filter((code) => code !== mainLanguage);

/** The language of a page, told by its id: `de/faq/window-sensor` is German. */
export function languageOf(id: string): Language {
  const [folder = ""] = id.split("/");
  return isLanguage(folder) ? folder : mainLanguage;
}

/** The id that a page and all its translations share. */
export function pageOf(id: string): string {
  const language = languageOf(id);
  return language === mainLanguage ? id : id.slice(language.length + 1);
}

/** The address of the same page in another language, from its address in English. */
export const inLanguage = (language: Language, address: string): string =>
  language === mainLanguage ? address : `/${language}${address}`;
