import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { OWNER, workspaceLoader } from "./helpers/extension-harness.mjs";
import { createSourceLoader } from "./helpers/source-modules.mjs";

const OPERATOR_PAGE = new URL("./fixtures/web-extension/src/app/(app)/sample-operator/page.tsx", import.meta.url);
const isTrue = (value) => value === true;
const isNumber = (value) => typeof value === "number";
const isString = (value) => typeof value === "string";

const source = (path) => readFileSync(new URL(`../src/extensions/${path}`, import.meta.url), "utf8");

test("the pure reader has no client directive, so server code can call it, and the hook module has one", () => {
  assert.doesNotMatch(source("account-fields.ts"), /use client/);
  assert.match(source("account.ts"), /^"use client";\n/);
  assert.doesNotMatch(source("account.ts"), /export function accountField/);
});

test("accountField returns a field only when the account has it and the check accepts it", () => {
  const { accountField } = createSourceLoader()("extensions/account-fields.ts");
  const account = Object.freeze({ ...OWNER, operator: true, allowance: 42, label: "", nothing: null });

  assert.equal(accountField(account, "operator", isTrue), true);
  assert.equal(accountField(account, "allowance", isNumber), 42);
  assert.equal(accountField(account, "label", isString), "");
  assert.equal(accountField(account, "allowance", isString), undefined, "a rejected value");
  assert.equal(accountField(account, "nothing", isString), undefined);
  assert.equal(accountField(account, "missing", isString), undefined);
  assert.equal(accountField(account, "toString", (value) => typeof value === "function"), undefined, "inherited members are no fields");
  assert.equal(accountField(null, "operator", isTrue), undefined);
});

/** Renders `read(account)` for the signed-in `me` through useExtensionAccount. */
function renderAccount(me, read) {
  const { load } = workspaceLoader({ me });
  const { useExtensionAccount } = load("extensions/account.ts");
  const seen = [];
  function Reader() {
    const account = useExtensionAccount();
    seen.push(account);
    return createElement("output", null, read(account));
  }
  return { html: renderToStaticMarkup(createElement(Reader)), account: seen[0] };
}

test("useExtensionAccount gives a copy of /auth/me, frozen down to nested values, with the fields API extensions add", () => {
  const me = { ...OWNER, operator: true, allowance: { percent: 80, history: [{ month: 1 }] } };
  const { html, account } = renderAccount(me, (view) => String(view.allowance.percent));

  assert.equal(html, "<output>80</output>");
  assert.notEqual(account, me);
  assert.equal(account.operator, true);
  for (const value of [account, account.allowance, account.allowance.history, account.allowance.history[0]]) {
    assert.equal(Object.isFrozen(value), true);
  }
  assert.equal(Reflect.set(account, "role", "member"), false);
  assert.equal(Reflect.set(account.allowance, "percent", 0), false);
  assert.equal(me.role, "owner");
  assert.equal(me.allowance.percent, 80);
  assert.equal(Object.isFrozen(me.allowance), false, "the community account stays as it is");
  assert.equal(renderAccount(null, (view) => String(view)).account, null);
});

/** The sample operator page as the signed-in `me` sees it. */
function operatorPage(me) {
  const { load } = workspaceLoader({ me });
  return renderToStaticMarkup(createElement(load(OPERATOR_PAGE).default));
}

test("the sample operator page shows its tools only to accounts the API marks as operators", () => {
  assert.match(operatorPage({ ...OWNER, sample_operator: true }), /Operator tools are available\./);
  for (const me of [OWNER, { ...OWNER, sample_operator: "true" }, { ...OWNER, sample_operator: 1 }, null]) {
    assert.match(operatorPage(me), /only available to operators of this deployment/, JSON.stringify(me));
  }
});
