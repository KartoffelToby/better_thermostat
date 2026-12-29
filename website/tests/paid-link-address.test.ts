import { expect, test } from "bun:test";
import { amazonLink } from "../src/paid-links/amazon";

test("a product number becomes the product page with the tracking ID and nothing else", () => {
  expect(amazonLink({ store: "de", productNumber: "B07D37FKGY" })).toBe(
    "https://www.amazon.de/dp/B07D37FKGY?tag=haber01-21",
  );
});

test("a search term becomes a search with the tracking ID, whatever characters it holds", () => {
  expect(amazonLink({ store: "de", searchTerm: "zigbee tür fenstersensor" })).toBe(
    "https://www.amazon.de/s?k=zigbee+t%C3%BCr+fenstersensor&tag=haber01-21",
  );
  const address = new URL(amazonLink({ store: "de", searchTerm: "a&tag=other-21#b?c=d" }));
  expect([...address.searchParams]).toEqual([
    ["k", "a&tag=other-21#b?c=d"],
    ["tag", "haber01-21"],
  ]);
  expect(address.hash).toBe("");
});

test.each([
  "",
  "B07D37FKG",
  "B07D37FKGYY",
  "b07d37fkgy",
  " B07D37FKGY",
  "B07D37FKGY\n",
  "A07D37FKGY",
  "B07D37FKG?",
  "B07D37/../",
  "https://www.amazon.de/dp/B07D37FKGY",
])("the malformed product number %j is refused by name", (productNumber) => {
  expect(() => amazonLink({ store: "de", productNumber })).toThrow(JSON.stringify(productNumber));
});

test("a link needs exactly one of product number and search term", () => {
  expect(() => amazonLink({ store: "de" })).toThrow("either a product number or a search term");
  expect(() => amazonLink({ store: "de", searchTerm: "  " })).toThrow("either a product number or a search term");
  expect(() => amazonLink({ store: "de", productNumber: "B07D37FKGY", searchTerm: "sensor" })).toThrow(
    "either a product number or a search term",
  );
});
