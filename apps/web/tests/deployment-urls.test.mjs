import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import ts from "typescript";

const read = (path) => readFileSync(join(process.cwd(), path), "utf8");

function sourceFiles(directory) {
  return readdirSync(join(process.cwd(), directory), { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name);
    return entry.isDirectory() ? sourceFiles(path) : [path];
  });
}

function load(path, { dependencies = {}, env = {}, window } = {}) {
  const compiled = ts.transpileModule(read(path), {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const module = { exports: {} };
  new Function("require", "module", "exports", "process", "window", compiled)(
    (name) => {
      assert.ok(name in dependencies, `Unexpected module: ${name}`);
      return dependencies[name];
    },
    module,
    module.exports,
    { env },
    window,
  );
  return module.exports;
}

const urls = load("src/lib/deployment-urls.ts");
const { absoluteBaseUrl, apiBaseUrl, configuredBaseUrl } = urls;

test("an unconfigured API means /api on the page's origin, and the local API under next dev", () => {
  for (const value of [undefined, "", "   "]) {
    assert.equal(apiBaseUrl(value, "production"), "/api");
    assert.equal(apiBaseUrl(value, undefined), "/api");
    assert.equal(apiBaseUrl(value, "development"), "http://127.0.0.1:8000");
  }
});

test("an explicit API address still overrides the same-origin default", () => {
  assert.equal(apiBaseUrl("https://research.example.org/api/", "production"), "https://research.example.org/api");
  assert.equal(apiBaseUrl("http://127.0.0.1:8000", "production"), "http://127.0.0.1:8000");
  assert.equal(apiBaseUrl("/backend", "development"), "/backend");
});

test("configured bases are absolute HTTP(S) URLs or, where allowed, same-origin paths", () => {
  assert.equal(configuredBaseUrl("https://research.example.org/legal/"), "https://research.example.org/legal");
  assert.equal(configuredBaseUrl("HTTPS://Research.Example.org"), "https://research.example.org");
  assert.equal(configuredBaseUrl("/legal"), null, "an app origin is never a path");
  assert.equal(configuredBaseUrl("/legal", true), "/legal");
  assert.equal(configuredBaseUrl(" /legal// ", true), "/legal");
  for (const rejected of [
    "/",
    "//evil.example/legal",
    "/\\evil.example",
    "/legal?x=1",
    "/le gal",
    "legal",
    "javascript:alert(1)",
    "ftp://files.example.org",
    "https://user:secret@research.example.org",
    "https://research.example.org/?q=1",
    "https://research.example.org/#top",
  ]) {
    assert.equal(configuredBaseUrl(rejected, true), null, rejected);
  }
});

test("a same-origin base resolves against the origin that served the page", () => {
  assert.equal(absoluteBaseUrl("/api", "https://research.example.org"), "https://research.example.org/api");
  assert.equal(absoluteBaseUrl("/api", "http://localhost"), "http://localhost/api");
  assert.equal(absoluteBaseUrl("http://127.0.0.1:8000", "http://localhost:3000"), "http://127.0.0.1:8000");
});

test("legal links follow a same-origin legal path and still invent none", () => {
  const links = (value) => load("src/lib/public-links.ts", {
    dependencies: { "@/lib/deployment-urls": urls },
    env: { NEXT_PUBLIC_LEGAL_BASE_URL: value },
  });
  assert.equal(links("/legal").publicLegalUrl("privacy"), "/legal/privacy");
  assert.equal(links("https://research.example.org/legal").publicLegalUrl("/terms"), "https://research.example.org/legal/terms");
  for (const missing of ["", undefined, "//evil.example"]) {
    assert.equal(links(missing).publicLegalUrl("privacy"), null, String(missing));
  }
});

test("a full API address resolves in the browser and never during server rendering", () => {
  let store;
  const { useApiUrl } = load("src/hooks/use-api-url.ts", {
    dependencies: {
      react: {
        useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot) {
          store = { subscribe, getSnapshot, getServerSnapshot };
          return getSnapshot();
        },
      },
      "@/lib/api": { API_URL: "/api" },
      "@/lib/deployment-urls": urls,
    },
    window: { location: { origin: "https://research.example.org" } },
  });
  assert.equal(useApiUrl(), "https://research.example.org/api");
  assert.equal(store.getServerSnapshot(), "/api");
  assert.equal(typeof store.subscribe(() => {}), "function");
});

test("no client code requires the API base or app origin to be absolute at build time", () => {
  const sources = sourceFiles("src").filter((path) => /\.tsx?$/.test(path)).map(read).join("\n");
  assert.doesNotMatch(sources, /new URL\(API_URL\)/);
  assert.match(
    read("src/lib/api.ts"),
    /export const API_URL = apiBaseUrl\(\s*process\.env\.NEXT_PUBLIC_SIX_API_URL,\s*process\.env\.NODE_ENV,\s*\)/,
  );
  assert.match(read("src/app/(app)/docs/page.tsx"), /const apiUrl = useApiUrl\(\);/);
  assert.match(read("src/components/library/browser-capture-connect.tsx"), /API: \{hostnameOf\(apiUrl\)\}/);
  const layout = read("src/app/layout.tsx");
  assert.match(layout, /configuredBaseUrl\(process\.env\.NEXT_PUBLIC_APP_URL\)/);
  assert.match(layout, /metadataBase: APP_URL \? new URL\(APP_URL\) : null/);
  assert.doesNotMatch(layout, /localhost/);
});
