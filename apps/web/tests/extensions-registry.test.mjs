import assert from "node:assert/strict";
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { applyWebExtension, overlayFiles } from "../scripts/apply-web-extension.mjs";
import { createSourceLoader } from "./helpers/source-modules.mjs";

const APP_DIRECTORY = fileURLToPath(new URL("../", import.meta.url));
const OVERLAY_DIRECTORY = fileURLToPath(new URL("./fixtures/web-extension/", import.meta.url));
const SAMPLE_MODULE = new URL("./fixtures/web-extension/src/extensions/sample/index.ts", import.meta.url);
const OWNER = { role: "owner", language: "en" };
const MEMBER = { role: "member", language: "en" };

const read = (path) => readFileSync(join(APP_DIRECTORY, path), "utf8");
const ids = (items) => items.map((item) => item.id);

function sourceFiles(directory) {
  return readdirSync(join(APP_DIRECTORY, directory), { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name);
    return entry.isDirectory() ? sourceFiles(path) : [path];
  });
}

/** Loads the registry and its components with `webExtensions` in place of the selected module. */
function withExtensions(webExtensions, pathname = "/") {
  const load = createSourceLoader({
    overrides: {
      "@sixsentences/web-extensions": { webExtensions },
      "next/navigation": { usePathname: () => pathname },
    },
  });
  return {
    registry: load("extensions/registry.ts"),
    components: load("extensions/components.tsx"),
  };
}

function sampleExtensions() {
  return createSourceLoader()(SAMPLE_MODULE).webExtensions;
}

function captureConsoleErrors(action) {
  const original = console.error;
  const calls = [];
  console.error = (...args) => calls.push(args);
  try {
    action();
  } finally {
    console.error = original;
  }
  return calls;
}

test("the community build selects the empty extension module", () => {
  const config = read("next.config.ts");
  assert.match(
    config,
    /process\.env\.SIX_WEB_EXTENSIONS\?\.trim\(\) \|\| "\.\/src\/extensions\/none\.ts"/,
  );
  assert.match(config, /resolveAlias: \{\s*"@sixsentences\/web-extensions": WEB_EXTENSIONS_MODULE,\s*\}/);
  const tsconfig = JSON.parse(read("tsconfig.json"));
  assert.deepEqual(tsconfig.compilerOptions.paths["@sixsentences/web-extensions"], [
    "./src/extensions/none.ts",
  ]);
  assert.deepEqual(createSourceLoader()("extensions/none.ts").webExtensions, []);
});

test("without an extension every registry helper is empty and renders nothing", () => {
  const load = createSourceLoader({ overrides: { "next/navigation": { usePathname: () => "/" } } });
  const registry = load("extensions/registry.ts");
  const components = load("extensions/components.tsx");
  const { EXTENSION_SLOT_NAMES } = load("extensions/types.ts");

  for (const account of [OWNER, MEMBER, null]) {
    assert.deepEqual(registry.navItems("sidebar", account), []);
    assert.deepEqual(registry.navItems("user-menu", account), []);
    assert.deepEqual(registry.settingsTabs(account), []);
  }
  assert.deepEqual(registry.overlayComponents(), []);
  assert.equal(registry.reportsPageViews, false);
  for (const status of [402, 403, 429]) {
    const error = { status, message: "Limit reached.", detail: { code: "capacity_exhausted" } };
    assert.equal(registry.claimLimit(error), false);
    assert.equal(registry.claimedByExtension(error), false);
  }
  assert.doesNotThrow(() => registry.reportPageView("/library"));
  assert.equal(registry.featureAccess(), null);
  assert.deepEqual(registry.registrationFields(), []);
  assert.deepEqual(registry.extensionTourSteps(), []);
  assert.deepEqual(registry.signOutStorage, {
    session: { keys: [], prefixes: [] },
    local: { keys: [], prefixes: [] },
  });
  assert.equal(registry.showsLockedModels, false);
  for (const status of [400, 402, 404, 409, 422, 503]) {
    assert.equal(registry.extensionErrorMessage(status, { code: "capacity_exhausted" }), null);
  }
  for (const name of EXTENSION_SLOT_NAMES) {
    assert.deepEqual(registry.slotComponents(name), []);
    assert.equal(renderToStaticMarkup(createElement(components.ExtensionSlot, { name })), "");
  }
  assert.equal(renderToStaticMarkup(createElement(components.ExtensionOverlays)), "");
  assert.equal(renderToStaticMarkup(createElement(components.ExtensionPageViews)), "");
});

