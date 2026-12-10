import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { createElement, forwardRef, lazy, memo } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { defaultExport, sampleExtensions, workspaceLoader } from "./helpers/extension-harness.mjs";
import { createSourceLoader } from "./helpers/source-modules.mjs";

const APP_DIRECTORY = fileURLToPath(new URL("../", import.meta.url));
const COMMUNITY_LABELS = ["Account", "AI behavior", "API keys", "Integrations", "Team", "Webhooks", "Legal"];

const read = (path) => readFileSync(join(APP_DIRECTORY, path), "utf8");
const panel = (text) => () => createElement("p", { "data-panel": text }, text);
const tab = (id, label, extra = {}) => ({ id, label, Component: panel(label), ...extra });

const TAB_STUBS = {
  "@/components/settings/account-settings": {
    __esModule: true,
    default: panel("community account"),
    AccountDataSettings: () => null,
    DangerZone: () => null,
    PasswordSettings: () => null,
  },
  "@/components/settings/api-key-settings": defaultExport(() => null),
  "@/components/settings/assistant-settings": defaultExport(() => null),
  "@/components/settings/integration-settings": defaultExport(() => null),
  "@/components/settings/team-settings": defaultExport(() => null),
  "@/components/settings/two-factor-settings": defaultExport(() => null),
  "@/components/settings/webhook-settings": defaultExport(() => null),
};

/** The open settings dialog at `active`, as markup, with community tab panels stubbed. */
function settingsDialog(webExtensions, active = "account") {
  const { load } = workspaceLoader({ webExtensions, overrides: TAB_STUBS });
  const SettingsDialog = load("components/settings/settings-dialog.tsx").default;
  return renderToStaticMarkup(
    createElement(SettingsDialog, { open: true, tab: active, onOpenChange() {}, onTabChange() {} }),
  );
}

/** The labels of the desktop rail, in order. */
function railLabels(html) {
  const rail = html.match(/<nav class="hidden w-60[^"]*">([\s\S]*?)<\/nav>/)[1];
  return [...rail.matchAll(/<button[^>]*>[\s\S]*?<\/span>([^<]*)<\/button>/g)].map((match) => match[1]);
}

/** The tab ids of the mobile strip, in order. */
const stripTabs = (html) => [...html.matchAll(/data-settings-tab="([^"]+)"/g)].map((match) => match[1]);

test("without an extension the dialog lists exactly the community tabs, in the order the contract names", () => {
  const html = settingsDialog();
  const { COMMUNITY_SETTINGS_TABS } = createSourceLoader()("extensions/types.ts");

  assert.deepEqual(railLabels(html), COMMUNITY_LABELS);
  assert.deepEqual(stripTabs(html), [...COMMUNITY_SETTINGS_TABS]);
  assert.match(
    read("src/components/settings/settings-dialog.tsx"),
    /^export type SettingsTab = CommunitySettingsTabId \| ExtensionSettingsTabId;$/m,
  );
});

test("extension tabs follow the community tab they name, in their order, and the others close the list", () => {
  const html = settingsDialog([
    {
      id: "tabs",
      settingsTabs: [
        tab("ext:last", "Last"),
        tab("ext:second", "Second", { after: "assistant", order: 2 }),
        tab("ext:first", "First", { after: "assistant", order: 1 }),
        tab("ext:team-tools", "Team tools", { after: "team" }),
        tab("ext:hidden", "Hidden", { after: "account", visible: () => false }),
      ],
    },
  ]);

  assert.deepEqual(railLabels(html), [
    "Account",
    "AI behavior",
    "First",
    "Second",
    "API keys",
    "Integrations",
    "Team",
    "Team tools",
    "Webhooks",
    "Legal",
    "Last",
  ]);
  assert.deepEqual(stripTabs(html), [
    "account",
    "assistant",
    "ext:first",
    "ext:second",
    "api-keys",
    "integrations",
    "team",
    "ext:team-tools",
    "webhooks",
    "legal",
    "ext:last",
  ]);
});

test("memo, forwardRef and lazy components pass validation like function components", () => {
  const plain = () => createElement("span", null, "plain");
  const components = [memo(plain), forwardRef((props, ref) => createElement("span", { ref }, "ref")), lazy(async () => ({ default: plain }))];
  for (const Component of components) {
    assert.doesNotThrow(() => settingsDialog([{ id: "kinds", overlays: [{ id: "overlay", Component }] }]));
  }
});

test("the active extension tab renders its panel under its own title", () => {
  const html = settingsDialog([{ id: "tabs", settingsTabs: [tab("ext:first", "First", { after: "assistant" })] }], "ext:first");

  assert.match(html, /<p class="font-display text-\[1\.25rem\]">First<\/p>/);
  assert.ok(html.includes('<p data-panel="First">First</p>'));
  assert.ok(!html.includes("community account"));
});

test("the sample extension lists its usage tab after AI behavior and its settings tab last", () => {
  const sample = sampleExtensions();
  const html = settingsDialog(sample, "ext:sample-usage");

  assert.deepEqual(railLabels(html), [
    "Account",
    "AI behavior",
    "Sample usage",
    "API keys",
    "Integrations",
    "Team",
    "Webhooks",
    "Legal",
    "Sample settings",
  ]);
  assert.ok(html.includes('<span data-sample="settings-usage-tab">Sample usage panel</span>'));
});

