import { parseFragment } from "parse5";

function withoutEntities(text: string): string {
  if (!text.includes("&")) return text;
  const [textarea] = parseFragment(`<textarea>${text.replaceAll("<", " <\u200b")}`).childNodes;
  const characters = textarea && "childNodes" in textarea ? textarea.childNodes : [];
  return characters.map((node) => ("value" in node ? node.value : "")).join("");
}

export const withoutEscapes = (text: string): string =>
  withoutEntities(text)
    .replace(/%([2-7][0-9a-f])/gi, (_, code: string) => String.fromCharCode(Number.parseInt(code, 16)))
    .replace(/\\(?=[!-/:-@[-`{-~])/g, "")
    .normalize("NFKC");
