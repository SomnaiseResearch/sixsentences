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

/** A navigation entry to an in-app path such as `/example`. */
export interface ExtensionNavItem {
  id: string;
  label: ExtensionText;
  href: string;
  placement: ExtensionNavPlacement;
  icon?: ExtensionIconComponent;
  order?: number;
  visible?: ExtensionVisibility;
}

/**
 * Extension tab ids carry this prefix, so they never collide with a community
 * tab; the rest uses lowercase letters, digits, dots, underscores and hyphens.
 */
export type ExtensionSettingsTabId = `ext:${string}`;

/** A settings tab listed after the community tabs. */
export interface ExtensionSettingsTab {
  id: ExtensionSettingsTabId;
  label: ExtensionText;
  icon?: ExtensionIconComponent;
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
 * Sees each HTTP 402 answer to a signed-in request before the default notice.
 * Returning true means the extension presented the error, so the notice is skipped.
 */
export type ExtensionErrorHandler = (error: ApiError) => boolean;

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
  onApiError?: ExtensionErrorHandler;
  analytics?: ExtensionAnalytics;
}
