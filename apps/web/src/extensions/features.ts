"use client";

import { useRef } from "react";

import { extensionText, featureAccess, isExtensionText } from "@/extensions/registry";
import type { ExtensionFeature, ExtensionFeatureAccess, ExtensionFeatureLock } from "@/extensions/types";
import { useAuth } from "@/lib/auth";

/**
 * A feature an extension locks, in the interface language: `badge` names what
 * unlocks it and sits with a lock icon on its controls, `notice` explains the
 * lock where the feature is offered (or is null), and `request` hands an
 * attempt to the extension instead of running the locked action.
 */
export interface FeatureLock {
  readonly badge: string;
  readonly notice: string | null;
  readonly request: (subject: string) => void;
}

/** Stops an action of a locked feature after its lock was presented; callers show no error for it. */
export class LockedFeatureError extends Error {
  constructor(feature: ExtensionFeature) {
    super(`The feature "${feature}" is locked.`);
    this.name = "LockedFeatureError";
  }
}

const NO_LOCKS = (): null => null;
let reportedFailures: ReadonlySet<string> = new Set();

function reportFailure(feature: string, failure: unknown): void {
  if (reportedFailures.has(feature)) return;
  reportedFailures = new Set([...reportedFailures, feature]);
  console.error(`The web extension failed to decide whether "${feature}" is locked; it stays available.`, failure);
}

/** The extension's answer for one feature, or null when it is available or the answer is unusable. */
function lockOf(
  lookup: (feature: ExtensionFeature) => ExtensionFeatureLock | null,
  feature: ExtensionFeature,
): ExtensionFeatureLock | null {
  try {
    const lock = lookup(feature);
    if (lock === null || lock === undefined) return null;
    if (!isExtensionText(lock.badge) || (lock.notice !== undefined && !isExtensionText(lock.notice))) {
      throw new Error("A feature lock needs a badge and an optional notice, each a string or one string each for \"en\" and \"de\".");
    }
    return lock;
  } catch (failure) {
    reportFailure(feature, failure);
    return null;
  }
}

/**
 * The locks of one component, each kept as the same object while its texts do
 * not change, so callbacks and effects that depend on a lock stay stable.
 */
function useExtensionLocks(access: ExtensionFeatureAccess): (feature: ExtensionFeature) => FeatureLock | null {
  const { me } = useAuth();
  const lookup = access.useLocks();
  const presented = useRef<ReadonlyMap<ExtensionFeature, FeatureLock>>(new Map());
  return (feature) => {
    const lock = lockOf(lookup, feature);
    if (!lock) return null;
    const badge = extensionText(lock.badge, me?.language);
    const notice = lock.notice === undefined ? null : extensionText(lock.notice, me?.language);
    const previous = presented.current.get(feature);
    if (previous && previous.badge === badge && previous.notice === notice) return previous;
    const next: FeatureLock = {
      badge,
      notice,
      request: (subject) => {
        try {
          access.request(feature, subject);
        } catch (failure) {
          console.error(`The web extension failed to present the locked feature "${feature}".`, failure);
        }
      },
    };
    presented.current = new Map([...presented.current, [feature, next]]);
    return next;
  };
}

/**
 * Which workspace features an extension locks for the signed-in account. The
 * result maps a feature to its lock, or to null while it is available, which
 * is always the case without an extension; then no hook of an extension runs.
 * The provider is fixed at build time, so every render takes the same branch;
 * it is read here rather than at module load because extension modules may
 * import components that use this hook.
 */
export function useFeatureLocks(): (feature: ExtensionFeature) => FeatureLock | null {
  const access = featureAccess();
  return access ? useExtensionLocks(access) : NO_LOCKS;
}