test("the sample extension contributes in order, per account and in the interface language", () => {
  const { registry } = withExtensions(sampleExtensions());
  const [destination] = registry.navItems("sidebar", OWNER);

  assert.deepEqual(ids(registry.navItems("sidebar", OWNER)), ["sample-destination"]);
  assert.deepEqual(ids(registry.navItems("sidebar", { ...OWNER, sample_operator: true })), [
    "sample-destination",
    "sample-operator-entry",
  ]);
  assert.deepEqual(ids(registry.navItems("sidebar", { ...MEMBER, sample_operator: "yes" })), []);
  assert.deepEqual(ids(registry.navItems("sidebar", MEMBER)), []);
  assert.deepEqual(ids(registry.navItems("sidebar", null)), []);
  assert.deepEqual(ids(registry.navItems("user-menu", MEMBER)), ["sample-usage-entry", "sample-menu-entry"]);
  assert.equal(registry.navItems("user-menu", MEMBER)[0].settingsTab, "ext:sample-usage");
  assert.equal(registry.extensionText(destination.label, "de"), "Beispielziel");
  assert.equal(registry.extensionText(destination.label, "en"), "Sample destination");
  assert.equal(registry.extensionText(destination.label, undefined), "Sample destination");
  assert.deepEqual(ids(registry.settingsTabs(OWNER)), ["ext:sample", "ext:sample-usage"]);
  assert.deepEqual(ids(registry.settingsTabsAfter("assistant", registry.settingsTabs(OWNER))), ["ext:sample-usage"]);
  assert.deepEqual(ids(registry.settingsTabsAfter("legal", registry.settingsTabs(OWNER))), ["ext:sample"]);
  assert.deepEqual(ids(registry.slotComponents("sidebar-footer")), ["sample-broken", "sample-footer"]);
  assert.deepEqual(ids(registry.slotComponents("account-workspace")), ["sample-workspace-row"]);
  assert.deepEqual(ids(registry.slotComponents("account-deletion")), ["sample-deletion-notice"]);
  assert.deepEqual(ids(registry.slotComponents("legal-documents")), ["sample-legal"]);
  assert.deepEqual(ids(registry.slotComponents("reacceptance-links")), ["sample-reacceptance"]);
  assert.deepEqual(ids(registry.overlayComponents()), ["sample-overlay"]);
  assert.equal(registry.reportsPageViews, true);
  assert.equal(registry.claimLimit({ status: 402, message: "", detail: { code: "sample_limit" } }), true);
  assert.equal(registry.claimLimit({ status: 429, message: "", detail: { code: "sample_quota" } }), true);
  assert.equal(registry.claimLimit({ status: 402, message: "", detail: { code: "capacity_exhausted" } }), false);
  assert.equal(registry.claimLimit({ status: 404, message: "", detail: { code: "sample_limit" } }), false);
  assert.equal(typeof registry.featureAccess()?.useLocks, "function");
  assert.deepEqual(registry.registrationFields().map((field) => field.name), ["sample_updates"]);
  assert.deepEqual(registry.extensionTourSteps().map((step) => [step.id, step.after, step.target]), [
    ["sample-tour-step", "figures-gallery", "sample-meter"],
  ]);
  assert.deepEqual(registry.signOutStorage, {
    session: { keys: [], prefixes: ["six:sample:"] },
    local: { keys: ["six:sample-draft"], prefixes: [] },
  });
  assert.equal(registry.showsLockedModels, true);
  assert.deepEqual(ids(registry.slotComponents("desktop-client-actions")), ["sample-desktop-actions"]);
  assert.deepEqual(ids(registry.slotComponents("capture-install")), ["sample-capture-install"]);
  assert.equal(registry.slotReplacement("login-signup-closed").id, "sample-signup-help");
  assert.equal(registry.slotReplacement("desktop-client-dialog-header").id, "sample-desktop-dialog-header");
  assert.equal(
    registry.extensionErrorMessage(409, { code: "sample_refused" }),
    "The sample deployment refused this request.",
  );
  assert.equal(registry.extensionErrorMessage(403, { code: "sample_refused" }), null);
});

test("slots render every contribution in order, each inside its own boundary", () => {
  const span = (text) => () => createElement("span", null, text);
  const { components } = withExtensions([
    {
      id: "ordering",
      slots: [
        { id: "second", slot: "header-end", order: 2, Component: span("second") },
        { id: "first", slot: "header-end", order: 1, Component: span("first") },
      ],
      overlays: [{ id: "panel", Component: span("panel") }],
    },
  ]);
  const { ExtensionBoundary, ExtensionOverlays, ExtensionSlot } = components;

  assert.equal(
    renderToStaticMarkup(createElement(ExtensionSlot, { name: "header-end" })),
    "<span>first</span><span>second</span>",
  );
  assert.equal(renderToStaticMarkup(createElement(ExtensionSlot, { name: "sidebar-footer" })), "");
  assert.equal(renderToStaticMarkup(createElement(ExtensionOverlays)), "<span>panel</span>");
  for (const elements of [ExtensionSlot({ name: "header-end" }), ExtensionOverlays()]) {
    for (const element of elements) assert.equal(element.type, ExtensionBoundary);
  }
  assert.deepEqual(
    ExtensionSlot({ name: "header-end" }).map((element) => element.props.contribution),
    ["first", "second"],
  );
});

