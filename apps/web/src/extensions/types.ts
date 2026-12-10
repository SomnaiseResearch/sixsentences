/**
 * Contract between the community web app and a deployment's extension module.
 *
 * A deployment selects its module at build time with `SIX_WEB_EXTENSIONS`. The
 * module exports `webExtensions`, a list of the extensions described here, and
 * every contribution is optional. The community build selects
 * `src/extensions/none.ts`, which exports an empty list.
 */
import type { ComponentType } from "react";

import type { ApiError } from "@/lib/api";

/** Named places in the community UI that render extension components. */
export const EXTENSION_SLOT_NAMES = [
  "sidebar-footer",
  "user-menu-subtitle",
  "header-end",
  "account-settings",
  "account-workspace",
  "account-deletion",
  "account-rights",
  "legal-documents",
  "reacceptance-links",
] as const;

export type ExtensionSlotName = (typeof EXTENSION_SLOT_NAMES)[number];

/**
 * Named community visuals that one extension component may render instead of
 * the community default: `auth-artwork` fills the artwork panel of the sign-in,
 * registration and password pages, and `agent-activity` is the animated
 * indicator shown while an agent works.
 */
export const EXTENSION_REPLACEABLE_SLOT_NAMES = ["auth-artwork", "agent-activity"] as const;

export type ExtensionReplaceableSlotName = (typeof EXTENSION_REPLACEABLE_SLOT_NAMES)[number];

/** What a replaceable slot passes to its community default and to a replacement. */
export type ExtensionReplacementProps = { className?: string };

/** The `/auth/me` payload as the API sent it, including fields an API extension adds. */
export type ExtensionAccount = Readonly<Record<string, unknown>>;

/** Shows a contribution only when it returns true for the signed-in account. */
export type ExtensionVisibility = (account: ExtensionAccount | null) => boolean;

/** Visible text, either one string or one per interface language. */
export type ExtensionText = string | Readonly<{ en: string; de: string }>;

export type ExtensionIconComponent = ComponentType<{ className?: string }>;

export type ExtensionNavPlacement = "sidebar" | "user-menu";

/** The community settings tabs, in the order the settings dialog lists them. */
export const COMMUNITY_SETTINGS_TABS = [
  "account",
  "assistant",
  "api-keys",
  "integrations",
  "team",
  "webhooks",
  "legal",
] as const;

export type CommunitySettingsTabId = (typeof COMMUNITY_SETTINGS_TABS)[number];

/**
 * Extension tab ids carry this prefix, so they never collide with a community
 * tab; the rest uses lowercase letters, digits, dots, underscores and hyphens.
 */
export type ExtensionSettingsTabId = `ext:${string}`;

/** A tab the settings dialog can open: a community tab or an extension tab. */
export type ExtensionSettingsTarget = CommunitySettingsTabId | ExtensionSettingsTabId;

type ExtensionNavEntry = {
  id: string;
  label: ExtensionText;
  placement: ExtensionNavPlacement;
  icon?: ExtensionIconComponent;
  order?: number;
  visible?: ExtensionVisibility;
};

/**
 * A navigation entry that opens either an in-app path such as `/example` or,
 * with `settingsTab`, the settings dialog at a community or extension tab.
 */
export type ExtensionNavItem = ExtensionNavEntry &
  ({ href: string; settingsTab?: undefined } | { settingsTab: ExtensionSettingsTarget; href?: undefined });

/**
 * A settings tab placed after the community tab named by `after`, or after the
 * last community tab; tabs placed after the same tab follow their `order`.
 */
export interface ExtensionSettingsTab {
  id: ExtensionSettingsTabId;
  label: ExtensionText;
  icon?: ExtensionIconComponent;
  after?: CommunitySettingsTabId;
  order?: number;
  visible?: ExtensionVisibility;
  Component: ComponentType;
}

/** A component rendered in one named slot of the community UI. */
export interface ExtensionSlotComponent {
  id: string;
  slot: ExtensionSlotName;
  order?: number;
  Component: ComponentType;
}

/**
 * A component rendered instead of the community default of one replaceable
 * slot. It receives the className the default gets, and the default takes its
 * place again when it fails.
 */
export interface ExtensionSlotReplacement {
  id: string;
  slot: ExtensionReplaceableSlotName;
  Component: ComponentType<ExtensionReplacementProps>;
}

/** A component mounted once in the signed-in workspace, such as a dialog. */
export interface ExtensionOverlay {
  id: string;
  Component: ComponentType;
}

/**
 * The HTTP statuses of limit answers: 402, which a deployment's API may use for
 * its own limits, and 403 and 429, which the community API sends when a
 * workspace lacks a capability or reaches a capacity, concurrency or rate limit.
 */
export const EXTENSION_LIMIT_STATUSES = [402, 403, 429] as const;

/**
 * A limit answer to a signed-in request, as a limit handler receives it; frozen.
 * `status` is one of EXTENSION_LIMIT_STATUSES, `code` the stable code of the
 * answer such as `capacity_exhausted` or null, and `message` the text the
 * community shows. `fields` holds every field of the answer's detail, including
 * the ones an API extension adds, and is empty when the detail is not an
 * object; text in it is not checked. `error` is what the code that sent the
 * request receives.
 */
export interface ExtensionLimit {
  readonly status: number;
  readonly code: string | null;
  readonly message: string;
  readonly fields: Readonly<Record<string, unknown>>;
  readonly error: ApiError;
}

/**
 * Sees each limit answer before the community reacts to it. Returning true
 * claims it: the extension presents the limit itself, so the community notice
 * is skipped, and so are the notices of components that ask
 * `claimedByExtension(error)` from the registry.
 */
export type ExtensionLimitHandler = (limit: ExtensionLimit) => boolean;

/** Receives the path of every workspace page the user opens, without query or fragment. */
export interface ExtensionAnalytics {
  pageView?: (path: string) => void;
}

/** One extension; ids must be unique per kind of contribution. */
export interface WebExtension {
  id: string;
  nav?: readonly ExtensionNavItem[];
  settingsTabs?: readonly ExtensionSettingsTab[];
  slots?: readonly ExtensionSlotComponent[];
  replacements?: readonly ExtensionSlotReplacement[];
  overlays?: readonly ExtensionOverlay[];
  onLimit?: ExtensionLimitHandler;
  analytics?: ExtensionAnalytics;
}
