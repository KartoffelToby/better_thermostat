import { resolve, sep } from "node:path";
import { z } from "astro/zod";

const countries = {
  de: { host: "www.amazon.de", trackingId: "haber01-21" },
  gb: { host: "www.amazon.co.uk" },
  fr: { host: "www.amazon.fr" },
  it: { host: "www.amazon.it" },
  es: { host: "www.amazon.es" },
  nl: { host: "www.amazon.nl" },
  pl: { host: "www.amazon.pl" },
} satisfies Record<string, { host: string; trackingId?: string }>;

export type Store = keyof typeof countries;

/** Every country a product number can be written for, with or without a tracking ID. */
export const storeIds = Object.keys(countries) as [Store, ...Store[]];

interface PaidStore {
  host: string;
  shop: string;
  trackingId: string;
}

const trackingIdsByStore = z.partialRecord(z.enum(storeIds), z.string().min(1));

function trackingIdsOfATestBuild(): z.infer<typeof trackingIdsByStore> {
  const value = process.env.BT_TEST_TRACKING_IDS;
  if (!value) return {};
  const folder = resolve(process.env.BT_WEBSITE_OUT_DIR ?? "dist");
  if (!folder.includes(`${sep}.astro${sep}test-sites${sep}`)) {
    throw new Error(
      `BT_TEST_TRACKING_IDS gives made-up tracking IDs to a build of the tests, and ${folder} is none: its paid links would earn nothing. Unset BT_TEST_TRACKING_IDS, and write a real tracking ID into its line in src/paid-links/amazon.ts.`,
    );
  }
  return trackingIdsByStore.parse(JSON.parse(value));
}

const testTrackingIds = trackingIdsOfATestBuild();

function paidStoreOf(id: Store): [Store, PaidStore][] {
  const country: { host: string; trackingId?: string } = countries[id];
  const { host, trackingId = testTrackingIds[id] } = country;
  return trackingId ? [[id, { host, shop: host.replace(/^www\.amazon/, "Amazon"), trackingId }]] : [];
}

/** The stores a paid link can open: those with a tracking ID. */
export const stores: Partial<Record<Store, PaidStore>> = Object.fromEntries(storeIds.flatMap(paidStoreOf));

/** What a paid link opens: one product or one search, never an address. */
export interface PaidLinkTarget {
  store: Store;
  productNumber?: string | undefined;
  searchTerm?: string | undefined;
}

export const productNumberForm = /^B0[0-9A-Z]{8}$/;

function productPath(productNumber: string): string {
  if (!productNumberForm.test(productNumber)) {
    throw new Error(
      `${JSON.stringify(productNumber)} is no Amazon product number, so the paid link would open nothing or another product. Copy the ten characters after /dp/ from the address of the product page, such as B07D37FKGY.`,
    );
  }
  return `/dp/${productNumber}`;
}

/** The address of a paid link: the store, the product or the search, the tracking ID, and nothing else. */
export function amazonLink({ store, productNumber, searchTerm }: PaidLinkTarget): string {
  const term = searchTerm?.trim();
  if ((productNumber === undefined) === !term) {
    throw new Error("A paid link takes either a product number or a search term. Give it exactly one of the two.");
  }
  const paidStore = stores[store];
  if (!paidStore) {
    throw new Error(
      `The store "${store}" has no tracking ID, so a link to it earns nothing. Add trackingId to its line in src/paid-links/amazon.ts, or leave the link out.`,
    );
  }
  const address = new URL(`https://${paidStore.host}`);
  address.pathname = productNumber === undefined ? "/s" : productPath(productNumber);
  if (term) address.searchParams.set("k", term);
  address.searchParams.set("tag", paidStore.trackingId);
  return address.href;
}

/** One link for every product number whose store has a tracking ID, in the order of the countries above. */
export const paidLinkTargets = (productNumbers: Partial<Record<Store, string>> = {}) =>
  storeIds.flatMap((store) => {
    const productNumber = productNumbers[store];
    const shop = stores[store]?.shop;
    return productNumber && shop ? [{ store, productNumber, shop }] : [];
  });