test("the boundary replaces a failing contribution with its fallback and names it in the log", () => {
  const { components } = withExtensions([]);
  const { ExtensionBoundary } = components;
  const boundary = new ExtensionBoundary({
    contribution: "sample-broken",
    fallback: "fallback",
    children: "contribution",
  });

  assert.equal(boundary.render(), "contribution");
  assert.deepEqual(ExtensionBoundary.getDerivedStateFromError(new Error("broken")), { failed: true });
  Object.assign(boundary, { state: ExtensionBoundary.getDerivedStateFromError(new Error("broken")) });
  assert.equal(boundary.render(), "fallback");
  const logged = captureConsoleErrors(() => {
    boundary.componentDidCatch(new Error("broken"), { componentStack: "\n    at SampleBroken" });
  });
  assert.equal(logged.length, 1);
  assert.match(logged[0][0], /"sample-broken" failed and is hidden/);
  assert.equal(new ExtensionBoundary({ contribution: "x", children: "child" }).render(), "child");
});

test("extension callbacks that throw are contained and logged", () => {
  const failing = () => {
    throw new Error("extension failure");
  };
  const { registry } = withExtensions([
    {
      id: "failing",
      nav: [{ id: "hidden", label: "Hidden", href: "/hidden", placement: "sidebar", visible: failing }],
      settingsTabs: [{ id: "ext:hidden", label: "Hidden", visible: failing, Component: () => null }],
      onLimit: failing,
      analytics: { pageView: failing },
    },
    { id: "presenting", onLimit: () => true },
  ]);

  const logged = captureConsoleErrors(() => {
    assert.deepEqual(registry.navItems("sidebar", OWNER), []);
    assert.deepEqual(registry.settingsTabs(OWNER), []);
    assert.equal(registry.claimLimit({ status: 402, message: "", detail: null }), true);
    assert.doesNotThrow(() => registry.reportPageView("/library"));
  });
  assert.equal(logged.length, 4);
  const repeated = captureConsoleErrors(() => {
    registry.navItems("sidebar", OWNER);
    registry.settingsTabs(OWNER);
  });
  assert.equal(repeated.length, 0, "a failing visibility check is reported once per contribution");
});

test("visibility checks see a frozen copy of the account", () => {
  const seen = [];
  const { registry } = withExtensions([
    {
      id: "observing",
      nav: [
        {
          id: "observer",
          label: "Observer",
          href: "/observer",
          placement: "sidebar",
          visible: (account) => {
            seen.push({ account, changed: Reflect.set(account, "role", "member") });
            return true;
          },
        },
      ],
    },
  ]);
  const account = { role: "owner", extension_field: true, legal_requirements: { terms: false } };

  assert.deepEqual(ids(registry.navItems("sidebar", account)), ["observer"]);
  assert.notEqual(seen[0].account, account);
  assert.equal(seen[0].changed, false);
  assert.equal(Object.isFrozen(seen[0].account), true);
  assert.equal(Object.isFrozen(seen[0].account.legal_requirements), true);
  assert.notEqual(seen[0].account.legal_requirements, account.legal_requirements);
  assert.equal(seen[0].account.extension_field, true);
  assert.equal(account.role, "owner");
  assert.equal(Object.isFrozen(account.legal_requirements), false);
});

test("an entry that opens an extension tab is hidden wherever that tab is hidden", () => {
  const ownerOnly = (account) => account?.role === "owner";
  const { registry } = withExtensions([
    {
      id: "tabs",
      nav: [
        { id: "owner-tab", label: "Owner tab", settingsTab: "ext:owner", placement: "user-menu" },
        { id: "team-tab", label: "Team", settingsTab: "team", placement: "user-menu" },
        { id: "page", label: "Page", href: "/page", placement: "user-menu" },
      ],
      settingsTabs: [{ id: "ext:owner", label: "Owner", visible: ownerOnly, Component: () => null }],
    },
  ]);

  assert.deepEqual(ids(registry.navItems("user-menu", OWNER)), ["owner-tab", "team-tab", "page"]);
  assert.deepEqual(ids(registry.navItems("user-menu", MEMBER)), ["team-tab", "page"]);
  assert.deepEqual(ids(registry.navItems("user-menu", null)), ["team-tab", "page"]);
});

