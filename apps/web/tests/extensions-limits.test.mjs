import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { sampleExtensions, workspaceLoader } from "./helpers/extension-harness.mjs";
import { createSourceLoader } from "./helpers/source-modules.mjs";

const APP_DIRECTORY = fileURLToPath(new URL("../", import.meta.url));
const read = (path) => readFileSync(join(APP_DIRECTORY, path), "utf8");

/** The API client and registry of one app load with a recording window; without `webExtensions` the community module. */
function client(webExtensions, respond, { token = "token-a" } = {}) {
  const storage = new Map(token === null ? [] : [["six_token", token]]);
  const events = [];
  const window = {
    localStorage: {
      getItem: (key) => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
      removeItem: (key) => storage.delete(key),
    },
    dispatchEvent: (event) => events.push(event),
  };
  const fetch = async () => respond({ storage });
  const overrides = webExtensions ? { "@sixsentences/web-extensions": { webExtensions } } : {};
  const load = createSourceLoader({ overrides, globals: { window, fetch } });
  return { api: load("lib/api.ts"), registry: load("extensions/registry.ts"), events, storage };
}

const answer = (status, detail) => () =>
  new Response(JSON.stringify({ detail }), { status, headers: { "Content-Type": "application/json" } });

/** An extension that claims the limits with one of `codes` and records every limit it is offered. */
function claiming(...codes) {
  const offered = [];
  const webExtensions = [
    {
      id: "limits",
      onLimit: (limit) => {
        offered.push(limit);
        return codes.includes(limit.code);
      },
    },
  ];
  return { offered, webExtensions };
}

async function failure(promise) {
  try {
    await promise;
  } catch (error) {
    return error;
  }
  assert.fail("the request should fail");
}

function captureConsoleErrors() {
  const original = console.error;
  const calls = [];
  console.error = (...args) => calls.push(args);
  return { calls, restore: () => { console.error = original; } };
}

test("without an extension a 402 shows the community notice and 403 and 429 stay with the caller, as before", async () => {
  for (const [status, expected] of [[402, ["six:availability"]], [403, []], [429, []]]) {
    const community = client(undefined, answer(status, { code: "capacity_exhausted", error: "Limit reached." }));
    const error = await failure(community.api.apiRequest("/sample/limit", { method: "POST" }));
    assert.equal(error.status, status);
    assert.deepEqual(community.events.map((event) => event.type), expected, String(status));
    assert.equal(community.registry.claimedByExtension(error), false);
    if (status === 402) assert.deepEqual(community.events[0].detail, { kind: "resource", message: error.message });
  }
});

test("a limit handler receives the parsed answer, and a claimed limit skips the community notice", async () => {
  for (const status of [402, 403, 429]) {
    const extension = claiming("sample_limit");
    const detail = { code: "sample_limit", error: "Sample tier reached.", hint: "sample-tier", allowance: { percent: 12 } };
    const claimed = client(extension.webExtensions, answer(status, detail));
    const error = await failure(claimed.api.apiRequest("/sample/limit", { method: "POST" }));

    assert.deepEqual(claimed.events, [], String(status));
    assert.equal(claimed.registry.claimedByExtension(error), true);
    assert.equal(extension.offered.length, 1);
    const [limit] = extension.offered;
    assert.equal(Object.isFrozen(limit), true);
    assert.equal(Object.isFrozen(limit.fields), true);
    assert.deepEqual(
      { status: limit.status, code: limit.code, message: limit.message, fields: limit.fields },
      { status, code: "sample_limit", message: error.message, fields: detail },
    );
    assert.equal(limit.error, error);
    assert.notEqual(limit.fields, error.detail, "the handler gets a copy of the detail");
    assert.equal(Object.isFrozen(limit.fields.allowance), true);
    assert.equal(Object.isFrozen(error.detail.allowance), false, "the caller's detail stays as it is");
  }
});

