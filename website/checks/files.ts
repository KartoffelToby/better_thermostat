import { readFileSync } from "node:fs";
import { join } from "node:path";

export const filesOf = (directory: string, pattern: string): string[] =>
  [...new Bun.Glob(pattern).scanSync({ cwd: directory, dot: true })].sort();

export const contentOf = (directory: string, file: string): string => readFileSync(join(directory, file), "utf-8");

const binaryFile = /\.(?:png|jpe?g|gif|webp|avif|ico|woff2?|wasm|pagefind|pf_\w+)$/i;

export const textFilesBesidePages = (directory: string): string[] =>
  filesOf(directory, "**/*").filter((file) => !file.endsWith(".html") && !binaryFile.test(file));

/** The address a visitor opens for a file of the finished website. */
export const addressOf = (file: string): string => `/${file.replace(/(^|\/)index\.html$/, "$1")}`;