test("a malformed extension module stops the build when the registry loads", () => {
  const component = () => null;
  const cases = [
    ["sample", /must export webExtensions as an array/],
    [[null], /Every web extension must be an object/],
    [[{ id: "a", nav: { id: "n" } }], /The nav of the web extension "a" must be a list of objects/],
    [[{ id: "a", slots: [null] }], /The slots of the web extension "a" must be a list of objects/],
    [[{ id: "same" }, { id: "same" }], /The web extension id "same" is used more than once/],
    [[{ id: " " }], /Every web extension needs a non-empty id/],
    [[{ id: "a", nav: [{ label: "N", href: "/a", placement: "sidebar" }] }], /Every web extension navigation entry needs a non-empty id/],
    [
      [{ id: "a", nav: [{ id: "n", label: "N", href: "https://example.org", placement: "sidebar" }] }],
      /navigation entry "n" needs an in-app path such as "\/example"/,
    ],
    [[{ id: "a", nav: [{ id: "n", label: "N", href: "//example.org", placement: "sidebar" }] }], /in-app path/],
    [[{ id: "a", nav: [{ id: "n", label: "N", href: "/\\example.org", placement: "sidebar" }] }], /in-app path/],
    [[{ id: "a", nav: [{ id: "n", label: "N", href: "/a", placement: "footer" }] }], /"n" needs a sidebar or user-menu placement/],
    [[{ id: "a", nav: [{ id: "n", label: "N", placement: "sidebar" }] }], /"n" needs either an in-app path or a settings tab/],
    [
      [{ id: "a", nav: [{ id: "n", label: "N", href: "/a", settingsTab: "account", placement: "user-menu" }] }],
      /"n" needs either an in-app path or a settings tab/,
    ],
    [
      [{ id: "a", nav: [{ id: "n", label: "N", settingsTab: "ext:missing", placement: "user-menu" }] }],
      /"n" names the unknown settings tab "ext:missing"/,
    ],
    [
      [{ id: "a", nav: [{ id: "n", label: "N", settingsTab: "usage", placement: "sidebar" }] }],
      /"n" names the unknown settings tab "usage"/,
    ],
    [
      [{ id: "a", settingsTabs: [{ id: "ext:a", label: "A", after: "usage", Component: component }] }],
      /settings tab "ext:a" follows the unknown community tab "usage"/,
    ],
    [[{ id: "a", onApiError: () => true }], /The web extension "a" has unknown contributions: onApiError/],
    [[{ id: "a", nav: [{ id: "n", href: "/a", placement: "sidebar" }] }], /"n" needs a label: a string or one string each for "en" and "de"/],
    [[{ id: "a", nav: [{ id: "n", label: " ", href: "/a", placement: "sidebar" }] }], /"n" needs a label/],
    [[{ id: "a", nav: [{ id: "n", label: { en: "N" }, href: "/a", placement: "sidebar" }] }], /"n" needs a label/],
    [[{ id: "a", settingsTabs: [{ id: "ext:a", label: { en: "A", de: 1 }, Component: component }] }], /"ext:a" needs a label/],
    [[{ id: "a", nav: [{ id: "n", label: "N", icon: "flask", href: "/a", placement: "sidebar" }] }], /The icon of the web extension contribution "n" must be a component/],
    [[{ id: "a", settingsTabs: [{ id: "ext:a", label: "A" }] }], /"ext:a" needs a Component to render/],
    [[{ id: "a", slots: [{ id: "s", slot: "header-end", Component: null }] }], /"s" needs a Component to render/],
    [[{ id: "a", overlays: [{ id: "o", Component: "dialog" }] }], /"o" needs a Component to render/],
    [[{ id: "a", replacements: [{ id: "r", slot: "auth-artwork" }] }], /"r" needs a Component to render/],
    [[{ id: "a", onLimit: true }], /The onLimit of the web extension "a" must be a function/],
    [[{ id: "a", settingsTabs: [{ id: "account", label: "A", Component: component }] }], /needs an id such as "ext:example"/],
    [[{ id: "a", settingsTabs: [{ id: 'ext:a"]', label: "A", Component: component }] }], /needs an id such as "ext:example"/],
    [[{ id: "a", settingsTabs: [{ id: "ext:", label: "A", Component: component }] }], /needs an id such as "ext:example"/],
    [[{ id: "a", nav: [{ id: "n", label: "N", href: "/a", placement: "sidebar", order: Number.NaN }] }], /"n" needs a finite order/],
    [[{ id: "a", slots: [{ id: "s", slot: "nowhere", Component: component }] }], /unknown slot "nowhere"/],
    [
      [{ id: "a", overlays: [{ id: "o", Component: component }] }, { id: "b", overlays: [{ id: "o", Component: component }] }],
      /The web extension overlay id "o" is used more than once/,
    ],
    [[{ id: "a", features: [] }], /The features of the web extension "a" must be an object/],
    [[{ id: "a", features: { useLocks: () => () => null } }], /The features of the web extension "a" need the functions useLocks and request/],
    [
      [
        { id: "a", features: { useLocks: () => () => null, request: () => {} } },
        { id: "b", features: { useLocks: () => () => null, request: () => {} } },
      ],
      /Only one web extension may lock features, but "a", "b" all do/,
    ],
    [[{ id: "a", registrationFields: { id: "f" } }], /The registrationFields of the web extension "a" must be a list of objects/],
    [[{ id: "a", registrationFields: [{ name: "news", label: "News" }] }], /Every web extension registration field needs a non-empty id/],
    [[{ id: "a", registrationFields: [{ id: "f", name: "news" }] }], /"f" needs a label/],
    [[{ id: "a", registrationFields: [{ id: "f", name: "News", label: "News" }] }], /registration field "f" needs a field name/],
    [[{ id: "a", registrationFields: [{ id: "f", name: "terms_accepted", label: "Terms" }] }], /registration field "f" needs a field name/],
    [[{ id: "a", registrationFields: [{ id: "f", name: "email", label: "Email" }] }], /registration field "f" needs a field name/],
    [
      [{ id: "a", registrationFields: [{ id: "f", name: "news", label: "News" }, { id: "g", name: "news", label: "More news" }] }],
      /The registration field name "news" is used more than once/,
    ],
    [[{ id: "a", signOutStorage: ["key"] }], /The signOutStorage of the web extension "a" must be an object/],
    [[{ id: "a", signOutStorage: { cookies: ["key"] } }], /signOutStorage of the web extension "a" names unknown storages: cookies/],
    [[{ id: "a", signOutStorage: { session: ["two words"] } }], /needs lists of storage keys without spaces/],
    [[{ id: "a", signOutStorage: { local: "key" } }], /needs lists of storage keys without spaces/],
    [[{ id: "a", modelPicker: { showLockedModels: "yes" } }], /modelPicker of the web extension "a" may only set showLockedModels/],
    [[{ id: "a", modelPicker: { hideAll: true } }], /modelPicker of the web extension "a" may only set showLockedModels/],
    [[{ id: "a", tourSteps: [{ id: "t", chapter: "C", title: "T", body: "B" }] }], /tour step "t" needs the tour target of the community step it follows/],
    [[{ id: "a", tourSteps: [{ id: "t", after: "figures-gallery", target: "Bad Target", chapter: "C", title: "T", body: "B" }] }], /tour step "t" needs a target/],
    [[{ id: "a", tourSteps: [{ id: "t", after: "figures-gallery", route: "nowhere", chapter: "C", title: "T", body: "B" }] }], /tour step "t" names the unknown tour route "nowhere"/],
    [[{ id: "a", tourSteps: [{ id: "t", after: "figures-gallery", chapter: "C", title: "T" }] }], /tour step "t" needs a chapter, a title and a body/],
    [[{ id: "a", tourSteps: [{ id: "t", after: "figures-gallery", chapter: "C", title: "T", body: "B", features: ["F", 1] }] }], /tour step "t" needs its features as a list of texts/],
    [[{ id: "a", tourSteps: [{ id: "t", after: "figures-gallery", chapter: "C", title: "T", body: "B", placement: "center" }] }], /tour step "t" names the unknown placement "center"/],
    [[{ id: "a", tourSteps: [{ id: "t", after: "figures-gallery", chapter: "C", title: "T", body: "B", padding: -1 }] }], /tour step "t" needs a padding of zero or more/],
    [[{ id: "a", tourSteps: [{ id: "t", after: "figures-gallery", chapter: "C", title: "T", body: "B", desktopOnly: "yes" }] }], /tour step "t" needs desktopOnly as true or false/],
    [[{ id: "a", errorMessages: "text" }], /The errorMessages of the web extension "a" must be an object/],
    [[{ id: "a", errorMessages: { "Bad-Code": "Text." } }], /The error message "Bad-Code" of the web extension "a" needs a stable code/],
    [[{ id: "a", errorMessages: { example_code: " " } }], /The error message "example_code" of the web extension "a" needs non-empty text/],
    [[{ id: "a", errorMessages: { example_code: "Line\nbreak." } }], /needs non-empty text without control characters/],
    [
      [{ id: "a", errorMessages: { example_code: "One." } }, { id: "b", errorMessages: { example_code: "Two." } }],
      /The error code "example_code" has a message in more than one web extension/,
    ],
  ];
  for (const [webExtensions, message] of cases) {
    assert.throws(() => withExtensions(webExtensions), message);
  }
});

