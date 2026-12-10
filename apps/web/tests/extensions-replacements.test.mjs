import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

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

  assert.deepEqual([...types.EXTENSION_REPLACEABLE_SLOT_NAMES], ["auth-artwork", "agent-activity"]);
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
