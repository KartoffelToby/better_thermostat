/** Runs a script from `public/` through a tag of its own, because Vite's dev server refuses to import such a file. */
export function runScript(address: string, page: Document = document): Promise<void> {
  const tag = page.createElement("script");
  tag.type = "module";
  tag.src = address;
  return new Promise((done, failed) => {
    tag.addEventListener("load", () => done());
    tag.addEventListener("error", () => failed(new Error(`${address} could not be loaded.`)));
    page.head.append(tag);
  });
}