function apiClient(webExtensions, respond) {
  const storage = new Map([["six_token", "token-a"]]);
  const events = [];
  const requests = [];
  const window = {
    localStorage: {
      getItem: (key) => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
      removeItem: (key) => storage.delete(key),
    },
    dispatchEvent: (event) => events.push(event),
  };
  const fetch = async (url, init) => {
    requests.push({ url, init });
    return respond({ storage });
  };
  const load = createSourceLoader({
    overrides: { "@sixsentences/web-extensions": { webExtensions } },
    globals: { window, fetch },
  });
  return { api: load("lib/api.ts"), events, requests };
}

const limitResponse = (code) => () =>
  new Response(JSON.stringify({ detail: { code, message: "Limit reached." } }), {
    status: 402,
    headers: { "Content-Type": "application/json" },
  });

test("apiRequest only accepts paths below the API base", async () => {
  const refused = apiClient([], limitResponse("capacity_exhausted"));
  for (const path of [
    "sample",
    "https://example.org/sample",
    "@example.org/sample",
    "/../health",
    "/sample/../../health",
    "/sample/..",
    "/./sample",
    "/%2e%2e/health",
    "/sample/.%2E/health",
    "/sample\\health",
    "/sample health",
    "/sample\u0000",
  ]) {
    await assert.rejects(refused.api.apiRequest(path), TypeError, JSON.stringify(path));
  }
  assert.deepEqual(refused.requests, []);

  const accepted = apiClient([], () => new Response(JSON.stringify({ status: "ready" }), { status: 200 }));
  for (const path of ["/sample/status", "/sample/v1.2/..status", "/sample?next=../x#a/../b"]) {
    assert.deepEqual(await accepted.api.apiRequest(path), { status: "ready" });
  }
  assert.deepEqual(
    accepted.requests.map((request) => request.url),
    ["/sample/status", "/sample/v1.2/..status", "/sample?next=../x#a/../b"].map((path) => `${accepted.api.API_URL}${path}`),
  );
});

