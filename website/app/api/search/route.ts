import { referenceDir, referenceFile, source } from '@/lib/source';
import { referenceSearchData } from '@/lib/reference-search';
import { createFromSource } from 'fumadocs-core/search/server';
import type { StructuredData } from 'fumadocs-core/mdx-plugins';

type Page = ReturnType<typeof source.getPages>[number];

// The API reference is thousands of pages: each is indexed by its name and summary line, read
// from the generated JSON. Compiling every reference page here to read its records took this
// one route over Next's 60-second limit on CI, and their full text made the static index too
// large to serve (scripts/check-search-size.mjs).
const reference = referenceSearchData(referenceFile);

async function structuredData(page: Page): Promise<StructuredData> {
  if (page.path.startsWith(`${referenceDir}/`)) {
    const records = reference.get(page.path.slice(referenceDir.length + 1));
    if (!records) throw new Error(`No search records for the reference page ${page.path}`);
    return records;
  }
  const data = page.data as {
    structuredData?: StructuredData;
    load?: () => Promise<{ structuredData: StructuredData }>;
  };
  if (data.structuredData) return data.structuredData;
  if (data.load) return (await data.load()).structuredData;
  throw new Error(`No structured data to index for ${page.url}`);
}

async function buildIndex(page: Page) {
  return {
    id: page.url,
    url: page.url,
    title: page.data.title ?? page.url,
    description: page.data.description,
    structuredData: await structuredData(page),
  };
}

// Built once at build time and served as a static file (see components/command-menu.tsx).
export const revalidate = false;
const search = createFromSource(source, { buildIndex });

// Next fails a static route that takes over 60 seconds: the build log shows the margin.
export async function GET(): Promise<Response> {
  const start = performance.now();
  const response = await search.staticGET();
  const seconds = (performance.now() - start) / 1000;
  console.log(`Built the search index of ${source.getPages().length} pages in ${seconds.toFixed(1)} s.`);
  return response;
}