test("a declined limit keeps the community response and the caller's own notice", async () => {
  const extension = claiming("sample_limit");
  const declined = client(extension.webExtensions, answer(402, { code: "capacity_exhausted" }));
  const error = await failure(declined.api.apiRequest("/sample/limit"));

  assert.equal(extension.offered.length, 1);
  assert.deepEqual(declined.events.map((event) => [event.type, event.detail.kind]), [["six:availability", "resource"]]);
  assert.equal(declined.registry.claimedByExtension(error), false);
  assert.equal(declined.registry.claimedByExtension(new Error("other")), false);
  assert.equal(declined.registry.claimedByExtension(null), false);
});

test("only limit answers to signed-in requests of the current session are offered", async () => {
  for (const status of [400, 404, 409, 413, 422, 500, 503]) {
    const extension = claiming("sample_limit");
    const other = client(extension.webExtensions, answer(status, { code: "sample_limit" }));
    const error = await failure(other.api.apiRequest("/sample/limit"));
    assert.equal(error.status, status);
    assert.deepEqual(extension.offered, [], String(status));
    assert.deepEqual(other.events, []);
  }

  const signedOut = claiming("sample_limit");
  const unauthorized = client(signedOut.webExtensions, answer(401, { code: "sample_limit" }));
  await failure(unauthorized.api.apiRequest("/sample/limit"));
  assert.deepEqual(signedOut.offered, []);
  assert.deepEqual(unauthorized.events.map((event) => event.type), ["six:unauthorized"]);

  const anonymous = claiming("sample_limit");
  const publicRequest = client(anonymous.webExtensions, answer(402, { code: "sample_limit" }));
  await failure(publicRequest.api.apiRequest("/sample/limit", { auth: false }));
  assert.deepEqual(anonymous.offered, []);
  assert.deepEqual(publicRequest.events, []);

  for (const status of [402, 429]) {
    const tokenless = claiming("sample_limit");
    const withoutSession = client(tokenless.webExtensions, answer(status, { code: "sample_limit" }), { token: null });
    await failure(withoutSession.api.apiRequest("/sample/limit"));
    assert.deepEqual(tokenless.offered, [], `a request without a session token is not offered (${status})`);
    assert.deepEqual(withoutSession.events.map((event) => event.type), status === 402 ? ["six:availability"] : []);
  }

  const replaced = claiming("sample_limit");
  const newerSession = client(replaced.webExtensions, ({ storage }) => {
    storage.set("six_token", "token-b");
    return answer(402, { code: "sample_limit" })();
  });
  await failure(newerSession.api.apiRequest("/sample/limit"));
  assert.deepEqual(replaced.offered, []);
  assert.deepEqual(newerSession.events, []);
});

test("handlers are asked in order until one claims, and a failing handler is logged and skipped", async () => {
  const asked = [];
  const webExtensions = [
    { id: "failing", onLimit: () => { asked.push("failing"); throw new Error("handler failure"); } },
    { id: "declining", onLimit: () => { asked.push("declining"); return false; } },
    { id: "truthy", onLimit: () => { asked.push("truthy"); return "yes"; } },
    { id: "claiming", onLimit: () => { asked.push("claiming"); return true; } },
    { id: "unasked", onLimit: () => { asked.push("unasked"); return true; } },
  ];
  const ordered = client(webExtensions, answer(429, { code: "sample_quota" }));
  const console = captureConsoleErrors();
  let error;
  try {
    error = await failure(ordered.api.apiRequest("/sample/limit"));
  } finally {
    console.restore();
  }

  assert.deepEqual(asked, ["failing", "declining", "truthy", "claiming"]);
  assert.equal(ordered.registry.claimedByExtension(error), true);
  assert.equal(console.calls.length, 1);
  assert.match(console.calls[0][0], /"failing" failed while handling a limit answer/);
});