test("every slot and contribution kind has one insertion point in the community UI", () => {
  const sidebar = read("src/components/shell/sidebar.tsx");
  const workspace = sidebar.match(/<div data-tour="workspace-navigation">([\s\S]*?)<\/div>\s*\{\/\* Projects/)?.[1];
  assert.ok(workspace);
  assert.ok(
    workspace.indexOf('router.push("/library")')
      < workspace.indexOf("<SidebarExtensionLinks onNavigate={onNavigate} onOpenSettings={onOpenSettings} />"),
  );
  assert.match(sidebar, /<ExtensionSlot name="sidebar-footer" \/>\s*<UserMenu onOpenSettings=\{onOpenSettings\} \/>/);

  const menu = read("src/components/shell/user-menu.tsx");
  assert.match(menu, /<ExtensionReplaceableSlot name="user-menu-role" fallback=\{AccountRole\} \/>\s*<ExtensionSlot name="user-menu-subtitle" \/>/);
  assert.match(menu, /function AccountRole\(\) \{\s*const \{ me \} = useAuth\(\);\s*return <>\{me\?\.role\}<\/>;/);
  assert.match(
    menu,
    /onOpenSettings\("account"\)\}>[\s\S]*?<\/DropdownMenuItem>\s*<UserMenuExtensionLinks onOpenSettings=\{onOpenSettings\} \/>\s*<DropdownMenuItem onSelect=\{\(\) => onOpenSettings\("api-keys"\)\}>/,
  );

  const shell = read("src/components/shell/app-shell.tsx");
  const header = shell.slice(shell.indexOf("<header"), shell.indexOf("</header>"));
  assert.match(header, /<\/div>\s*<ExtensionSlot name="header-end" \/>\s*$/);
  assert.match(shell, /<SettingsDialog[\s\S]*?\/>\s*<ExtensionOverlays \/>/);
  assert.match(shell, /<Analytics \/>\s*<ExtensionPageViews \/>/);

  const settings = read("src/components/settings/settings-dialog.tsx");
  assert.match(settings, /^export type SettingsTab = CommunitySettingsTabId \| ExtensionSettingsTabId;$/m);
  assert.match(settings, /<AccountDataSettings isGerman=\{isGerman\} \/>\s*<ExtensionSlot name="account-rights" \/>/);
  assert.match(settings, /<\/SettingsSection>\s*<ExtensionSlot name="legal-documents" \/>\s*<\/div>/);
  assert.match(settings, /const extensionTabs = settingsTabs\(me\);/);
  assert.match(
    settings,
    /communityTabs\.flatMap\(\(item\) => \[\s*item,\s*\.\.\.settingsTabsAfter\(item\.value, extensionTabs\)\.map\(/,
  );
  assert.match(
    settings,
    /const unavailableExtensionTab = tab\.startsWith\("ext:"\) && !activeExtensionTab;\s*useEffect\(\(\) => \{\s*if \(unavailableExtensionTab\) onTabChange\("account"\);/,
  );
  assert.match(settings, /<ExtensionBoundary\s+key=\{activeExtensionTab\.id\}[\s\S]*?<activeExtensionTab\.Component \/>/);

  const account = read("src/components/settings/account-settings.tsx");
  assert.match(
    account,
    /<AccountDataSettings isGerman=\{isGerman\} \/>\s*<ExtensionSlot name="account-settings" \/>\s*<DangerZone isGerman=\{isGerman\} \/>/,
  );
  assert.match(account, /<\/dd>\s*<\/div>\s*<ExtensionSlot name="account-workspace" \/>\s*<\/dl>\s*<\/SettingsSection>/);
  assert.match(account, /<\/AlertDialogDescription>\s*<ExtensionSlot name="account-deletion" \/>\s*<\/AlertDialogHeader>/);
  const gate = read("src/components/legal-reacceptance.tsx");
  assert.match(gate, /<LegalInformationLinks german=\{german\} \/><ExtensionSlot name="reacceptance-links" \/>/);

  const live = read("src/components/interviews/live-sessions-panel.tsx");
  assert.match(live, /Start capture in the Companion; the session appears in its matching workspace\."\}\s*<\/p>\s*<ExtensionSlot\s+name="desktop-client-actions"/);
  assert.match(live, /\{german \? "Diesen Mac verbinden" : "Connect this Mac"\}[\s\S]*?\)\}\s*<ExtensionSlot\s+name="desktop-client-setup"[\s\S]*?\/>\s*<\/DialogContent>/);
  const interviews = read("src/app/(app)/interviews/page.tsx");
  assert.match(interviews, /\{german \? "Verbundene Geräte" : "Connected devices"\}\s*<\/Button>\s*<ExtensionSlot name="desktop-client-entry" sessionPurpose="conversation" \/>/);
  const brainstorming = read("src/app/(app)/brainstorming/page.tsx");
  assert.match(brainstorming, /\{german \? "Im Browser starten" : "Start in browser"\}\s*<\/Button>\s*<ExtensionSlot\s+name="desktop-client-start"/);
  const capture = read("src/components/library/browser-capture-devices.tsx");
  assert.match(capture, /<div className="space-y-2">\s*<ExtensionSlot name="capture-install" \/>\s*\{devices\.isLoading/);

  const { EXTENSION_SLOT_NAMES } = createSourceLoader()("extensions/types.ts");
  const source = sourceFiles("src").map(read).join("\n");
  for (const name of EXTENSION_SLOT_NAMES) {
    assert.equal(source.match(new RegExp(`<ExtensionSlot\\s+name="${name}"[\\s/]`, "g"))?.length, 1, name);
  }
});

test("the Legal settings disclose page-view reporting instead of claiming analytics is off", () => {
  const settings = read("src/components/settings/settings-dialog.tsx");
  const statement = settings.slice(settings.indexOf("{reportsPageViews"), settings.indexOf("<ExtensionSlot name=\"legal-documents\""));
  assert.match(statement, /^\{reportsPageViews\s*\? \(isGerman\s*\? "Eine Erweiterung dieser Instanz/);
  assert.match(statement, /: "An extension of this deployment receives the paths of the workspace pages you open/);
  assert.match(statement, /: \(isGerman\s*\? "Optionale Produktanalyse im Browser ist in dieser Open-Source-Anwendung deaktiviert\./);
});

test("the Docker build adds an overlay only through the web-extension build context", () => {
  const dockerfile = read("Dockerfile");
  assert.ok(dockerfile.indexOf("FROM scratch AS web-extension") < dockerfile.indexOf("AS builder"));
  assert.match(
    dockerfile,
    /COPY \. \.\nCOPY --from=web-extension \/ \/tmp\/web-extension\/\nRUN node scripts\/apply-web-extension\.mjs \/tmp\/web-extension && rm -rf \/tmp\/web-extension\n/,
  );
  assert.match(dockerfile, /^ARG SIX_WEB_EXTENSIONS=""$/m);
  assert.match(dockerfile, /^ARG SIX_WEB_EXTENSION_PUBLIC_ENV=""$/m);
  assert.match(dockerfile, /SIX_WEB_EXTENSIONS=\$SIX_WEB_EXTENSIONS\nRUN node scripts\/web-extension-public-env\.mjs npm run build\n/);
  assert.doesNotMatch(dockerfile, /^ENV[^\n]*SIX_WEB_EXTENSION_PUBLIC_ENV/m);
  assert.doesNotMatch(read(".dockerignore"), /^scripts$/m);
});

/** Creates `files` (path to content) below `directory`. */
function writeTree(directory, files) {
  for (const [path, content] of Object.entries(files)) {
    mkdirSync(join(directory, path, ".."), { recursive: true });
    writeFileSync(join(directory, path), content);
  }
}

test("the overlay script adds new files once and changes nothing else", () => {
  const root = mkdtempSync(join(tmpdir(), "six-web-extension-"));
  try {
    const app = join(root, "app");
    const overlay = join(root, "overlay");
    writeTree(app, { "src/app/page.tsx": "community" });
    writeTree(overlay, { "src/extensions/added/index.ts": "added", "public/added.txt": "asset" });

    assert.deepEqual(applyWebExtension(overlay, app), ["public/added.txt", "src/extensions/added/index.ts"]);
    assert.equal(readFileSync(join(app, "src/extensions/added/index.ts"), "utf8"), "added");
    assert.deepEqual(applyWebExtension(overlay, app), [], "a second run finds everything in place");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("the overlay script refuses replacements, foreign paths and links before copying anything", () => {
  const root = mkdtempSync(join(tmpdir(), "six-web-extension-"));
  try {
    const app = join(root, "app");
    writeTree(app, { "src/app/page.tsx": "community", "src/app/(app)/notes": "a file" });
    const refuse = (name, files, message) => {
      const overlay = join(root, name);
      writeTree(overlay, { ...files, "src/extensions/new/index.ts": "new" });
      assert.throws(() => applyWebExtension(overlay, app), message, name);
      assert.equal(existsSync(join(app, "src/extensions/new/index.ts")), false, name);
    };

    refuse("replacement", { "src/app/page.tsx": "replacement" }, /would replace: src\/app\/page\.tsx$/);
    refuse("file in the way", { "src/app/(app)/notes/page.tsx": "page" }, /would replace: src\/app\/\(app\)\/notes\/page\.tsx$/);
    refuse("configuration", { "next.config.mjs": "", ".env.production": "" }, /below src\/extensions\/, src\/app\/ and public\/, but it holds: \.env\.production, next\.config\.mjs$/);
    refuse("request proxy", { "src/proxy.ts": "" }, /but it holds: src\/proxy\.ts$/);
    symlinkSync(join(app, "src/app/page.tsx"), join(app, "src/app/alias.tsx"));
    refuse("link in the app", { "src/app/alias.tsx": "community" }, /would replace: src\/app\/alias\.tsx$/);
    assert.equal(readFileSync(join(app, "src/app/page.tsx"), "utf8"), "community");

    const linked = join(root, "linked");
    mkdirSync(join(linked, "src", "app"), { recursive: true });
    symlinkSync(join(app, "src/app/page.tsx"), join(linked, "src", "app", "linked.tsx"));
    assert.throws(() => applyWebExtension(linked, app), /only hold regular files and directories: src\/app\/linked\.tsx/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("the sample overlay only adds files and stays within the neutral vocabulary", () => {
  const files = overlayFiles(OVERLAY_DIRECTORY);
  assert.deepEqual(files.sort(), [
    "extension.json",
    join("src", "app", "(app)", "sample-operator", "page.tsx"),
    join("src", "app", "(app)", "sample", "page.tsx"),
    join("src", "extensions", "sample", "account.ts"),
    join("src", "extensions", "sample", "components.tsx"),
    join("src", "extensions", "sample", "index.ts"),
    join("src", "extensions", "sample", "log.ts"),
  ]);
  for (const file of files) assert.equal(existsSync(join(APP_DIRECTORY, file)), false, file);
  const source = files.map((file) => readFileSync(join(OVERLAY_DIRECTORY, file), "utf8")).join("\n");
  assert.doesNotMatch(
    source,
    /stripe|checkout|billing|subscription|price_eur|capacity_topup|feature_not_in_plan|upgrade_required|sixsentences\.com|"\/plans/i,
  );
});
