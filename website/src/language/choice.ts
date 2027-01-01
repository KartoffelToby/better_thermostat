/** Where the browser keeps the language that a visitor chose. The privacy page names it. */
export const chosenLanguage = "bt-language";

type Browser = {
  document: Pick<EventTarget, "addEventListener">;
  location: Pick<Location, "hash">;
  localStorage: Pick<Storage, "getItem" | "setItem">;
};

/** A browser may forbid to keep anything. The switch works there as well, and only forgets. */
function keep(browser: Browser, language: string, onlyIfUndecided = false): void {
  try {
    if (onlyIfUndecided && browser.localStorage.getItem(chosenLanguage)) return;
    browser.localStorage.setItem(chosenLanguage, language);
  } catch {
    return;
  }
}

/** The three ways to open a link: with a click, with the middle button and through its menu. */
const openings = ["click", "auxclick", "contextmenu"] as const;

/**
 * Remembers the language a visitor picks in the switch, and lets the link open
 * at the heading they are reading.
 *
 * It also remembers the language of a form that leads to another server: that
 * server leads back to an English address, and from there the visitor goes on
 * to their language. A choice in the switch counts more.
 */
export function rememberChoices(browser: Browser): void {
  const pick = ({ target }: Event): void => {
    const link = (target as Partial<Element> | null)?.closest?.<HTMLAnchorElement>("[data-languages] a");
    if (!link) return;
    link.hash = browser.location.hash;
    keep(browser, link.hreflang);
  };
  for (const opening of openings) browser.document.addEventListener(opening, pick);
  browser.document.addEventListener("submit", ({ target }) => {
    const language = (target as Partial<HTMLFormElement> | null)?.dataset?.answerIn;
    if (language) keep(browser, language, true);
  });
}
