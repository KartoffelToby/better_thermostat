import { withoutEscapes } from "./escapes";

const label = "(?:[a-z0-9-]+-)?(?:amazon|amzn)(?:-[a-z0-9-]+)?";
const amazonHost = new RegExp(`(?:^|\\.)${label}(?:\\.[a-z]{2,4}){1,2}$|\\.amazon$|^(?:www\\.)?a\\.co$`);
const hostInText =
  /(\/\/(?:[^\s/@"'<>]*@)?)?(?<![\w-])((?:[\w-]+\.)+[a-z]{2,})\.?(?::\d+)?([/?#])?/gi;

/** Whether a host belongs to Amazon: a store of any country, a short link or an image server. */
export const isAmazonHost = (host: string): boolean => amazonHost.test(host.toLowerCase().replace(/\.$/, ""));

/** The Amazon hosts a text names as an address. "Amazon.de" as the name of the shop is none. */
export function amazonHostsIn(text: string): string[] {
  const readable = withoutEscapes(text);
  if (!/amazon|amzn|a\.co/i.test(readable)) return [];
  return [...readable.matchAll(hostInText)]
    .filter(([, scheme, host = "", path]) => (scheme || path || /^www\./i.test(host)) && isAmazonHost(host))
    .map(([, , host = ""]) => host);
}
