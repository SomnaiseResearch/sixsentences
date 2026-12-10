import { useSyncExternalStore } from "react";

/** What the sample extension observed, shown by its overlay for end-to-end checks. */
export type SampleLog = {
  readonly claimedLimits: readonly string[];
  readonly pageViews: readonly string[];
  readonly requestedFeatures: readonly string[];
};

let current: SampleLog = { claimedLimits: [], pageViews: [], requestedFeatures: [] };
let listeners: readonly (() => void)[] = [];

/** Replaces the log with the result of `update` and notifies subscribers. */
export function recordSample(update: (log: SampleLog) => SampleLog): void {
  current = update(current);
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners = [...listeners, listener];
  return () => {
    listeners = listeners.filter((candidate) => candidate !== listener);
  };
}

/** The current log, re-rendering the caller when it changes. */
export function useSampleLog(): SampleLog {
  return useSyncExternalStore(subscribe, () => current, () => current);
}