test("the panel of an extension tab falls back to a notice when it fails", () => {
  const settings = read("src/components/settings/settings-dialog.tsx");
  assert.match(
    settings,
    /<ExtensionBoundary\s+key=\{activeExtensionTab\.id\}\s+contribution=\{activeExtensionTab\.id\}\s+fallback=\{\s*<p className="text-sm text-muted-foreground">\s*\{isGerman \? "Dieser Bereich ist gerade nicht verfügbar\." : "This section is unavailable right now\."\}\s*<\/p>\s*\}\s*>\s*<activeExtensionTab\.Component \/>/,
  );
});

/** The extension links of the sidebar and the user menu, with a recorder for what they open. */
function navigationLinks(webExtensions, me) {
  const linkStub = defaultExport(({ href, children }) => createElement("a", { href }, children));
  const { load, record } = workspaceLoader({ webExtensions, me, overrides: { "next/link": linkStub } });
  const links = load("components/shell/extension-links.tsx");
  const opened = [];
  const navigated = [];
  return {
    record,
    opened,
    navigated,
    sidebar: links.SidebarExtensionLinks({
      onNavigate: () => navigated.push(true),
      onOpenSettings: (target) => opened.push(target),
    }),
    menu: links.UserMenuExtensionLinks({ onOpenSettings: (target) => opened.push(target) }),
  };
}

test("navigation entries with a settings tab open the settings dialog there instead of a page", () => {
  const webExtensions = [
    {
      id: "navigation",
      nav: [
        { id: "usage-entry", label: "Usage", settingsTab: "ext:usage", placement: "sidebar" },
        { id: "page-entry", label: "Page", href: "/sample", placement: "sidebar" },
        { id: "usage-menu", label: "Usage", settingsTab: "ext:usage", placement: "user-menu" },
        { id: "team-menu", label: "People", settingsTab: "team", placement: "user-menu" },
        { id: "page-menu", label: "Page", href: "/sample", placement: "user-menu" },
      ],
      settingsTabs: [tab("ext:usage", "Usage")],
    },
  ];
  const links = navigationLinks(webExtensions);

  const [usage, page] = links.sidebar.map((entry) => entry.props.children);
  usage.props.onClick();
  assert.deepEqual(links.opened, ["ext:usage"]);
  assert.deepEqual(links.navigated, []);
  assert.deepEqual(links.record.pushes, []);
  page.props.onClick();
  assert.deepEqual(links.navigated, [true]);
  assert.deepEqual(links.record.pushes, ["/sample"]);
  assert.ok(renderToStaticMarkup(createElement("div", null, links.sidebar)).includes("Usage</button>"));

  const [usageItem, teamItem, pageItem] = links.menu;
  assert.equal(usageItem.props.asChild, undefined);
  usageItem.props.onSelect();
  teamItem.props.onSelect();
  assert.deepEqual(links.opened, ["ext:usage", "ext:usage", "team"]);
  assert.equal(pageItem.props.asChild, true);
  assert.equal(pageItem.props.onSelect, undefined);
  assert.match(renderToStaticMarkup(createElement("div", null, links.menu)), /<a href="\/sample">.*Page<\/a>/);
});

test("the sample's operator entry appears only for accounts with its account field", () => {
  const sample = sampleExtensions();
  const owner = { role: "owner", language: "en" };
  const entries = (me) => navigationLinks(sample, me).sidebar.map((entry) => entry.key);

  assert.deepEqual(entries(owner), ["sample-destination"]);
  assert.deepEqual(entries({ ...owner, sample_operator: true }), ["sample-destination", "sample-operator-entry"]);
  assert.deepEqual(entries({ ...owner, sample_operator: "true" }), ["sample-destination"]);
  assert.deepEqual(navigationLinks(sample, owner).menu.map((entry) => entry.key), ["sample-usage-entry", "sample-menu-entry"]);
});

test("openSettings and closeSettings send the workspace events the app shell handles", () => {
  const events = [];
  const window = { dispatchEvent: (event) => events.push(event) };
  const actions = createSourceLoader({ globals: { window } })("extensions/actions.ts");

  actions.openSettings("ext:usage");
  actions.openSettings();
  actions.closeSettings();
  assert.deepEqual(
    events.map((event) => [event.type, event.detail]),
    [
      ["six:open-settings", { tab: "ext:usage" }],
      ["six:open-settings", { tab: "account" }],
      ["six:close-settings", null],
    ],
  );

  const serverActions = createSourceLoader()("extensions/actions.ts");
  assert.doesNotThrow(() => serverActions.openSettings("ext:usage"), "without a window the actions do nothing");
  assert.doesNotThrow(() => serverActions.closeSettings());

  const shell = read("src/components/shell/app-shell.tsx");
  assert.match(shell, /const onCloseSettings = \(\) => setSettings\(\(current\) => \(\{ \.\.\.current, open: false \}\)\);/);
  assert.match(shell, /window\.addEventListener\("six:close-settings", onCloseSettings\);/);
  assert.match(shell, /window\.removeEventListener\("six:close-settings", onCloseSettings\);/);
});
