import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { sampleExtensions as sampleOverlay, workspaceLoader } from "./helpers/extension-harness.mjs";
import { createSourceLoader } from "./helpers/source-modules.mjs";

const APP_DIRECTORY = fileURLToPath(new URL("../", import.meta.url));
const SAMPLE_MODULE = new URL("./fixtures/web-extension/src/extensions/sample/index.ts", import.meta.url);
const ARTWORK_CLASSES = "absolute inset-0";
const ACTIVITY_CLASSES = "absolute left-1/2 top-1/2 size-14 -translate-x-1/2 -translate-y-1/2";
const ORB_FRAME_CLASSES = "relative grid size-11 shrink-0 place-items-center rounded-full bg-background";

const read = (path) => readFileSync(join(APP_DIRECTORY, path), "utf8");
const markup = (type, props = null, ...children) => renderToStaticMarkup(createElement(type, props, ...children));

function sourceFiles(directory) {
  return readdirSync(join(APP_DIRECTORY, directory), { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name);
    return entry.isDirectory() ? sourceFiles(path) : [path];
  });
}

/** Loads app sources with `webExtensions` as the selected module, or the community module without. */
function app(webExtensions) {
  const overrides = { "next/navigation": { usePathname: () => "/" } };
  const load = createSourceLoader({
    overrides: webExtensions ? { ...overrides, "@sixsentences/web-extensions": { webExtensions } } : overrides,
  });
  return {
    registry: load("extensions/registry.ts"),
    components: load("extensions/components.tsx"),
    types: load("extensions/types.ts"),
    authShell: load("components/auth/auth-shell.tsx").default,
    loadingOrb: load("components/agent-work-status.tsx").AgentLoadingOrb,
    mossField: load("components/brand/moss-field.tsx").default,
    activityOrb: load("components/run/activity-orb.tsx").default,
  };
}

const Default = ({ className }) => createElement("i", { className }, "default");
const replacing = (slot, text) => ({
  id: `replacement-${slot}`,
  slot,
  Component: ({ className }) => createElement("b", { className, "data-replacement": slot }, text),
});

test("without an extension each replaceable slot renders its community default and nothing else", () => {
  const { registry, components, types } = app();

  assert.deepEqual([...types.EXTENSION_REPLACEABLE_SLOT_NAMES], [
    "auth-artwork",
    "agent-activity",
    "login-signup-closed",
    "user-menu-role",
    "user-menu-feedback",
    "desktop-client-intro",
    "desktop-client-dialog-header",
    "capture-install-description",
  ]);
  for (const name of types.EXTENSION_REPLACEABLE_SLOT_NAMES) {
    assert.equal(registry.slotReplacement(name), undefined, name);
    const element = components.ExtensionReplaceableSlot({ name, fallback: Default, className: "frame" });
    assert.equal(element.type, Default, "no boundary or wrapper around the default");
    assert.deepEqual(element.props, { className: "frame" });
  }
});

test("the community sign-in artwork and agent indicator render exactly as before", () => {
  const { authShell, loadingOrb, mossField, activityOrb } = app();

  const artwork = `<div class="absolute inset-0 bg-pine"></div>${markup(mossField, { className: ARTWORK_CLASSES })}<div class="pointer-events-none`;
  assert.ok(markup(authShell, null, "form").includes(artwork));
  assert.equal(
    markup(loadingOrb),
    `<span class="${ORB_FRAME_CLASSES}" aria-hidden="true">${markup(activityOrb, { className: ACTIVITY_CLASSES })}</span>`,
  );
});

test("a replacement renders instead of the default, receives the slot's className and keeps the other slot", () => {
  const { authShell, loadingOrb, mossField, activityOrb } = app([
    { id: "visuals", replacements: [replacing("auth-artwork", "artwork"), replacing("agent-activity", "activity")] },
  ]);

  const shell = markup(authShell, null, "form");
  assert.ok(shell.includes(`<div class="absolute inset-0 bg-pine"></div><b class="${ARTWORK_CLASSES}" data-replacement="auth-artwork">artwork</b>`));
  assert.ok(!shell.includes(markup(mossField, { className: ARTWORK_CLASSES })));
  assert.equal(
    markup(loadingOrb),
    `<span class="${ORB_FRAME_CLASSES}" aria-hidden="true"><b class="${ACTIVITY_CLASSES}" data-replacement="agent-activity">activity</b></span>`,
  );
  assert.ok(!markup(loadingOrb).includes(markup(activityOrb, { className: ACTIVITY_CLASSES })));

  const artworkOnly = app([{ id: "visuals", replacements: [replacing("auth-artwork", "artwork")] }]);
  assert.equal(
    markup(artworkOnly.loadingOrb),
    `<span class="${ORB_FRAME_CLASSES}" aria-hidden="true">${markup(activityOrb, { className: ACTIVITY_CLASSES })}</span>`,
  );
});

