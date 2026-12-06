import { readFileSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";

const APP_ROOT = new URL("../../", import.meta.url);
const SOURCE_ROOT = new URL("src/", APP_ROOT);
const SUFFIXES = ["", ".ts", ".tsx", "/index.ts", "/index.tsx"];
const nodeRequire = createRequire(import.meta.url);

// Exact tsconfig path aliases, such as the default web extension module.
const PATH_ALIASES = Object.fromEntries(
  Object.entries(
    JSON.parse(readFileSync(new URL("tsconfig.json", APP_ROOT), "utf8")).compilerOptions.paths,
  )
    .filter(([alias]) => !alias.includes("*"))
    .map(([alias, [target]]) => [alias, new URL(target, APP_ROOT)]),
);

function isFile(url) {
  try {
    return statSync(url).isFile();
  } catch {
    return false;
  }
}

function resolveSource(specifier, parent) {
  const base = specifier.startsWith("@/")
    ? new URL(specifier.slice(2), SOURCE_ROOT)
    : new URL(specifier, parent);
  return SUFFIXES.map((suffix) => new URL(`${base.href}${suffix}`)).find(isFile) ?? null;
}

/**
 * Loads web app sources without a bundler: TypeScript and JSX are transpiled,
 * `@/` maps to src/, tsconfig aliases apply, `overrides` replace modules by
 * specifier, and `globals` become free names such as window or fetch.
 */
export function createSourceLoader({ overrides = {}, globals = {} } = {}) {
  const cache = new Map();
  const names = Object.keys(globals);
  const values = names.map((name) => globals[name]);

  function requireFrom(specifier, parent) {
    if (Object.hasOwn(overrides, specifier)) return overrides[specifier];
    if (Object.hasOwn(PATH_ALIASES, specifier)) return load(PATH_ALIASES[specifier]);
    if (specifier.startsWith("@/") || specifier.startsWith(".")) {
      const target = resolveSource(specifier, parent);
      if (!target) throw new Error(`Cannot resolve ${specifier} from ${parent.pathname}`);
      return load(target);
    }
    return nodeRequire(specifier);
  }

  function load(url) {
    const cached = cache.get(url.href);
    if (cached) return cached.exports;
    const module = { exports: {} };
    cache.set(url.href, module);
    const { outputText } = ts.transpileModule(readFileSync(url, "utf8"), {
      fileName: url.pathname,
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        jsx: ts.JsxEmit.ReactJSX,
        esModuleInterop: true,
      },
    });
    try {
      vm.compileFunction(outputText, ["require", "module", "exports", ...names], {
        filename: url.pathname,
      })((specifier) => requireFrom(specifier, url), module, module.exports, ...values);
    } catch (error) {
      cache.delete(url.href);
      throw error;
    }
    return module.exports;
  }

  return (path) => load(path instanceof URL ? path : new URL(path, SOURCE_ROOT));
}
