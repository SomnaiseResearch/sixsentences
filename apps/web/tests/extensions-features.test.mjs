import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { OWNER, workspaceLoader } from "./helpers/extension-harness.mjs";

const APP_DIRECTORY = fileURLToPath(new URL("../", import.meta.url));
const read = (path) => readFileSync(join(APP_DIRECTORY, path), "utf8");
const markup = (type, props = null) => renderToStaticMarkup(createElement(type, props));

/** An extension that locks `locked` features with a bilingual badge and records each request. */
function locking(locked, { notice = undefined } = {}) {
  const requests = [];
  const calls = { useLocks: 0 };
  const webExtensions = [
    {
      id: "access",
      features: {
        useLocks: () => {
          calls.useLocks += 1;
          return (feature) => (locked.includes(feature) ? { badge: { en: "Tier", de: "Stufe" }, notice } : null);
        },
        request: (feature, subject) => requests.push([feature, subject]),
      },
    },
  ];
  return { webExtensions, requests, calls };
}

/** Reads the locks one component sees, by rendering a probe that calls the community hook `renders` times. */
function locksSeen(webExtensions, features, me = OWNER, renders = 1) {
  const { load } = workspaceLoader({ webExtensions, me });
  const { useFeatureLocks } = load("extensions/features.ts");
  const seen = {};
  const Probe = () => {
    const lockOf = useFeatureLocks();
    for (const feature of features) seen[feature] = lockOf(feature);
    return null;
  };
  for (let render = 0; render < renders; render += 1) markup(Probe);
  return seen;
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

test("without an extension every feature is available and no extension hook runs", () => {
  const { load } = workspaceLoader();
  const { EXTENSION_FEATURES } = load("extensions/types.ts");
  const seen = locksSeen(undefined, EXTENSION_FEATURES);

  assert.equal(EXTENSION_FEATURES.length, 18);
  for (const feature of EXTENSION_FEATURES) assert.equal(seen[feature], null, feature);
});

test("a lock carries the badge and notice in the interface language and hands requests to the extension", () => {
  const { webExtensions, requests, calls } = locking(["webhooks"], { notice: { en: "Unlocks on Tier.", de: "Ab Stufe." } });
  const english = locksSeen(webExtensions, ["webhooks", "api-keys"]);
  const german = locksSeen(webExtensions, ["webhooks"], { ...OWNER, language: "de" });

  assert.equal(english["api-keys"], null);
  assert.equal(english.webhooks.badge, "Tier");
  assert.equal(english.webhooks.notice, "Unlocks on Tier.");
  assert.equal(german.webhooks.badge, "Stufe");
  assert.equal(german.webhooks.notice, "Ab Stufe.");
  english.webhooks.request("Webhooks");
  assert.deepEqual(requests, [["webhooks", "Webhooks"]]);
  assert.equal(calls.useLocks, 2, "the extension hook runs once per rendering component");
  assert.equal(locksSeen(locking(["webhooks"]).webExtensions, ["webhooks"]).webhooks.notice, null);
});

test("a component keeps the same lock object while its texts stay the same", () => {
  const { webExtensions } = locking(["webhooks", "api-keys"]);
  const { load } = workspaceLoader({ webExtensions });
  const { useFeatureLocks } = load("extensions/features.ts");
  const seen = [];
  const Probe = () => {
    const lockOf = useFeatureLocks();
    seen.push(lockOf("webhooks"), lockOf("webhooks"), lockOf("api-keys"));
    return null;
  };
  markup(Probe);

  assert.equal(seen[0], seen[1]);
  assert.notEqual(seen[0], seen[2]);
  assert.equal(seen[2].badge, "Tier");
});

test("an unusable answer or a failing extension leaves the feature available and is logged once", () => {
  const failing = [
    {
      id: "failing",
      features: {
        useLocks: () => (feature) => {
          if (feature === "webhooks") throw new Error("lookup failed");
          if (feature === "api-keys") return { badge: " " };
          if (feature === "team-members") return { badge: "Tier", notice: 3 };
          return { badge: "Tier" };
        },
        request: () => {
          throw new Error("request failed");
        },
      },
    },
  ];
  let seen;
  const logged = captureConsoleErrors(() => {
    seen = locksSeen(failing, ["webhooks", "api-keys", "team-members", "data-charts"], OWNER, 2);
  });

  assert.equal(seen.webhooks, null);
  assert.equal(seen["api-keys"], null);
  assert.equal(seen["team-members"], null);
  assert.equal(seen["data-charts"].badge, "Tier");
  const requestFailure = captureConsoleErrors(() => seen["data-charts"].request("Exact charts"));
  assert.match(requestFailure[0][0], /failed to present the locked feature "data-charts"/);
  assert.equal(logged.length, 3, "each failing feature is reported once per page load");
  assert.deepEqual(logged.map((call) => call[0].match(/"([a-z-]+)"/)[1]), ["webhooks", "api-keys", "team-members"]);
});

const SETTINGS_STUBS = {
  "@/hooks/queries": {
    useMembers: () => ({ data: [], isLoading: false }),
    useApiKeys: () => ({ data: [], isLoading: false, isError: false }),
    useApiKeyScopes: () => ({ data: [] }),
    useWebhooks: () => ({ data: [], isLoading: false }),
  },
  "@/lib/api": { api: {}, downloadReferenceConnector: async () => undefined },
};

/** One settings component as markup, with the given extensions and data stubs. */
function settings(path, webExtensions, overrides = {}) {
  const { load } = workspaceLoader({ webExtensions, overrides: { ...SETTINGS_STUBS, ...overrides } });
  return markup(load(path).default);
}

test("locked settings disable their inputs and offer the badge on the action, and look unchanged without a lock", () => {
  const cases = [
    ["components/settings/webhook-settings.tsx", "webhooks", "Tier · Create webhook", /id="webhook-url"[^>]*disabled=""/],
    ["components/settings/team-settings.tsx", "team-members", "Tier · Add teammates", /id="team-email"[^>]*disabled=""/],
    ["components/settings/api-key-settings.tsx", "api-keys", "Tier · Create key", /id="api-key-name"[^>]*disabled=""/],
  ];
  for (const [path, feature, action, disabledInput] of cases) {
    const community = settings(path);
    const unlocked = settings(path, locking([]).webExtensions);
    const locked = settings(path, locking([feature]).webExtensions);

    assert.equal(unlocked, community, `${path} renders as without an extension while unlocked`);
    assert.ok(!community.includes("Tier"), path);
    assert.doesNotMatch(community, disabledInput, path);
    assert.ok(locked.includes(action), path);
    assert.match(locked, disabledInput, path);
  }
});

test("a lock notice replaces the empty state of keys and explains locked integrations", () => {
  const notice = { en: "Automation unlocks on Tier.", de: "Automatisierung ab Stufe." };
  const keys = settings("components/settings/api-key-settings.tsx", locking(["api-keys"], { notice }).webExtensions);
  assert.ok(keys.includes("Automation unlocks on Tier."));
  assert.ok(!keys.includes("No API keys yet."));

  const query = { useQuery: () => ({ data: [], isLoading: false }) };
  const integrations = (webExtensions) => settings("components/settings/integration-settings.tsx", webExtensions, {
    "@tanstack/react-query": {
      ...query,
      useMutation: () => ({ mutate() {}, isPending: false, variables: undefined }),
      useQueryClient: () => ({ invalidateQueries: async () => undefined }),
    },
  });
  const community = integrations();
  const locked = integrations(locking(["reference-manager-sync"], { notice }).webExtensions);
  assert.ok(!community.includes("Tier"));
  assert.ok(locked.includes("Automation unlocks on Tier."));
  assert.ok(locked.includes("Tier · Connect Zotero"));
  assert.ok(locked.includes("Tier · Create Citavi project"));
});

/** Every community control an extension may lock, with the subject each request names. */
const GATES = [
  ["src/components/search/composer.tsx", "live-discovery", ["Live search", "PubMed discovery", "Semantic sweep", "Citation snowballing"]],
  ["src/components/search/composer.tsx", "full-text-review", ["Grey-literature web search", "Full-text acquisition", "Full-text screening", "Protocol approval gates"]],
  ["src/components/search/composer.tsx", "expert-search", ["Scope controls", "Expert retrieval controls", "Reference imports and known works"]],
  ["src/components/search/composer.tsx", "web-search", ["Websuche", "Web search"]],
  ["src/components/settings/api-key-settings.tsx", "api-keys", ["API-Zugang", "API access"]],
  ["src/components/settings/webhook-settings.tsx", "webhooks", ["Webhooks"]],
  ["src/components/settings/team-settings.tsx", "team-members", ["Team-Workspaces", "Team workspaces"]],
  ["src/components/settings/integration-settings.tsx", "reference-manager-sync", ["Referenzmanager-Integrationen", "Reference manager integrations"]],
  ["src/components/run/zotero-dialog.tsx", "reference-manager-publishing", ["Reference manager publishing"]],
  ["src/components/run/results-panel.tsx", "living-reviews", ["Living reviews"]],
  ["src/components/run/living-research-panel.tsx", "living-reviews", ["Living research"]],
  ["src/components/run/extraction-studio.tsx", "evidence-extraction", ["Evidence extraction"]],
  ["src/components/run/evidence-panel.tsx", "evidence-extraction", ["Evidence extraction"]],
  ["src/app/(app)/figures/page.tsx", "figure-rendering", ["Visual Lab rendering"]],
  ["src/app/(app)/figures/page.tsx", "advanced-figures", ["4K and strict figure review", "4K figure output", "Strict figure review"]],
  ["src/app/(app)/data/[id]/page.tsx", "data-charts", ["Meta-Analyse-Diagramme", "Meta-analysis charts", "Exakte Charts", "Exact charts"]],
  ["src/app/(app)/writer/page.tsx", "manuscript-imports", ["Word import", "LaTeX project import", "Template link import", "Shared template import"]],
  ["src/app/(app)/writer/[id]/page.tsx", "manuscript-imports", ["Manuscript source uploads"]],
  ["src/app/(app)/writer/[id]/page.tsx", "manuscript-projects", ["Multi-file manuscript projects"]],
  ["src/app/(app)/writer/[id]/page.tsx", "writing-assistant", ["The manuscript writing assistant", "Addressing manuscript comments with AI"]],
  ["src/app/(app)/interviews/page.tsx", "interview-studies", ["AI interview studies"]],
  ["src/app/(app)/interviews/studies/[id]/page.tsx", "interview-studies", ["AI interview studies"]],
];

test("every feature is locked at its community controls, and each request names the control that was used", () => {
  const { load } = workspaceLoader();
  const { EXTENSION_FEATURES } = load("extensions/types.ts");
  const covered = new Set();
  for (const [path, feature, subjects] of GATES) {
    const source = read(path);
    assert.match(source, /from "@\/extensions\/features";/, path);
    assert.ok(source.includes(`("${feature}")`), `${path} reads the lock of ${feature}`);
    for (const subject of subjects) assert.ok(source.includes(`"${subject}"`), `${path}: ${subject}`);
    covered.add(feature);
  }
  assert.deepEqual([...covered].sort(), [...EXTENSION_FEATURES].sort());
});

test("locked controls show the badge where the action is offered", () => {
  const pins = [
    ["src/components/search/composer.tsx", /aria-label=\{`Unlock \$\{label\} with \$\{lock\.badge\}`\}/],
    ["src/components/search/composer.tsx", /\{locked \? <Lock className="size-3 text-muted-foreground" \/> : null\}/],
    ["src/components/run/results-panel.tsx", /<Lock className="size-2\.5" \/> \{livingLock\.badge\}/],
    ["src/components/run/living-research-panel.tsx", /<Lock className="size-3" \/> \{lock\.badge\} feature/],
    ["src/components/run/evidence-panel.tsx", /<Lock className="size-3\.5" \/> \{extractionLock\.badge\} · Extract evidence/],
    ["src/components/run/extraction-studio.tsx", /\) : extractionLock \? \(\s*<Lock className="size-3\.5" \/>/],
    ["src/components/run/zotero-dialog.tsx", /\{lock \? `\$\{lock\.badge\} · Reference manager`/],
    ["src/app/(app)/figures/page.tsx", /\{renderLock\.badge\} · Render/],
    ["src/app/(app)/figures/page.tsx", /\{entry\.id === "4k" && advancedLock \? <Lock className="size-2\.5" \/> : null\}/],
    ["src/app/(app)/data/[id]/page.tsx", /\{chartLock \? `\$\{chartLock\.badge\} · ` : null\}\{t\("Chart erstellen", "Create chart"\)\}/],
    ["src/app/(app)/writer/page.tsx", /`\$\{isGerman \? "Freischalten" : "Unlock"\} · \$\{importLock\.badge\}`/],
    ["src/app/(app)/writer/[id]/page.tsx", /<Lock className="size-3\.5" \/> Unlock with \{lock\.badge\}/],
    ["src/app/(app)/writer/[id]/page.tsx", /\{assistantLock \? \(\s*<WriterChatLocked lock=\{assistantLock\} \/>/],
  ];
  for (const [path, pattern] of pins) assert.match(read(path), pattern, path);
});

test("a locked interview study, living monitor or extraction stops before the request and shows no error", () => {
  const living = read("src/components/run/living-research-panel.tsx");
  assert.equal(living.match(/throw new LockedFeatureError\("living-reviews"\)/g)?.length, 2);
  assert.equal(living.match(/if \(error instanceof LockedFeatureError\) return;/g)?.length, 2);
  const interviews = read("src/app/(app)/interviews/page.tsx");
  assert.match(interviews, /throw new LockedFeatureError\("interview-studies"\)/);
  assert.match(interviews, /if \(error instanceof LockedFeatureError\) return;/);
  const { load } = workspaceLoader();
  const { LockedFeatureError } = load("extensions/features.ts");
  const error = new LockedFeatureError("webhooks");
  assert.equal(error.name, "LockedFeatureError");
  assert.match(error.message, /"webhooks" is locked/);
});