test("a failing replacement gives way to the community default and is named in the log", () => {
  const { components } = app([{ id: "visuals", replacements: [replacing("auth-artwork", "artwork")] }]);
  const { ExtensionBoundary, ExtensionReplaceableSlot } = components;

  const element = ExtensionReplaceableSlot({ name: "auth-artwork", fallback: Default, className: "frame" });
  assert.equal(element.type, ExtensionBoundary);
  assert.equal(element.props.contribution, "replacement-auth-artwork");
  assert.equal(element.props.fallback.type, Default);
  assert.deepEqual(element.props.fallback.props, { className: "frame" });
  assert.deepEqual(element.props.children.props, { className: "frame" });

  const boundary = new ExtensionBoundary(element.props);
  Object.assign(boundary, { state: ExtensionBoundary.getDerivedStateFromError(new Error("broken")) });
  assert.equal(renderToStaticMarkup(boundary.render()), '<i class="frame">default</i>');
  const original = console.error;
  const logged = [];
  console.error = (...args) => logged.push(args);
  try {
    boundary.componentDidCatch(new Error("broken"), { componentStack: "" });
  } finally {
    console.error = original;
  }
  assert.match(logged[0][0], /"replacement-auth-artwork" failed and is hidden/);
});

test("a malformed replacement stops the build when the registry loads", () => {
  const Component = () => null;
  const cases = [
    [[{ id: "a", replacements: { id: "r" } }], /The replacements of the web extension "a" must be a list of objects/],
    [[{ id: "a", replacements: [null] }], /The replacements of the web extension "a" must be a list of objects/],
    [[{ id: "a", replacements: [{ slot: "auth-artwork", Component }] }], /Every web extension slot replacement needs a non-empty id/],
    [
      [{ id: "a", replacements: [{ id: "r", slot: "auth-artwork", Component }, { id: "r", slot: "agent-activity", Component }] }],
      /The web extension slot replacement id "r" is used more than once/,
    ],
    [
      [{ id: "a", replacements: [{ id: "r", slot: "sidebar-footer", Component }] }],
      /slot replacement "r" names the unknown replaceable slot "sidebar-footer"/,
    ],
    [
      [
        { id: "a", replacements: [{ id: "first", slot: "auth-artwork", Component }] },
        { id: "b", replacements: [{ id: "second", slot: "auth-artwork", Component }] },
      ],
      /The replaceable slot "auth-artwork" takes one replacement, but "first", "second" all replace it/,
    ],
  ];
  for (const [webExtensions, message] of cases) {
    assert.throws(() => app(webExtensions), message);
  }
});

test("each replaceable slot has one insertion point, in place of the community visual", () => {
  const auth = read("src/components/auth/auth-shell.tsx");
  assert.match(
    auth,
    /<div className="absolute inset-0 bg-pine" \/>\s*<ExtensionReplaceableSlot name="auth-artwork" fallback=\{MossField\} className="absolute inset-0" \/>/,
  );
  assert.doesNotMatch(auth, /<MossField\b/);

  const status = read("src/components/agent-work-status.tsx");
  const orb = status.slice(status.indexOf("export function AgentLoadingOrb"), status.indexOf("/** A quiet turn clock"));
  assert.match(
    orb,
    /<ExtensionReplaceableSlot\s+name="agent-activity"\s+fallback=\{ActivityOrb\}\s+className="absolute left-1\/2 top-1\/2 size-14 -translate-x-1\/2 -translate-y-1\/2"\s+\/>/,
  );

  const source = sourceFiles("src").map(read).join("\n");
  assert.doesNotMatch(source, /<ActivityOrb\b/, "the indicator renders only through its slot");
  for (const name of ["auth-artwork", "agent-activity"]) {
    const insertions = source.match(new RegExp(`<ExtensionReplaceableSlot\\s+name="${name}"`, "g")) ?? [];
    assert.equal(insertions.length, 1, name);
  }
});

