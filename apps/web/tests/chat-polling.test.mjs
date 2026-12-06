import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";

const read = (path) => readFileSync(join(process.cwd(), path), "utf8");
const compiled = ts.transpileModule(read("src/lib/chat-polling.ts"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
const polling = { exports: {} };
vm.runInNewContext(compiled, { module: polling, exports: polling.exports });
const {
  CHAT_POLL_INTERVAL_MS,
  CHAT_POLL_MAX_INTERVAL_MS,
  chatPollDelay,
  pollChatHistory,
} = polling.exports;
const chatPanel = read("src/components/run/chat-panel.tsx");

const settle = async () => {
  for (let index = 0; index < 8; index += 1) await Promise.resolve();
};

// Drives the loop with scripted refresh outcomes and a manual clock.
function pollFixture(outcomes) {
  const pending = new Map();
  const delays = [];
  const clock = { now: 0 };
  let nextTimer = 1;
  let refreshes = 0;
  const timers = {
    now: () => clock.now,
    setTimeout(callback, delay) {
      const id = nextTimer++;
      pending.set(id, callback);
      delays.push(delay);
      return id;
    },
    clearTimeout(id) {
      pending.delete(id);
    },
  };
  const stop = pollChatHistory(() => {
    const outcome = outcomes[refreshes] ?? "updated";
    refreshes += 1;
    return typeof outcome === "function" ? outcome(clock) : Promise.resolve(outcome);
  }, timers);
  return {
    delays,
    stop,
    get refreshes() { return refreshes; },
    get pendingTimers() { return pending.size; },
    async fire() {
      const [id, callback] = [...pending.entries()][0];
      pending.delete(id);
      callback();
      await settle();
    },
  };
}

test("the poll keeps its normal cadence and doubles the wait per failure up to a cap", () => {
  assert.equal(CHAT_POLL_INTERVAL_MS, 700);
  assert.equal(CHAT_POLL_MAX_INTERVAL_MS, 10_000);
  assert.deepEqual(
    [0, 1, 2, 3, 4, 5, 40].map(chatPollDelay),
    [700, 1_400, 2_800, 5_600, 10_000, 10_000, 10_000],
  );
  for (const invalid of [-1, Number.NaN]) assert.equal(chatPollDelay(invalid), 700);
});

test("failed refreshes back off and the next success restores the cadence", async () => {
  const poll = pollFixture(["updated", "failed", "failed", "failed", "failed", "failed", "updated", "updated"]);
  await settle();
  for (let index = 0; index < 7; index += 1) await poll.fire();
  assert.equal(poll.refreshes, 8);
  assert.deepEqual(poll.delays, [700, 1_400, 2_800, 5_600, 10_000, 10_000, 700, 700]);
  poll.stop();
});

test("successful refreshes keep a fixed cadence however long each one takes", async () => {
  const took = (milliseconds, outcome) => (clock) => {
    clock.now += milliseconds;
    return Promise.resolve(outcome);
  };
  const poll = pollFixture([
    took(250, "updated"),
    took(900, "updated"),
    took(3_000, "failed"),
    took(250, "updated"),
  ]);
  await settle();
  for (let index = 0; index < 3; index += 1) await poll.fire();
  assert.deepEqual(poll.delays, [450, 0, 1_400, 450]);
  poll.stop();
});

test("a superseded refresh neither counts as a failure nor resets the backoff", async () => {
  const poll = pollFixture(["failed", "superseded", "failed", "superseded", "updated"]);
  await settle();
  for (let index = 0; index < 4; index += 1) await poll.fire();
  assert.deepEqual(poll.delays, [1_400, 1_400, 2_800, 2_800, 700]);
  poll.stop();
});

test("a refresh that throws counts as a failure instead of ending the poll", async () => {
  const poll = pollFixture([() => Promise.reject(new Error("network")), "updated"]);
  await settle();
  assert.deepEqual(poll.delays, [1_400]);
  await poll.fire();
  assert.deepEqual(poll.delays, [1_400, 700]);
  poll.stop();
});

test("requests never overlap and nothing is scheduled after the poll stops", async () => {
  let finish;
  const poll = pollFixture(["updated", () => new Promise((resolve) => { finish = resolve; })]);
  await settle();
  assert.equal(poll.refreshes, 1);
  await poll.fire();
  assert.equal(poll.refreshes, 2);
  assert.equal(poll.pendingTimers, 0, "the next refresh waits for the current one to settle");
  poll.stop();
  finish("updated");
  await settle();
  assert.equal(poll.pendingTimers, 0);
  assert.equal(poll.refreshes, 2);
});

test("stopping the poll clears its pending refresh", async () => {
  const poll = pollFixture(["updated"]);
  await settle();
  assert.equal(poll.pendingTimers, 1);
  poll.stop();
  assert.equal(poll.pendingTimers, 0);
});

test("the run chat polls its history through the backoff loop", () => {
  const start = chatPanel.indexOf("// The API publishes the user turn and each real tool call");
  assert.ok(start >= 0);
  const effect = chatPanel.slice(start, chatPanel.indexOf("\n  }, [", start));
  assert.match(effect, /const stop = pollChatHistory\(async \(\) => \{/);
  assert.match(effect, /\{ queryKey: \["chat", String\(runId\)\] \},\s*\{ throwOnError: true, cancelRefetch: false \}/);
  assert.match(effect, /error instanceof CancelledError \? "superseded" : "failed"/);
  assert.match(effect, /\}, BROWSER_CHAT_POLL_TIMERS\);/);
  assert.match(effect, /window\.setTimeout\(stop, 15_000\)/);
  assert.doesNotMatch(chatPanel, /setInterval\(refresh, 700\)/);
});
