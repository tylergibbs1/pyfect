import { readFileSync } from 'node:fs';
import { structure, type StructuredData } from 'fumadocs-core/mdx-plugins';

// The search records of the API reference's pages, read from the generated JSON rather than
// from the compiled pages. Compiling a reference page highlights its code and lays out its
// tables; done for all of them in the one /api/search render, that took over a minute on CI.

interface DocstringSection {
  kind: string;
  value: unknown;
}

interface PyObject {
  path: string;
  description: string | null;
  docstring: DocstringSection[] | null;
}

interface PyModule extends PyObject {
  modules: Record<string, PyModule>;
  classes: Record<string, PyObject>;
}

/** What a page leads with: its description, or else its docstring's first text section. */
function lead(object: PyObject): string {
  if (object.description) return object.description;
  const text = object.docstring?.find((section) => section.kind === 'text')?.value;
  return typeof text === 'string' ? text : '';
}

/** The first record of a page's lead: the reference is indexed by name and summary line. */
function summary(object: PyObject): StructuredData {
  const { contents } = structure(lead(object));
  return { headings: [], contents: contents.slice(0, 1) };
}

/**
 * Each reference page's search record, by its file path under the reference's directory.
 * The paths are fumadocs-python's (`buildPages` with `groupBy: 'none'`): a module with classes
 * or submodules is a folder's `index.mdx`, the root module is `index.mdx`.
 */
export function referenceSearchData(file: string): Map<string, StructuredData> {
  const root = JSON.parse(readFileSync(file, 'utf-8')) as PyModule;
  const records = new Map<string, StructuredData>();
  const filePath = (path: string) =>
    (path === root.path ? '' : path.slice(root.path.length + 1)).replaceAll('.', '/');

  function visit(module: PyModule) {
    const classes = Object.values(module.classes);
    const modules = Object.values(module.modules);
    for (const cls of classes) records.set(`${filePath(cls.path)}.mdx`, summary(cls));
    for (const sub of modules) visit(sub);
    const dir = filePath(module.path);
    const folder = classes.length > 0 || modules.length > 0;
    records.set(!dir ? 'index.mdx' : folder ? `${dir}/index.mdx` : `${dir}.mdx`, summary(module));
  }
  visit(root);
  return records;
}
