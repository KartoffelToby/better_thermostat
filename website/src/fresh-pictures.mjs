const askAgain = "no-cache";

/**
 * Astro's development server tells the browser to keep every picture for a year,
 * and the address of a picture stays the same when its file changes. So a browser
 * went on showing old pictures. On the built site the addresses have fingerprints.
 */
export const freshPictures = () => ({
  name: "fresh-pictures",
  apply: /** @type {const} */ ("serve"),
  /** @param {{ middlewares: { use: (handle: any) => unknown } }} server */
  configureServer({ middlewares }) {
    middlewares.use((/** @type {any} */ request, /** @type {any} */ response, /** @type {() => void} */ next) => {
      if (request.url?.startsWith("/_image")) {
        const writeHead = response.writeHead.bind(response);
        response.writeHead = (/** @type {number} */ status, /** @type {Record<string, string>} */ headers) =>
          writeHead(status, { ...headers, "cache-control": askAgain });
      }
      next();
    });
  },
});