test("the new replaceable parts keep their community text in place until an extension replaces them", () => {
  const login = read("src/app/(auth)/login/page.tsx");
  assert.match(
    login,
    /New registrations are currently closed\.\{" "\}\s*<ExtensionReplaceableSlot name="login-signup-closed" fallback=\{OperatorAccessHint\} \/>/,
  );
  assert.match(login, /function OperatorAccessHint\(\) \{\s*return <>Ask your workspace operator for access\.<\/>;/);
  const live = read("src/components/interviews/live-sessions-panel.tsx");
  assert.match(
    live,
    /<ExtensionReplaceableSlot\s+name="desktop-client-intro"\s+fallback=\{DesktopClientIntro\}\s+className="mt-2 max-w-2xl text-\[0\.8125rem\] leading-relaxed text-muted-foreground"\s+sessionPurpose=\{sessionPurpose \?\? null\}\s+desktopClient=\{config\.data\?\.desktop \?\? null\}/,
  );
  assert.match(live, /<DialogContent className="max-h-\[min\(92vh,54rem\)\] overflow-y-auto sm:max-w-xl">\s*<ExtensionReplaceableSlot\s+name="desktop-client-dialog-header"/);
  assert.match(live, /open=\{Boolean\(pairRequest\) \|\| setupOpen\}/);
  assert.match(live, /window\.addEventListener\("six:open-desktop-client-setup", openSetup\)/);
  const capture = read("src/components/library/browser-capture-devices.tsx");
  assert.match(capture, /<DialogDescription>\s*<ExtensionReplaceableSlot name="capture-install-description" fallback=\{CaptureBuildHint\} \/>\s*<\/DialogDescription>/);

  const menu = read("src/components/shell/user-menu.tsx");
  assert.match(
    menu,
    /<\/DropdownMenuItem>\s*<ExtensionReplaceableSlot name="user-menu-feedback" fallback=\{FeedbackLink\} \/>\s*<DropdownMenuSeparator \/>/,
  );
  assert.match(
    menu,
    /function FeedbackLink\(\) \{[\s\S]*?<DropdownMenuItem asChild>\s*<a\s+href="https:\/\/github\.com\/SomnaiseResearch\/sixsentences\/issues"/,
  );

  const source = sourceFiles("src").map(read).join("\n");
  for (const name of ["login-signup-closed", "user-menu-role", "user-menu-feedback", "desktop-client-intro", "desktop-client-dialog-header", "capture-install-description"]) {
    assert.equal(source.match(new RegExp(`<ExtensionReplaceableSlot\\s+name="${name}"`, "g"))?.length, 1, name);
  }
});

test("a replaceable slot passes the desktop client and the session purpose to the default and the replacement", () => {
  const desktopClient = { status: "available", platforms: ["macos"], download_url: "/client.zip", minimum_version: "1.0" };
  const seen = [];
  const record = (name) => (props) => {
    seen.push([name, props]);
    return createElement("i", null, name);
  };
  const { components } = app([
    { id: "desktop", replacements: [{ id: "intro", slot: "desktop-client-intro", Component: record("replacement") }] },
  ]);
  const props = { name: "desktop-client-intro", fallback: record("default"), className: "intro", sessionPurpose: "brainstorm", desktopClient };

  assert.equal(markup(components.ExtensionReplaceableSlot, props), "<i>replacement</i>");
  assert.deepEqual(seen, [["replacement", { className: "intro", sessionPurpose: "brainstorm", desktopClient }]]);
  const community = app();
  assert.equal(markup(community.components.ExtensionReplaceableSlot, props), "<i>default</i>");
  assert.deepEqual(seen[1], ["default", { className: "intro", sessionPurpose: "brainstorm", desktopClient }]);
});

test("the sample extension replaces both visuals", () => {
  const sample = createSourceLoader()(SAMPLE_MODULE).webExtensions;
  const { registry, components } = app(sample);

  assert.equal(registry.slotReplacement("auth-artwork").id, "sample-artwork");
  assert.equal(registry.slotReplacement("agent-activity").id, "sample-activity");
  assert.equal(
    markup(components.ExtensionReplaceableSlot, { name: "agent-activity", fallback: Default, className: "frame" }),
    '<span class="frame"><span data-sample="agent-activity">Sample activity</span></span>',
  );
});

test("the user menu shows the role and the community feedback entry unless an extension replaces them", () => {
  const menuFor = (webExtensions) => {
    const { load } = workspaceLoader({ webExtensions });
    return markup(load("components/shell/user-menu.tsx").default, { onOpenSettings() {} });
  };
  const inlineMenu = new Proxy({}, {
    get: (_, name) => (name === "__esModule" ? undefined : ({ children }) => createElement("div", null, children)),
  });
  const sampleWithInlineMenus = createSourceLoader({
    overrides: { "@/components/ui/dropdown-menu": inlineMenu, "next/navigation": { usePathname: () => "/", useRouter: () => ({}) } },
  })(SAMPLE_MODULE).webExtensions;
  const community = menuFor();
  const sample = menuFor(sampleWithInlineMenus);
  assert.equal(sampleOverlay().length, sampleWithInlineMenus.length);

  assert.ok(community.includes('<span class="block truncate text-[0.6875rem] text-muted-foreground">owner</span>'));
  assert.ok(community.includes('href="https://github.com/SomnaiseResearch/sixsentences/issues" target="_blank" rel="noopener noreferrer"'));
  assert.ok(community.includes("Ideas on GitHub"));
  assert.ok(!sample.includes("Ideas on GitHub"));
  assert.ok(sample.includes('<div><a href="/sample"><span data-sample="user-menu-feedback">Sample ideas</span></a></div>'));
  assert.ok(sample.includes('<span data-sample="user-menu-role">Sample role</span><span data-sample="user-menu-subtitle"> · sample subtitle</span>'));
});
