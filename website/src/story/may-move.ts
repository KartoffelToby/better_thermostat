type Browser = Pick<Window, "matchMedia"> & {
  navigator: Navigator & { connection?: { saveData?: boolean } };
};

/**
 * Whether the picture may follow the scrolling: the screen fits `layout`, the
 * browser can unpack single frames, and the visitor has asked for neither less
 * motion nor less data.
 *
 * Story.astro also writes the source of this function into the page, so that
 * the answer is there before the first paint. It must not use anything from
 * outside itself.
 */
export function mayMove(browser: Browser, layout: string): boolean {
  const objections = [
    !browser.matchMedia(layout).matches,
    browser.matchMedia("(prefers-reduced-motion: reduce)").matches,
    browser.navigator.connection?.saveData,
    !("VideoDecoder" in browser),
  ];
  return !objections.includes(true);
}
