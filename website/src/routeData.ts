import { spawnSync } from 'node:child_process';
import { existsSync, realpathSync } from 'node:fs';
import { basename, dirname } from 'node:path';
import { defineRouteMiddleware, type StarlightRouteData } from '@astrojs/starlight/route-data';
import manifest from '../../custom_components/better_thermostat/manifest.json';
import { loadDevices } from './devices/load';
import { deviceEntries, testedHeadings } from './devices/status';
import { chosenLanguage } from './language/choice';
import { followVisitor } from './language/follow-visitor';
import { inLanguage, languageOf, mainLanguage, onlyInEnglish, pageOf, translatedLanguages, type Words } from './language/languages';
import { repository } from './repository';

// src/content/docs is a symlink to the repository's docs/ directory. Starlight
// derives the edit link and the last-updated date from the link's path, which
// GitHub cannot edit through and git has no history for.

function newestCommitDate(file: string): Date | undefined {
	// Starlight's fallback 404 page has an entry but no file.
	if (!existsSync(file)) return undefined;
	const realFile = realpathSync(file);
	const result = spawnSync('git', ['log', '--max-count=1', '--format=%ct', '--', basename(realFile)], {
		cwd: dirname(realFile),
		encoding: 'utf-8',
	});
	const timestamp = Number.parseInt(result.stdout?.trim() ?? '', 10);
	return Number.isNaN(timestamp) ? undefined : new Date(timestamp * 1000);
}

// What a page is, in schema.org terms, for search engines and language models:
// the home page describes the site and the integration, every other page is an
// article about it with its place below the home page.
function structuredData(route: StarlightRouteData, url: string): object[] {
	const { title, description } = route.entry.data;
	const root = new URL('/', url).href;
	const home = new URL(inLanguage(languageOf(route.id), '/'), url).href;
	const image = `${root}og.png`;
	const website = { '@type': 'WebSite', '@id': `${root}#website`, url: home, name: route.siteTitle };
	if (url === home) {
		return [
			{ ...website, description, inLanguage: route.lang },
			{
				'@type': 'SoftwareApplication',
				'@id': `${root}#software`,
				name: manifest.name,
				description,
				url: home,
				image,
				applicationCategory: 'UtilitiesApplication',
				applicationSubCategory: 'Home automation',
				operatingSystem: 'Home Assistant',
				softwareVersion: manifest.version,
				license: 'https://www.gnu.org/licenses/agpl-3.0.html',
				isAccessibleForFree: true,
				offers: { '@type': 'Offer', price: '0', priceCurrency: 'EUR' },
				downloadUrl: `${repository}/releases`,
				sameAs: [repository],
			},
		];
	}
	return [
		{
			'@type': 'TechArticle',
			headline: title,
			description,
			url,
			mainEntityOfPage: url,
			image,
			inLanguage: route.lang,
			dateModified: route.lastUpdated?.toISOString(),
			isPartOf: website,
			about: { '@id': `${root}#software`, '@type': 'SoftwareApplication', name: manifest.name, url: home },
			author: {
				'@type': 'Organization',
				name: `${manifest.name} contributors`,
				url: `${repository}/graphs/contributors`,
			},
			publisher: {
				'@type': 'Organization',
				name: manifest.name,
				url: home,
				logo: { '@type': 'ImageObject', url: `${root}apple-touch-icon.png` },
			},
		},
		{
			'@type': 'BreadcrumbList',
			itemListElement: [
				{ '@type': 'ListItem', position: 1, name: route.siteTitle, item: home },
				{ '@type': 'ListItem', position: 2, name: title, item: url },
			],
		},
	];
}

function addComponentHeadingsToContents(route: StarlightRouteData): void {
	if (pageOf(route.entry.id) !== 'working-devices/works-with') return;
	const shown = new Set<string>(deviceEntries(loadDevices()).map((entry) => entry.status));
	const items = Object.entries(testedHeadings)
		.filter(([status]) => shown.has(status))
		.map(([, { id, title }]) => ({ depth: 2, slug: id, text: title[languageOf(route.id)], children: [] }));
	route.toc?.items.splice(1, 0, ...items);
}

/** A page without a translation shows the English text on every address, so search engines only need the English one. */
function keepToEnglish(route: StarlightRouteData, canonical: { href?: string | boolean | undefined }): void {
	canonical.href = new URL(`/${pageOf(route.id)}/`, String(canonical.href)).href;
	route.head = route.head.filter(({ attrs }) => !attrs?.hreflang);
}

/** Runs before anything of an English page is drawn, right after the character set of the page is known. */
function followVisitorFrom(route: StarlightRouteData): void {
	if (languageOf(route.id) !== mainLanguage) return;
	const known = route.head.findIndex(({ attrs }) => attrs?.charset);
	const content = `(${followVisitor})(window, ${JSON.stringify(chosenLanguage)}, ${JSON.stringify(translatedLanguages)})`;
	route.head.splice(known + 1, 0, { tag: 'script', attrs: {}, content });
}

const sharedPicture: Words = {
	en: 'Better Thermostat logo: Smart TRV control for Home Assistant',
	de: 'Logo von Better Thermostat: kluge Heizkörpersteuerung für Home Assistant',
};

export const onRequest = defineRouteMiddleware((context) => {
	const route = context.locals.starlightRoute;
	route.head.push({ tag: 'meta', attrs: { property: 'og:image:alt', content: sharedPicture[languageOf(route.id)] } });
	addComponentHeadingsToContents(route);
	route.siteTitleHref = inLanguage(languageOf(route.id), '/');
	if (route.editUrl) {
		route.editUrl = new URL(route.editUrl.href.replace('/src/content/docs/', '/docs/'));
	}
	if (route.entry.data.lastUpdated !== false && !route.lastUpdated) {
		route.lastUpdated = newestCommitDate(route.entry.filePath);
	}

	// The canonical link is absent in a build without a site URL; the fallback
	// 404 page is no page of the documentation.
	const canonical = route.head.find(({ tag, attrs }) => tag === 'link' && attrs?.rel === 'canonical');
	const url = canonical?.attrs?.href;
	if (!canonical?.attrs || typeof url !== 'string' || route.entry.id === '404') return;
	followVisitorFrom(route);
	if (onlyInEnglish.test(pageOf(route.id))) keepToEnglish(route, canonical.attrs);
	if (route.isFallback) return;

	if (route.lastUpdated) {
		// The sitemap takes each page's <lastmod> from this tag.
		route.head.push({
			tag: 'meta',
			attrs: { property: 'article:modified_time', content: route.lastUpdated.toISOString() },
		});
	}
	route.head.push(
		// src/pages/[...slug].md.ts serves the page's Markdown copy; the home
		// page has an empty id here and `index` in the collection.
		{
			tag: 'link',
			attrs: { rel: 'alternate', type: 'text/markdown', href: `/${route.entry.id || 'index'}.md` },
		},
		{
			tag: 'script',
			attrs: { type: 'application/ld+json' },
			content: JSON.stringify({
				'@context': 'https://schema.org',
				'@graph': structuredData(route, url),
			}).replaceAll('<', '\\u003c'),
		},
	);
});
