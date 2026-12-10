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
  "desktop-client-entry",
  "desktop-client-actions",
  "desktop-client-setup",
  "desktop-client-start",
  "capture-install",
] as const;

export type ExtensionSlotName = (typeof EXTENSION_SLOT_NAMES)[number];

/**
 * Named community parts that one extension component may render instead of
 * the community default: `auth-artwork` fills the artwork panel of the sign-in,
 * registration and password pages, `agent-activity` is the animated indicator
 * shown while an agent works, `login-signup-closed` the sentence after "New
 * registrations are currently closed." on the sign-in page, `user-menu-role`
 * the role in the user-menu button, `user-menu-feedback` the menu entry for
 * ideas and feedback, `desktop-client-intro` the explanation of
 * the empty live sessions view, `desktop-client-dialog-header` the title and
 * description of the desktop client dialog, and `capture-install-description`
 * the description of the Browser Capture dialog.
 */
export const EXTENSION_REPLACEABLE_SLOT_NAMES = [
  "auth-artwork",
  "agent-activity",
  "login-signup-closed",
  "user-menu-role",
  "user-menu-feedback",
  "desktop-client-intro",
  "desktop-client-dialog-header",
  "capture-install-description",
] as const;

export type ExtensionReplaceableSlotName = (typeof EXTENSION_REPLACEABLE_SLOT_NAMES)[number];

/** The desktop client the API offers for live sessions, as `GET /interviews/live/config` describes it. */
export type ExtensionDesktopClient = Readonly<{
  status: "available" | "unavailable";
  platforms: readonly string[];
  download_url: string | null;
  minimum_version: string | null;
}>;

/**
 * What a slot passes to its components and replacements; only the desktop
 * client places pass anything. `sessionPurpose` names the live sessions a view
 * shows (null for all of them), `desktopClient` the client the API offers
 * (null while it is unknown).
 */
export interface ExtensionSlotProps {
  sessionPurpose?: "conversation" | "brainstorm" | null;
  desktopClient?: ExtensionDesktopClient | null;
}

/** What a replaceable slot passes to its community default and to a replacement. */
export type ExtensionReplacementProps = { className?: string } & ExtensionSlotProps;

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
  Component: ComponentType<ExtensionSlotProps>;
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

/**
 * Workspace features an extension may lock in the interface, each named after
 * the community controls it covers: `live-discovery` (live search, PubMed,
 * semantic sweep and citation snowballing), `expert-search` (scope, retrieval
 * and known-work controls of a review), `full-text-review` (grey-literature
 * web search, full-text acquisition and screening, protocol approval gates),
 * `web-search` (web search of a quick answer), `evidence-extraction`,
 * `living-reviews`, `reference-manager-sync` (connecting, syncing and importing
 * in the Integrations settings), `reference-manager-publishing` (publishing a
 * search to a reference manager), `api-keys`, `webhooks`, `team-members`,
 * `figure-rendering`, `advanced-figures` (4K output and strict review),
 * `data-charts`, `manuscript-imports` (Word, LaTeX, template and source
 * imports), `manuscript-projects` (more files in one manuscript),
 * `writing-assistant` and `interview-studies`.
 */
export const EXTENSION_FEATURES = [
  "live-discovery",
  "expert-search",
  "full-text-review",
  "web-search",
  "evidence-extraction",
  "living-reviews",
  "reference-manager-sync",
  "reference-manager-publishing",
  "api-keys",
  "webhooks",
  "team-members",
  "figure-rendering",
  "advanced-figures",
  "data-charts",
  "manuscript-imports",
  "manuscript-projects",
  "writing-assistant",
  "interview-studies",
] as const;

export type ExtensionFeature = (typeof EXTENSION_FEATURES)[number];

/**
 * How a locked feature presents itself: `badge` names what unlocks it, shown
 * with a lock icon on its controls, and `notice` explains the lock where the
 * feature is offered.
 */
export interface ExtensionFeatureLock {
  readonly badge: ExtensionText;
  readonly notice?: ExtensionText;
}

/**
 * Locks features in the interface, while the API stays the authority that
 * refuses them. `useLocks` is a React hook the community calls while rendering
 * a control; its result says for each feature whether it is locked for the
 * signed-in workspace. `request` runs instead of the action of a locked control
 * and receives the name of that control in the interface language.
 */
export interface ExtensionFeatureAccess {
  useLocks: () => (feature: ExtensionFeature) => ExtensionFeatureLock | null;
  request: (feature: ExtensionFeature, subject: string) => void;
}

/**
 * A checkbox on the registration page, after the legal confirmations. Its
 * answer joins the registration request as the boolean field `name`.
 */
export interface ExtensionRegistrationField {
  id: string;
  name: string;
  label: ExtensionText;
}

/**
 * Browser storage removed whenever the signed-in identity changes, together
 * with the community's own keys: exact keys, or prefixes that end in ":".
 */
export interface ExtensionSignOutStorage {
  session?: readonly string[];
  local?: readonly string[];
}

/**
 * User-facing text for stable error codes of the deployment's API, keyed by
 * code. It takes the place of the community text and of the status fallback
 * for that code, except in answers with status 401 or 403.
 */
export type ExtensionErrorMessages = Readonly<Record<string, string>>;

/** How the model picker presents the catalog; `showLockedModels` lists locked models, disabled, instead of hiding them. */
export interface ExtensionModelPicker {
  showLockedModels?: boolean;
}

/** The pages the product tour can open for a step. */
export const EXTENSION_TOUR_ROUTES = [
  "home",
  "demo",
  "library",
  "writer",
  "writer-demo",
  "figures",
  "data",
  "interviews",
  "brainstorming",
  "surveys",
] as const;

export type ExtensionTourRoute = (typeof EXTENSION_TOUR_ROUTES)[number];

/** Where the card of a tour step sits next to its target. */
export const EXTENSION_TOUR_PLACEMENTS = ["right", "left", "below", "above"] as const;

/**
 * A step of the product tour, shown right after the community step whose
 * spotlight target is `after`. `target` names the `data-tour` anchor it
 * highlights, which an extension component may render, and `route` the page
 * the tour opens for it.
 */
export interface ExtensionTourStep {
  id: string;
  after: string;
  target?: string;
  route?: ExtensionTourRoute;
  chapter: ExtensionText;
  title: ExtensionText;
  body: ExtensionText;
  features?: readonly ExtensionText[];
  hint?: ExtensionText;
  placement?: (typeof EXTENSION_TOUR_PLACEMENTS)[number];
  padding?: number;
  desktopOnly?: boolean;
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
  features?: ExtensionFeatureAccess;
  registrationFields?: readonly ExtensionRegistrationField[];
  signOutStorage?: ExtensionSignOutStorage;
  modelPicker?: ExtensionModelPicker;
  tourSteps?: readonly ExtensionTourStep[];
  errorMessages?: ExtensionErrorMessages;
}
