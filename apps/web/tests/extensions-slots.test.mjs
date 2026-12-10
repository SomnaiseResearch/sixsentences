import assert from "node:assert/strict";
import test from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { defaultExport, sampleExtensions, workspaceLoader } from "./helpers/extension-harness.mjs";
import { createSourceLoader } from "./helpers/source-modules.mjs";

const markup = (type, props = null) => renderToStaticMarkup(createElement(type, props));
const failing = () => {
  throw new Error("slot contribution failure");
};

/** Loads the slot components with `webExtensions` as the selected module, or the community module without. */
function slots(webExtensions) {
  const overrides = { "next/navigation": { usePathname: () => "/" } };
  const load = createSourceLoader({
    overrides: webExtensions ? { ...overrides, "@sixsentences/web-extensions": { webExtensions } } : overrides,
  });
  return { components: load("extensions/components.tsx"), types: load("extensions/types.ts") };
}

const ACCOUNT_STUBS = {
  "@/hooks/queries": {
    useHealth: () => ({ data: { status: "ok" } }),
    useMembers: () => ({ data: [{ is_active: true }, { is_active: true }, { is_active: false }] }),
  },
  "@/components/settings/two-factor-settings": defaultExport(() => null),
  "@/lib/api": { api: {}, downloadAccountExport: async () => undefined },
};

/** The Account tab and its danger zone as the signed-in owner sees them. */
function accountTab(webExtensions) {
  const { load } = workspaceLoader({ webExtensions, overrides: ACCOUNT_STUBS });
  const module = load("components/settings/account-settings.tsx");
  return { AccountSettings: module.default, DangerZone: module.DangerZone };
}

const row = (term, description) => () =>
  createElement("div", null, createElement("dt", null, term), createElement("dd", null, description));
const note = (text) => () => createElement("p", { "data-note": "" }, text);
const workspaceFacts = (html) => html.match(/<dl class="grid[^"]*">([\s\S]*?)<\/dl>/)?.[1];
const COMMUNITY_FACTS = /^<div><dt class="text-muted-foreground">Members<\/dt><dd>2<\/dd><\/div><div><dt class="text-muted-foreground">Server<\/dt><dd[^>]*>[\s\S]*?All services ready<\/span><\/dd><\/div>/;
const DELETION_DESCRIPTION = "This deletes the whole workspace forever: every chat, project, document, member and API key. Enter your password to confirm.";

test("every slot renders nothing without an extension, each contribution in order, and nothing once one fails", () => {
  const { components, types } = slots();
  for (const name of types.EXTENSION_SLOT_NAMES) {
    assert.equal(markup(components.ExtensionSlot, { name }), "", name);
    assert.deepEqual(components.ExtensionSlot({ name }), [], name);
  }

  for (const name of types.EXTENSION_SLOT_NAMES) {
    const { components: extended } = slots([
      {
        id: "slots",
        slots: [
          { id: `${name}-late`, slot: name, order: 2, Component: () => createElement("i", null, "late") },
          { id: `${name}-failing`, slot: name, order: 1, Component: failing },
          { id: `${name}-early`, slot: name, order: 0, Component: () => createElement("b", null, name) },
        ],
      },
    ]);
    const { ExtensionBoundary, ExtensionSlot } = extended;
    const elements = ExtensionSlot({ name });
    assert.deepEqual(
      elements.map((element) => [element.type, element.props.contribution, element.props.fallback]),
      [
        [ExtensionBoundary, `${name}-early`, undefined],
        [ExtensionBoundary, `${name}-failing`, undefined],
        [ExtensionBoundary, `${name}-late`, undefined],
      ],
      name,
    );
    const working = ExtensionSlot({ name }).filter((element) => element.props.contribution !== `${name}-failing`);
    assert.equal(renderToStaticMarkup(createElement("div", null, working)), `<div><b>${name}</b><i>late</i></div>`);

    const boundary = new ExtensionBoundary(elements[1].props);
    Object.assign(boundary, { state: ExtensionBoundary.getDerivedStateFromError(new Error("failed")) });
    assert.equal(boundary.render(), null, `${name} falls back to rendering nothing`);
  }
});

test("without an extension the workspace facts and the deletion confirmation render as before", () => {
  const { AccountSettings, DangerZone } = accountTab();
  const html = markup(AccountSettings);

  assert.match(workspaceFacts(html), new RegExp(`${COMMUNITY_FACTS.source}$`));
  assert.ok(html.includes(`${DELETION_DESCRIPTION}</div></div><form method="post">`));
  const gate = markup(DangerZone, { isGerman: false, accountOnly: true });
  assert.ok(gate.includes(`${DELETION_DESCRIPTION}</div></div><form method="post">`));
});

test("rows of the account-workspace slot follow the community workspace facts", () => {
  const { AccountSettings } = accountTab([
    {
      id: "workspace",
      slots: [
        { id: "second-row", slot: "account-workspace", order: 2, Component: row("Second", "two") },
        { id: "first-row", slot: "account-workspace", order: 1, Component: row("First", "one") },
      ],
    },
  ]);
  const facts = workspaceFacts(markup(AccountSettings));

  assert.match(facts, COMMUNITY_FACTS);
  assert.ok(facts.endsWith("<div><dt>First</dt><dd>one</dd></div><div><dt>Second</dt><dd>two</dd></div>"));
});

test("notices of the account-deletion slot follow the deletion description, also in the re-acceptance gate", () => {
  const webExtensions = [{ id: "deletion", slots: [{ id: "notice", slot: "account-deletion", Component: note("Read this first.") }] }];
  const { AccountSettings, DangerZone } = accountTab(webExtensions);
  const expected = `${DELETION_DESCRIPTION}</div><p data-note="">Read this first.</p></div><form method="post">`;

  assert.ok(markup(AccountSettings).includes(expected));
  assert.ok(markup(DangerZone, { isGerman: false, accountOnly: true }).includes(expected));
  assert.equal(markup(AccountSettings).split("Read this first.").length - 1, 1, "only the deletion confirmation shows it");
});

test("the sample extension fills the new account slots with its markers", () => {
  const { AccountSettings } = accountTab(sampleExtensions());
  const html = markup(AccountSettings);

  assert.ok(workspaceFacts(html).endsWith(
    '<div><dt class="text-muted-foreground">Sample tier</dt><dd><span data-sample="account-workspace">Sample tier row</span></dd></div>',
  ));
  assert.ok(html.includes('<span data-sample="account-deletion">Sample deletion notice</span>'));
  assert.ok(html.includes('<span data-sample="account-settings">Sample account section</span>'));
});
