type Browser = {
  navigator: Pick<Navigator, "languages">;
  location: Pick<Location, "pathname" | "search" | "hash" | "replace">;
  localStorage: Pick<Storage, "getItem">;
};

/**
 * Leads a visitor from an English page to the same page in their language: the
 * one they chose, or else the first one their browser asks for that we have.
 * A browser that remembers nothing stays, or it could never read English.
 *
 * Head.astro writes the source of this function into every English page, so
 * that it runs before the first paint. It must not use anything from outside
 * itself.
 */
export function followVisitor(browser: Browser, remembered: string, translated: readonly string[]): void {
  try {
    const known = ["en", ...translated];
    const wanted = [browser.localStorage.getItem(remembered) ?? "", ...browser.navigator.languages];
    const language = wanted.map((tag) => tag.toLowerCase().split("-")[0] ?? "").find((code) => known.includes(code));
    const { pathname, search, hash } = browser.location;
    if (language && language !== "en") browser.location.replace(`/${language}${pathname}${search}${hash}`);
  } catch {
    return;
  }
}
