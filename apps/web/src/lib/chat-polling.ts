/** How often an active chat turn refreshes its persisted history. */
export const CHAT_POLL_INTERVAL_MS = 700;

/** The longest wait between history refreshes while they keep failing. */
export const CHAT_POLL_MAX_INTERVAL_MS = 10_000;

/** What one history refresh achieved; a superseded refresh says nothing about the API. */
export type ChatPollOutcome = "updated" | "failed" | "superseded";

/** The clock and timers the poll uses, injected so tests control time. */
export interface ChatPollTimers {
  now(): number;
  setTimeout(callback: () => void, delay: number): number;
  clearTimeout(timer: number): void;
}

/** The page's clock and timers. */
export const BROWSER_CHAT_POLL_TIMERS: ChatPollTimers = {
  now: () => performance.now(),
  setTimeout: (callback, delay) => window.setTimeout(callback, delay),
  clearTimeout: (timer) => window.clearTimeout(timer),
};

/**
 * The wait before the next history refresh: the normal cadence while refreshes
 * succeed, doubled for each consecutive failure up to a fixed cap.
 */
export function chatPollDelay(consecutiveFailures: number): number {
  if (!(consecutiveFailures > 0)) return CHAT_POLL_INTERVAL_MS;
  return Math.min(
    CHAT_POLL_INTERVAL_MS * 2 ** Math.min(consecutiveFailures, 16),
    CHAT_POLL_MAX_INTERVAL_MS,
  );
}

/**
 * Refresh now and again once each refresh has settled, so requests never
 * overlap. While refreshes succeed, each starts one interval after the
 * previous one started, as a fixed timer would. After a failure the loop
 * waits the full `chatPollDelay`, the next success restores the normal
 * cadence, and a superseded refresh keeps the count. Returns a function that
 * stops the loop.
 */
export function pollChatHistory(
  refresh: () => Promise<ChatPollOutcome>,
  timers: ChatPollTimers,
): () => void {
  let stopped = false;
  let failures = 0;
  let timer: number | null = null;
  const tick = async () => {
    const startedAt = timers.now();
    const outcome = await refresh().catch((): ChatPollOutcome => "failed");
    if (stopped) return;
    if (outcome === "updated") failures = 0;
    if (outcome === "failed") failures += 1;
    const elapsed = failures === 0 ? timers.now() - startedAt : 0;
    timer = timers.setTimeout(
      () => void tick(),
      Math.max(0, chatPollDelay(failures) - elapsed),
    );
  };
  void tick();
  return () => {
    stopped = true;
    if (timer !== null) timers.clearTimeout(timer);
  };
}