test("a detail without fields gives the handler empty fields and no code", async () => {
  for (const detail of ["Too many requests.", ["sample_limit"], null]) {
    const extension = claiming();
    const plain = client(extension.webExtensions, answer(429, detail));
    await failure(plain.api.apiRequest("/sample/limit"));
    const [limit] = extension.offered;
    assert.equal(limit.code, null, JSON.stringify(detail));
    assert.deepEqual(limit.fields, {});
  }
  const nested = claiming();
  const wrapped = client(nested.webExtensions, answer(402, { detail: { code: "sample_limit" } }));
  await failure(wrapped.api.apiRequest("/sample/limit"));
  assert.equal(nested.offered[0].code, "sample_limit", "a nested code counts like the community reads it");
});

test("the sample extension claims its two codes and nothing else", async () => {
  const sample = sampleExtensions();
  for (const [status, code, claimed] of [[402, "sample_limit", true], [429, "sample_quota", true], [402, "capacity_exhausted", false]]) {
    const run = client(sample, answer(status, { code, hint: "sample-tier" }));
    const error = await failure(run.api.apiRequest("/sample/limit"));
    assert.equal(run.registry.claimedByExtension(error), claimed, `${status} ${code}`);
  }
});

test("the chat stream, the specialist turn and the citation download offer limit answers too", async () => {
  const paths = [
    ["chat stream", (api) => api.api.chatStream(7, "Why?", undefined, undefined, "turn-1", () => undefined)],
    ["specialist turn", (api) => api.api.writerChatStream(7, "Tighten this.", null, undefined, "main.tex", () => undefined)],
    ["citation download", (api) => api.downloadLibraryCitations([1], "apa")],
  ];
  for (const [name, send] of paths) {
    for (const [status, code, claimed] of [[429, "sample_limit", true], [403, "other_code", false], [402, "capacity_exhausted", false]]) {
      const extension = claiming("sample_limit");
      const run = client(extension.webExtensions, answer(status, { code }));
      const error = await failure(send(run.api));
      assert.equal(error.status, status, `${name} ${status}`);
      assert.deepEqual(extension.offered.map((limit) => [limit.status, limit.code]), [[status, code]], `${name} ${status}`);
      assert.equal(run.registry.claimedByExtension(error), claimed, `${name} ${status}`);
      assert.deepEqual(run.events.map((event) => event.type), status === 402 ? ["six:availability"] : [], `${name} ${status}`);
    }
  }
});

test("every request path offers limit answers through the same check", () => {
  const api = read("src/lib/api.ts");
  assert.match(api, /^import \{ claimLimit, extensionErrorMessage, isLimitStatus \} from "@\/extensions\/registry";$/m);
  assert.match(
    api,
    /function announceAvailabilityError\(error: ApiError, sentToken: string \| null\) \{\s*if \(getToken\(\) !== sentToken \|\| \(sentToken !== null && claimLimit\(error\)\)\) return;/,
  );
  assert.equal(api.match(/isLimitStatus\((?:res|response)\.status\)\) announceAvailabilityError\(error, token\);/g).length, 4);
  assert.match(api, /if \(auth && isLimitStatus\(res\.status\)\) announceAvailabilityError\(error, token\);/);
  assert.doesNotMatch(api, /status === 402/);
});

