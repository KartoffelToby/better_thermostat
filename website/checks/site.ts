import { existsSync } from "node:fs";
import { join, resolve } from "node:path";
import { unnamedHosts } from "./foreign-hosts";
import { amazonAddressesInFiles, paidLinksInPages } from "./paid-links";
import { isDeployment, placeholdersIn } from "./placeholders";

interface Rule {
  /** One line per problem, each starting with the address it was found at. */
  problems: (directory: string) => string[];
  /** What goes wrong when such a page is published, and what to write instead. */
  message: string;
  onlyWarns?: boolean;
}

const paidLinkMessage =
  "An Amazon link that is not marked as advertising breaks advertising law and the partner agreement, and one without our tracking ID earns nothing. " +
  'Write it in a page as <PaidLink productNumber="B07D37FKGY">Name of the product</PaidLink>, or with searchTerm="…", and put <PaidLinkNotice /> above the first one. ' +
  "Both components are in src/components/. The Markdown copies keep only the name.";

const unnamedHostMessage =
  "The browser of each visitor asks that server and sends it the IP address. A privacy page that does not name the server is wrong. " +
  "Name the host in docs/privacy.md and in docs/de/privacy.md, and say what is loaded from it. " +
  "Or copy the file into the website and load it from there.";

const placeholderMessage =
  "A placeholder is still in the website. Published like this, the imprint or the privacy page is incomplete, which breaks German law. " +
  "Replace each [[PLACEHOLDER: …]] in docs/imprint.mdx, docs/privacy.md and their translations in docs/de/ with what its text describes, " +
  "or delete the section its text says to delete.";

const rules: Rule[] = [
  {
    problems: (directory) => [...paidLinksInPages(directory), ...amazonAddressesInFiles(directory)],
    message: paidLinkMessage,
  },
  { problems: unnamedHosts, message: unnamedHostMessage },
  { problems: placeholdersIn, message: placeholderMessage, onlyWarns: !isDeployment(process.env) },
];

const directory = resolve(process.env.BT_WEBSITE_OUT_DIR ?? "dist");
if (!existsSync(join(directory, "index.html"))) {
  console.error(`There is no finished website in ${directory}. Run \`bun run build\` in website/.`);
  process.exit(1);
}

const found = rules
  .map((rule) => ({ ...rule, lines: rule.problems(directory) }))
  .filter(({ lines }) => lines.length > 0);
for (const { lines, message, onlyWarns } of found) {
  const heading = onlyWarns ? "Warning: this build is no deployment and goes on. A deployment stops here.\n" : "";
  console.error(`${heading}${lines.map((line) => `- ${line}`).join("\n")}\n${message}\n`);
}
if (found.some(({ onlyWarns }) => !onlyWarns)) process.exit(1);
