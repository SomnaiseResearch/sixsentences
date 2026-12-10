import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

import { defaultExport, sampleExtensions, workspaceLoader } from "./helpers/extension-harness.mjs";
import { createSourceLoader } from "./helpers/source-modules.mjs";

const APP_DIRECTORY = fileURLToPath(new URL("../", import.meta.url));
const read = (path) => readFileSync(join(APP_DIRECTORY, path), "utf8");
const markup = (type, props = null) => renderToStaticMarkup(createElement(type, props));
const inline = ({ children }) => createElement("div", null, children);

const REGISTER_STUBS = {
  "@/lib/signup-control": {
    useSignupStatus: () => ({ enabled: true, isPending: false, isError: false, versions: { terms: "t", privacy: "p", dpa: "d" } }),
  },
  "@/lib/public-links": { publicLegalUrl: (path) => `https://legal.example.org/${path}` },
  "@/components/auth/auth-shell": defaultExport(inline),
  "@/components/auth/google-auth-button": { GoogleAuthButton: () => null, AuthMethodDivider: () => null },
  "@/lib/api": { api: {} },
};

/** The registration page as markup with `webExtensions`, or as the community renders it. */
function registerPage(webExtensions) {
  const { load } = workspaceLoader({ webExtensions, me: null, overrides: REGISTER_STUBS });
  return markup(load("app/(auth)/register/page.tsx").default);
}