const GUARDED_NOTICES = [
  ["src/app/(app)/library/page.tsx", /if \(claimedByExtension\(error\)\) return;\s*toast\.error\(error instanceof Error \? error\.message : "That didn't work\."\);\s*\},\s*\}\);\s*return \(\s*<Popover/],
  ["src/app/(app)/figures/page.tsx", /Rendering started[\s\S]{0,200}?onError: \(error\) => \{\s*if \(claimedByExtension\(error\)\) return;\s*toast\.error/],
  ["src/components/settings/team-settings.tsx", /if \(claimedByExtension\(error\)\) return;\s*toast\.error\(error instanceof Error \? error\.message : "Member could not be added\."\);/],
  ["src/components/settings/api-key-settings.tsx", /if \(claimedByExtension\(error\)\) return;\s*toast\.error\(error instanceof Error \? error\.message : "API key creation failed\."\);/],
  ["src/components/search/composer.tsx", /if \(claimedByExtension\(error\)\) return;\s*toast\.error\(error instanceof Error \? error\.message : "Could not start the search\."\);/],
  ["src/components/run/report-button.tsx", /catch \(error\) \{\s*if \(!claimedByExtension\(error\)\) \{\s*toast\.error\(\s*error instanceof Error \? error\.message : "The report could not be written\.",/],
  ["src/components/run/chat-panel.tsx", /webSearchQuery: variables\.webSearchQuery,\s*\}\);\s*if \(!claimedByExtension\(error\)\) toast\.error\(message\);/],
  ["src/components/run/chat-panel.tsx", /if \(claimedByExtension\(error\)\) return;\s*toast\.error\(\s*error instanceof Error \? error\.message : "The search could not start\.",/],
  ["src/components/run/results-panel.tsx", /if \(claimedByExtension\(error\)\) return;\s*toast\.error\(error instanceof Error \? error\.message : "Living review could not be updated\."\);/],
  ["src/components/run/living-research-panel.tsx", /if \(claimedByExtension\(error\)\) return;\s*toast\.error\(error instanceof Error \? error\.message : "Settings could not be saved\."\);/],
  ["src/components/run/living-research-panel.tsx", /if \(claimedByExtension\(error\)\) return;\s*toast\.error\(error instanceof Error \? error\.message : "Refresh could not start\."\);/],
];

test("the components behind the limited actions skip their own notice for a claimed limit", () => {
  for (const [path, guard] of GUARDED_NOTICES) {
    const source = read(path);
    assert.match(source, guard, path);
    assert.match(source, /^import \{ claimedByExtension \} from "@\/extensions\/registry";$/m, path);
  }
  const source = [...new Set(GUARDED_NOTICES.map(([path]) => path))].map(read).join("\n");
  assert.equal(source.match(/claimedByExtension\(error\)/g).length, GUARDED_NOTICES.length);
});

/** Renders a settings component and returns its mutations, its notices and a claimed and an unclaimed limit error. */
function settingsMutations(path, overrides) {
  const { load, record } = workspaceLoader({
    webExtensions: [{ id: "limits", onLimit: (limit) => limit.code === "sample_limit" }],
    overrides,
  });
  const { ApiError } = createSourceLoader()("lib/api.ts");
  renderToStaticMarkup(createElement(load(path).default));
  const registry = load("extensions/registry.ts");
  const claimed = new ApiError(402, "Sample tier reached.", { code: "sample_limit" });
  const declined = new ApiError(402, "Capacity reached.", { code: "capacity_exhausted" });
  assert.equal(registry.claimLimit(claimed), true);
  assert.equal(registry.claimLimit(declined), false);
  return { mutations: record.mutations, toasts: record.toasts, claimed, declined };
}

test("adding a member and creating a key stay silent for a claimed limit and report any other error", () => {
  const team = settingsMutations("components/settings/team-settings.tsx", {
    "@/hooks/queries": { useMembers: () => ({ data: [], isLoading: false }) },
    "@/lib/api": { api: {} },
  });
  const [add] = team.mutations;
  add.onError(team.claimed);
  assert.deepEqual(team.toasts, []);
  add.onError(team.declined);
  add.onError("unknown");
  assert.deepEqual(team.toasts, [["error", "Capacity reached."], ["error", "Member could not be added."]]);

  const keys = settingsMutations("components/settings/api-key-settings.tsx", {
    "@/hooks/queries": {
      useApiKeys: () => ({ data: [], isLoading: false, isError: false }),
      useApiKeyScopes: () => ({ data: undefined }),
    },
    "@/lib/api": { api: {} },
  });
  const [create, revoke] = keys.mutations;
  create.onError(keys.claimed);
  assert.deepEqual(keys.toasts, []);
  create.onError(keys.declined);
  revoke.onError(keys.claimed);
  assert.deepEqual(keys.toasts, [["error", "Capacity reached."], ["error", "Sample tier reached."]]);
});
