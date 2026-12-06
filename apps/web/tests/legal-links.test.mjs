import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";

const read = (path) => readFileSync(join(process.cwd(), path), "utf8");

// Loads a module from src/lib with the given environment; its own src/lib
// imports load the same way, so the fixture follows the real module graph.
function loadLib(name, env) {
  const compiled = ts.transpileModule(read(`src/lib/${name}.ts`), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const module = { exports: {} };
  vm.runInNewContext(compiled, {
    module,
    exports: module.exports,
    URL,
    process: { env },
    require(specifier) {
      assert.match(specifier, /^@\/lib\/[\w-]+$/, `Unexpected module: ${specifier}`);
      return loadLib(specifier.slice("@/lib/".length), env);
    },
  });
  return module.exports;
}

function linksFor(legalBaseUrl) {
  return loadLib("public-links", { NEXT_PUBLIC_LEGAL_BASE_URL: legalBaseUrl });
}

const NAVIGATION_SOURCES = [
  "src/components/auth/auth-shell.tsx",
  "src/components/public-legal-footer.tsx",
  "src/components/settings/settings-dialog.tsx",
  "src/app/(app)/figures/page.tsx",
  "src/app/s/[id]/page.tsx",
  "src/components/participant-information.tsx",
  "src/components/search/public-web-search-approval.tsx",
];

test("only loopback hosts count as this machine", () => {
  const { isLoopbackUrl } = linksFor(undefined);
  for (const url of ["http://localhost/legal", "http://127.0.0.1:8080/legal", "http://[::1]/legal", "https://localhost/legal"]) {
    assert.equal(isLoopbackUrl(url), true, url);
  }
  for (const url of [
    "https://research.example.org/legal",
    "https://localhost.example.org/legal",
    "http://localhost.evil.test/legal",
    "http://192.168.1.20/legal",
    "not a url",
    "",
    null,
  ]) {
    assert.equal(isLoopbackUrl(url), false, String(url));
  }
});

test("a local workspace omits legal navigation but keeps acceptance links", () => {
  for (const base of ["http://localhost/legal", "http://127.0.0.1:8080/legal/"]) {
    const links = linksFor(base);
    assert.equal(links.legalDocumentsLocalOnly, true, base);
    for (const path of ["privacy", "terms", "imprint", "dpa", "report-illegal-content"]) {
      assert.equal(links.legalNavigationUrl(path), null, `${base} ${path}`);
    }
    const origin = base.replace(/\/legal\/?$/, "");
    assert.equal(links.publicLegalUrl("terms"), `${origin}/legal/terms`);
    assert.equal(links.publicLegalUrl("dpa"), `${origin}/legal/dpa`);
  }
});

test("a published legal location keeps every legal link", () => {
  const links = linksFor("https://research.example.org/legal/");
  assert.equal(links.legalDocumentsLocalOnly, false);
  assert.equal(links.legalNavigationUrl("privacy"), "https://research.example.org/legal/privacy");
  assert.equal(links.legalNavigationUrl("/imprint"), "https://research.example.org/legal/imprint");
  assert.equal(links.publicLegalUrl("terms"), "https://research.example.org/legal/terms");
});

test("missing legal configuration still yields no links of either kind", () => {
  for (const base of [undefined, "", "ftp://localhost/legal"]) {
    const links = linksFor(base);
    assert.equal(links.legalDocumentsLocalOnly, false, String(base));
    assert.equal(links.legalNavigationUrl("privacy"), null, String(base));
    assert.equal(links.publicLegalUrl("terms"), null, String(base));
  }
});

test("footers, settings and notices use the navigation helper", () => {
  for (const path of NAVIGATION_SOURCES) {
    const source = read(path);
    assert.match(source, /legalNavigationUrl\(/, path);
    assert.doesNotMatch(source, /publicLegalUrl/, path);
  }
  const reacceptance = read("src/components/legal-reacceptance.tsx");
  const informationLinks = reacceptance.slice(
    reacceptance.indexOf("function LegalInformationLinks("),
    reacceptance.indexOf("export function LegalReacceptance("),
  );
  assert.match(informationLinks, /legalNavigationUrl\("privacy"\)/);
  assert.match(informationLinks, /legalNavigationUrl\("imprint"\)/);
  const privacyUpdate = reacceptance.slice(reacceptance.indexOf("export function PrivacyUpdateNotice("));
  assert.match(privacyUpdate, /const privacyUrl = legalNavigationUrl\("privacy"\)/);
  const settings = read("src/components/settings/settings-dialog.tsx");
  assert.match(
    settings,
    /legalDocumentsLocalOnly\s*\?\s*\(isGerman \? "Dieser lokale Workspace veröffentlicht keine rechtlichen Dokumente\." : "This local workspace publishes no legal documents\."\)/,
  );
});

test("flows that require an acceptance keep the configured legal documents", () => {
  const register = read("src/app/(auth)/register/page.tsx");
  for (const document of ["terms", "privacy", "dpa"]) {
    assert.match(register, new RegExp(`const ${document}Url = publicLegalUrl\\("${document}"\\)`));
  }
  assert.match(register, /const legalDocumentsConfigured = Boolean\(termsUrl && privacyUrl && dpaUrl\)/);
  const reacceptance = read("src/components/legal-reacceptance.tsx");
  assert.match(reacceptance, /const termsUrl = publicLegalUrl\("terms"\)/);
  assert.match(reacceptance, /const dpaUrl = publicLegalUrl\("dpa"\)/);
  assert.match(reacceptance, /\(required\?\.terms && !termsUrl\) \|\| \(needDpa && !dpaUrl\)/);
});