test("registration fields add checkboxes after the legal confirmations and their answers join the request", () => {
  const community = registerPage();
  const sample = registerPage(sampleExtensions());

  assert.ok(!community.includes("sample updates"));
  assert.ok(
    sample.includes(
      'for the responsible person or organisation.</p><label class="flex cursor-pointer items-start gap-3 text-[0.75rem] leading-relaxed text-muted-foreground"><input type="checkbox" class="mt-0.5 size-4 shrink-0 accent-moss"/><span>Send me sample updates.</span></label></div>',
    ),
  );
  assert.equal(sample.replace(/<label class="flex cursor-pointer items-start gap-3 text-\[0\.75rem\][\s\S]*?<\/label>/, ""), community);

  const register = read("src/app/(auth)/register/page.tsx");
  assert.match(
    register,
    /marketing_consent: false,\s*\.\.\.Object\.fromEntries\(extensionFields\.map\(\(field\) => \[field\.name, extensionAnswers\[field\.name\] === true\]\)\),\s*\};/,
  );
  assert.match(register, /^  const extensionFields = registrationFields\(\);$/m);
});

test("sign-out clears the storage keys and prefixes extensions name, together with the community's own", () => {
  const { load } = workspaceLoader({ webExtensions: sampleExtensions() });
  const { signOutStorage } = load("extensions/registry.ts");
  assert.deepEqual(signOutStorage, {
    session: { keys: [], prefixes: ["six:sample:"] },
    local: { keys: ["six:sample-draft"], prefixes: [] },
  });

  const auth = read("src/lib/auth.tsx");
  const clearing = auth.slice(auth.indexOf("function clearExtensionStorage"), auth.indexOf("export function AuthProvider"));
  assert.match(clearing, /\[\(\) => window\.sessionStorage, signOutStorage\.session\]/);
  assert.match(clearing, /\[\(\) => window\.localStorage, signOutStorage\.local\]/);
  assert.match(clearing, /clearMatchingStorageEntries\(storage\(\), new Set\(entries\.keys\), entries\.prefixes\)/);
  assert.doesNotMatch(auth.slice(0, auth.indexOf("function clearMatchingStorageEntries")), /signOutStorage\./, "the registry is read only when an identity changes");
});

const PICKER_STUBS = (catalog) => ({
  "@/hooks/queries": { useModels: () => ({ data: catalog }) },
  "@/components/ui/tooltip": { Tooltip: inline, TooltipContent: () => null, TooltipTrigger: inline },
});
const CATALOG = {
  content_scope: "private",
  routing_mode: "configured-route",
  default_id: "open-model",
  models: [
    { id: "open-model", label: "Open model", tagline: "Available.", tagline_de: "Verfügbar.", impact: "low", reasoning: false, default: true, locked: false },
    { id: "locked-model", label: "Locked model", tagline: "Reserved.", tagline_de: "Reserviert.", impact: "high", reasoning: true, default: false, locked: true },
  ],
};

/** The model picker menu as markup, with `webExtensions` or as the community renders it. */
function modelPicker(webExtensions) {
  const { load } = workspaceLoader({ webExtensions, overrides: PICKER_STUBS(CATALOG) });
  return markup(load("components/search/model-picker.tsx").default, { value: "locked-model", onChange() {} });
}

test("the model picker lists locked models disabled only when an extension asks, and never selects one", () => {
  const community = modelPicker();
  const showing = modelPicker([{ id: "models", modelPicker: { showLockedModels: true } }]);

  assert.ok(!community.includes("Locked model"));
  assert.ok(showing.includes("Locked model"));
  assert.ok(showing.includes("Locked</span>"));
  assert.equal(modelPicker([{ id: "models", modelPicker: { showLockedModels: false } }]), community);
  for (const html of [community, showing]) assert.ok(html.includes("Open model"), "the locked choice falls back to the default");
});

/** The product tour's community steps with extension steps added, evaluated from its source. */
function tourWith(webExtensions, isGerman = false) {
  const path = "src/components/tour/product-tour.tsx";
  const source = read(path);
  const ast = ts.createSourceFile(path, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const parts = [];
  ts.forEachChild(ast, (node) => {
    if (ts.isFunctionDeclaration(node) && ["tourSteps", "withExtensionSteps"].includes(node.name?.text)) parts.push(node.getText(ast));
    if (ts.isVariableStatement(node) && node.getText(ast).includes("reportedTourStepFailures")) parts.push(node.getText(ast));
  });
  const registry = createSourceLoader({
    overrides: { "@sixsentences/web-extensions": { webExtensions } },
  })("extensions/registry.ts");
  const logged = [];
  const context = {
    extensionTourSteps: registry.extensionTourSteps,
    extensionText: registry.extensionText,
    console: { error: (...args) => logged.push(args) },
  };
  vm.runInNewContext(
    ts.transpileModule(`${parts.join("\n")}\nglobalThis.steps = withExtensionSteps(tourSteps(${isGerman}), ${isGerman});`, {
      compilerOptions: { target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.Preserve },
    }).outputText,
    context,
  );
  return { steps: JSON.parse(JSON.stringify(context.steps)), logged };
}

test("an extension tour step follows its community step in the interface language", () => {
  const community = tourWith([]).steps;
  const { steps } = tourWith(sampleExtensions());
  const german = tourWith(sampleExtensions(), true).steps;
  const gallery = community.findIndex((step) => step.target === "figures-gallery");

  assert.equal(steps.length, community.length + 1);
  assert.deepEqual(
    steps[gallery + 1],
    {
      target: "sample-meter",
      route: "figures",
      chapter: "Sample",
      title: "The sample meter",
      body: "The sample meter shows what the sample deployment counts.",
      hint: "Sample hint.",
      features: ["One sample feature"],
      placement: "right",
      padding: 8,
      desktopOnly: true,
    },
  );
  assert.equal(steps[gallery].target, "figures-gallery");
  assert.equal(german[gallery + 1].title, "Der Beispielzähler");
  assert.deepEqual(steps.filter((_, index) => index !== gallery + 1).map((step) => step.title), community.map((step) => step.title));
});

test("a tour step after an unknown target is left out and named once in the log", () => {
  const { steps, logged } = tourWith([
    { id: "lost", tourSteps: [{ id: "lost-step", after: "missing-target", chapter: "C", title: "Lost", body: "B" }] },
  ]);
  assert.ok(!steps.some((step) => step.title === "Lost"));
  assert.equal(logged.length, 1);
  assert.match(logged[0][0], /"lost-step" follows the unknown tour target "missing-target"/);
  assert.match(read("src/components/tour/product-tour.tsx"), /const productSteps = useMemo\(\(\) => withExtensionSteps\(tourSteps\(isGerman\), isGerman\), \[isGerman\]\);/);
});

/** The API client with `webExtensions`, answering every request with `status` and `detail`. */
function client(webExtensions, status, detail) {
  const window = {
    localStorage: { getItem: () => "token", setItem() {}, removeItem() {} },
    dispatchEvent() {},
  };
  const fetch = async () =>
    new Response(JSON.stringify({ detail }), { status, headers: { "Content-Type": "application/json" } });
  const overrides = webExtensions ? { "@sixsentences/web-extensions": { webExtensions } } : {};
  return createSourceLoader({ overrides, globals: { window, fetch } })("lib/api.ts");
}

async function messageFor(webExtensions, status, detail) {
  try {
    await client(webExtensions, status, detail).apiRequest("/sample", { method: "POST" });
  } catch (error) {
    return error.message;
  }
  assert.fail("the request should fail");
}

test("extension error copy names stable codes; 401 and 403 keep the status copy, and nothing changes without it", async () => {
  const copy = [
    {
      id: "copy",
      errorMessages: {
        sample_refused: "The sample deployment refused this request.",
        capacity_exhausted: "The sample allowance is used up.",
      },
    },
  ];
  const cases = [
    [409, { code: "sample_refused" }],
    [503, { code: "sample_refused" }],
    [402, { code: "capacity_exhausted" }],
    [401, { code: "sample_refused" }],
    [403, { code: "sample_refused" }],
    [409, { code: "unknown_code" }],
    [422, { detail: { code: "sample_refused" } }],
  ];
  const community = [];
  for (const [status, detail] of cases) community.push(await messageFor(undefined, status, detail));
  assert.deepEqual(community, [
    "This item changed in the meantime. Refresh and try again.",
    "Something went wrong on our side. Please try again in a moment.",
    "The requested resources are not available on this deployment. Choose a smaller request or contact the workspace operator.",
    "Your session is no longer valid. Please sign in again.",
    "You don't have permission to do that.",
    "This item changed in the meantime. Refresh and try again.",
    "That didn't work with the current input. Review it and try again.",
  ]);
  const extended = [];
  for (const [status, detail] of cases) extended.push(await messageFor(copy, status, detail));
  assert.deepEqual(extended, [
    "The sample deployment refused this request.",
    "Something went wrong on our side. Please try again in a moment.",
    "The sample allowance is used up.",
    community[3],
    community[4],
    community[5],
    "The sample deployment refused this request.",
  ]);
  assert.equal(await messageFor([{ id: "empty", errorMessages: {} }], 409, { code: "sample_refused" }), community[0]);
  assert.match(read("src/lib/api.ts"), /extensionErrorMessage\(res\.status, payload\) \?\? userFacingApiErrorMessage\(res\.status, payload\)/);
  assert.doesNotMatch(read("src/lib/user-facing-error.ts"), /^import /m);
});

test("public build settings of an extension are validated and reach only the build command", async () => {
  const { extensionPublicEnvironment } = await import("../scripts/web-extension-public-env.mjs");

  assert.deepEqual(extensionPublicEnvironment(""), {});
  assert.deepEqual(extensionPublicEnvironment(undefined), {});
  assert.deepEqual(
    extensionPublicEnvironment(" NEXT_PUBLIC_EXTENSION_SITE_ID=1a2b-3c4d\n NEXT_PUBLIC_EXTENSION_HOST=https://example.org/path NEXT_PUBLIC_EXTENSION_EMPTY= "),
    {
      NEXT_PUBLIC_EXTENSION_SITE_ID: "1a2b-3c4d",
      NEXT_PUBLIC_EXTENSION_HOST: "https://example.org/path",
      NEXT_PUBLIC_EXTENSION_EMPTY: "",
    },
  );
  for (const [setting, message] of [
    ["NEXT_PUBLIC_SIX_API_URL=https://example.org", /only takes NEXT_PUBLIC_EXTENSION_<NAME>=<value> pairs, but holds: NEXT_PUBLIC_SIX_API_URL/],
    ["NEXT_PUBLIC_EXTENSION_lower=1", /but holds: NEXT_PUBLIC_EXTENSION_lower/],
    ["NEXT_PUBLIC_EXTENSION_FLAG", /but holds: NEXT_PUBLIC_EXTENSION_FLAG/],
    ["NEXT_PUBLIC_EXTENSION_ID=a;b", /The value of NEXT_PUBLIC_EXTENSION_ID may only use/],
    ["NEXT_PUBLIC_EXTENSION_ID=$(id)", /The value of NEXT_PUBLIC_EXTENSION_ID may only use/],
    ["NEXT_PUBLIC_EXTENSION_ID=a NEXT_PUBLIC_EXTENSION_ID=b", /sets NEXT_PUBLIC_EXTENSION_ID more than once/],
  ]) {
    assert.throws(() => extensionPublicEnvironment(setting), message, setting);
  }

  const script = join(APP_DIRECTORY, "scripts/web-extension-public-env.mjs");
  const printed = execFileSync(
    process.execPath,
    [script, process.execPath, "-e", "process.stdout.write(JSON.stringify([process.env.NEXT_PUBLIC_EXTENSION_SITE_ID ?? null, process.env.NEXT_PUBLIC_SIX_API_URL ?? null]))"],
    { env: { ...process.env, SIX_WEB_EXTENSION_PUBLIC_ENV: "NEXT_PUBLIC_EXTENSION_SITE_ID=site-1", NEXT_PUBLIC_SIX_API_URL: "/api" }, encoding: "utf8" },
  );
  assert.deepEqual(JSON.parse(printed.slice(printed.indexOf("["))), ["site-1", "/api"]);
  const refused = spawnSync(process.execPath, [script, process.execPath, "-e", "process.exit(0)"], {
    env: { ...process.env, SIX_WEB_EXTENSION_PUBLIC_ENV: "NEXT_PUBLIC_SIX_API_URL=https://example.org" },
    encoding: "utf8",
  });
  assert.equal(refused.status, 1);
  assert.match(refused.stderr, /but holds: NEXT_PUBLIC_SIX_API_URL/);
  const failing = spawnSync(process.execPath, [script, process.execPath, "-e", "process.exit(3)"], { encoding: "utf8" });
  assert.equal(failing.status, 3);
});

test("slots pass the desktop client and the session purpose on to their components", () => {
  const desktopClient = { status: "available", platforms: ["macos"], download_url: "/client.zip", minimum_version: null };
  const { load } = workspaceLoader({ webExtensions: sampleExtensions() });
  const { ExtensionSlot } = load("extensions/components.tsx");

  assert.equal(
    markup(ExtensionSlot, { name: "desktop-client-start", sessionPurpose: "brainstorm", desktopClient }),
    '<span data-sample="desktop-client-start">Sample client for brainstorms</span>',
  );
  assert.equal(
    markup(ExtensionSlot, { name: "desktop-client-actions", sessionPurpose: "conversation", desktopClient: { ...desktopClient, status: "unavailable" } }),
    '<span data-sample="desktop-client-actions">Sample client unavailable</span>',
  );
  const community = workspaceLoader().load("extensions/components.tsx");
  assert.equal(markup(community.ExtensionSlot, { name: "desktop-client-start", desktopClient }), "");
});

test("an extension module that imports the auth module can load inside the registry", () => {
  const sample = new URL("./fixtures/web-extension/src/extensions/sample/index.ts", import.meta.url);
  let load;
  const lazyExtension = new Proxy({}, { get: (_, name) => (name === "__esModule" ? true : load(sample)[name]) });
  load = createSourceLoader({
    overrides: {
      "@sixsentences/web-extensions": lazyExtension,
      "next/navigation": { usePathname: () => "/", useRouter: () => ({ push() {}, replace() {} }) },
    },
  });

  const api = load("lib/api.ts");
  const auth = load("lib/auth.tsx");
  const registry = load("extensions/registry.ts");
  assert.equal(typeof api.apiRequest, "function");
  assert.equal(typeof auth.AuthProvider, "function");
  assert.deepEqual(registry.signOutStorage.session.prefixes, ["six:sample:"]);
  assert.equal(typeof load("extensions/features.ts").useFeatureLocks, "function");
});

