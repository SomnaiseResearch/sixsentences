/**
 * Serves the contributions of the extension module selected at build time.
 *
 * The module is validated once when it loads, so a malformed extension fails
 * the build rather than a page. Extension callbacks run behind guards: a
 * visibility check that throws hides its contribution, and a limit handler or
 * page-view reporter that throws is logged and skipped.
 */
import { webExtensions } from "@sixsentences/web-extensions";

import {
  COMMUNITY_SETTINGS_TABS,
  EXTENSION_LIMIT_STATUSES,
  EXTENSION_REPLACEABLE_SLOT_NAMES,
  EXTENSION_SLOT_NAMES,
  type CommunitySettingsTabId,
  type ExtensionAccount,
  type ExtensionLimit,
  type ExtensionNavItem,
  type ExtensionNavPlacement,
  type ExtensionOverlay,
  type ExtensionReplaceableSlotName,
  type ExtensionSettingsTab,
  type ExtensionSlotComponent,
  type ExtensionSlotName,
  type ExtensionSlotReplacement,
  type ExtensionText,
  type ExtensionVisibility,
  type WebExtension,
} from "@/extensions/types";
import type { ApiError } from "@/lib/api";

const APP_PATH = /^\/(?![/\\])[^\s\\]*$/;
const SETTINGS_TAB_ID = /^ext:[a-z0-9][a-z0-9._-]*$/;
const NAV_PLACEMENTS: ReadonlySet<string> = new Set(["sidebar", "user-menu"]);
const SLOT_NAMES: ReadonlySet<string> = new Set(EXTENSION_SLOT_NAMES);
const REPLACEABLE_SLOT_NAMES: ReadonlySet<string> = new Set(EXTENSION_REPLACEABLE_SLOT_NAMES);
const COMMUNITY_TABS: ReadonlySet<string> = new Set(COMMUNITY_SETTINGS_TABS);
const LAST_COMMUNITY_TAB: CommunitySettingsTabId = COMMUNITY_SETTINGS_TABS[COMMUNITY_SETTINGS_TABS.length - 1];
const LIMIT_STATUSES: ReadonlySet<number> = new Set(EXTENSION_LIMIT_STATUSES);
const CONTRIBUTION_LISTS = ["nav", "settingsTabs", "slots", "replacements", "overlays"] as const;
const EXTENSION_FIELDS: ReadonlySet<string> = new Set(["id", ...CONTRIBUTION_LISTS, "onLimit", "analytics"]);

const isObject = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object";

function requireShape(candidate: unknown): readonly WebExtension[] {
  if (!Array.isArray(candidate)) {
    throw new Error("The web extension module must export webExtensions as an array.");
  }
  for (const extension of candidate) {
    if (!isObject(extension)) throw new Error("Every web extension must be an object.");
    const unknownKeys = Object.keys(extension).filter((key) => !EXTENSION_FIELDS.has(key));
    if (unknownKeys.length > 0) {
      throw new Error(`The web extension "${String(extension.id)}" has unknown contributions: ${unknownKeys.join(", ")}.`);
    }
    for (const list of CONTRIBUTION_LISTS) {
      const items = extension[list];
      if (items !== undefined && !(Array.isArray(items) && items.every(isObject))) {
        throw new Error(`The ${list} of the web extension "${String(extension.id)}" must be a list of objects.`);
      }
    }
    if (extension.onLimit !== undefined && typeof extension.onLimit !== "function") {
      throw new Error(`The onLimit of the web extension "${String(extension.id)}" must be a function.`);
    }
  }
  return candidate;
}

function requireUniqueIds(kind: string, items: readonly { id: unknown }[]): void {
  const ids = items.map((item) => item.id);
  if (ids.some((id) => typeof id !== "string" || id.trim() === "")) {
    throw new Error(`Every ${kind} needs a non-empty id.`);
  }
  const repeated = ids.find((id, index) => ids.indexOf(id) !== index);
  if (repeated !== undefined) {
    throw new Error(`The ${kind} id "${String(repeated)}" is used more than once.`);
  }
}

/** Every replacement names a replaceable slot, and no slot has more than one. */
function validateReplacements(replacements: readonly ExtensionSlotReplacement[]): void {
  requireUniqueIds("web extension slot replacement", replacements);
  validateComponents(replacements);
  for (const replacement of replacements) {
    if (!REPLACEABLE_SLOT_NAMES.has(replacement.slot)) {
      throw new Error(`The web extension slot replacement "${replacement.id}" names the unknown replaceable slot "${replacement.slot}".`);
    }
  }
  for (const slot of EXTENSION_REPLACEABLE_SLOT_NAMES) {
    const competing = replacements.filter((replacement) => replacement.slot === slot);
    if (competing.length > 1) {
      const ids = competing.map((replacement) => `"${replacement.id}"`).join(", ");
      throw new Error(`The replaceable slot "${slot}" takes one replacement, but ${ids} all replace it.`);
    }
  }
}

const isText = (value: unknown): boolean =>
  typeof value === "string"
    ? value.trim() !== ""
    : isObject(value) && [value.en, value.de].every((text) => typeof text === "string" && text.trim() !== "");
const isComponent = (value: unknown): boolean =>
  typeof value === "function" || (value !== null && typeof value === "object");

/** Labelled contributions have text for both languages and icons that are components. */
function validateLabels(items: readonly (ExtensionNavItem | ExtensionSettingsTab)[]): void {
  for (const item of items) {
    if (!isText(item.label)) {
      throw new Error(`The web extension contribution "${item.id}" needs a label: a string or one string each for "en" and "de".`);
    }
    if (item.icon !== undefined && !isComponent(item.icon)) {
      throw new Error(`The icon of the web extension contribution "${item.id}" must be a component.`);
    }
  }
}

/** Contributions that render something name the component they render. */
function validateComponents(items: readonly { id: string; Component: unknown }[]): void {
  for (const item of items) {
    if (!isComponent(item.Component)) {
      throw new Error(`The web extension contribution "${item.id}" needs a Component to render.`);
    }
  }
}

/** Why a navigation entry cannot be shown, or null when it can. */
function navigationProblem(item: ExtensionNavItem, settingsTargets: ReadonlySet<string>): string | null {
  if (!NAV_PLACEMENTS.has(item.placement)) return "needs a sidebar or user-menu placement";
  if ((item.href === undefined) === (item.settingsTab === undefined)) {
    return "needs either an in-app path or a settings tab";
  }
  if (item.settingsTab !== undefined) {
    return settingsTargets.has(item.settingsTab) ? null : `names the unknown settings tab "${item.settingsTab}"`;
  }
  return APP_PATH.test(item.href) ? null : "needs an in-app path such as \"/example\"";
}

/** Settings tabs have prefixed ids and follow a community tab; entries lead to a path or a known tab. */
function validateNavigation(navigation: readonly ExtensionNavItem[], tabs: readonly ExtensionSettingsTab[]): void {
  for (const tab of tabs) {
    if (!SETTINGS_TAB_ID.test(tab.id)) {
      throw new Error(`The web extension settings tab "${tab.id}" needs an id such as "ext:example" in lowercase letters, digits, dots, underscores and hyphens.`);
    }
    if (tab.after !== undefined && !COMMUNITY_TABS.has(tab.after)) {
      throw new Error(`The web extension settings tab "${tab.id}" follows the unknown community tab "${String(tab.after)}".`);
    }
  }
  const settingsTargets: ReadonlySet<string> = new Set([...COMMUNITY_SETTINGS_TABS, ...tabs.map((tab) => tab.id)]);
  for (const item of navigation) {
    const problem = navigationProblem(item, settingsTargets);
    if (problem !== null) throw new Error(`The web extension navigation entry "${item.id}" ${problem}.`);
  }
}

function validateExtensions(candidate: unknown): readonly WebExtension[] {
  const extensions = requireShape(candidate);
  const navigation = extensions.flatMap((extension) => extension.nav ?? []);
  const tabs = extensions.flatMap((extension) => extension.settingsTabs ?? []);
  const slots = extensions.flatMap((extension) => extension.slots ?? []);
  const overlays = extensions.flatMap((extension) => extension.overlays ?? []);
  requireUniqueIds("web extension", extensions);
  requireUniqueIds("web extension navigation entry", navigation);
  requireUniqueIds("web extension settings tab", tabs);
  requireUniqueIds("web extension slot component", slots);
  requireUniqueIds("web extension overlay", overlays);
  for (const item of [...navigation, ...tabs, ...slots]) {
    if (item.order !== undefined && !Number.isFinite(item.order)) {
      throw new Error(`The web extension contribution "${item.id}" needs a finite order.`);
    }
  }
  validateLabels([...navigation, ...tabs]);
  validateComponents([...tabs, ...slots, ...overlays]);
  validateNavigation(navigation, tabs);
  for (const component of slots) {
    if (!SLOT_NAMES.has(component.slot)) {
      throw new Error(`The web extension slot component "${component.id}" names the unknown slot "${component.slot}".`);
    }
  }
  validateReplacements(extensions.flatMap((extension) => extension.replacements ?? []));
  return extensions;
}

function ordered<T extends { order?: number }>(items: readonly T[]): readonly T[] {
  return [...items].sort((left, right) => (left.order ?? 0) - (right.order ?? 0));
}

const EXTENSIONS = validateExtensions(webExtensions);
const NAVIGATION = ordered(EXTENSIONS.flatMap((extension) => extension.nav ?? []));
const SETTINGS_TABS = ordered(EXTENSIONS.flatMap((extension) => extension.settingsTabs ?? []));
const SLOT_COMPONENTS = ordered(EXTENSIONS.flatMap((extension) => extension.slots ?? []));
const REPLACEMENTS = EXTENSIONS.flatMap((extension) => extension.replacements ?? []);
const OVERLAYS = EXTENSIONS.flatMap((extension) => extension.overlays ?? []);
const LIMIT_HANDLING = EXTENSIONS.filter((extension) => extension.onLimit);
const PAGE_VIEW_REPORTING = EXTENSIONS.filter((extension) => extension.analytics?.pageView);
const CLAIMED_ERRORS: WeakSet<object> = new WeakSet();

/** True when an extension records page views, which the Legal settings then disclose. */
export const reportsPageViews = PAGE_VIEW_REPORTING.length > 0;

let reportedVisibilityFailures: ReadonlySet<string> = new Set();

function reportVisibilityFailure(id: string, failure: unknown): void {
  if (reportedVisibilityFailures.has(id)) return;
  reportedVisibilityFailures = new Set([...reportedVisibilityFailures, id]);
  console.error(`The web extension contribution "${id}" failed its visibility check and stays hidden.`, failure);
}

/** A copy of JSON data that is frozen down to its nested objects and lists. */
function frozenCopy(value: unknown): unknown {
  if (Array.isArray(value)) return Object.freeze(value.map(frozenCopy));
  if (!isObject(value)) return value;
  return Object.freeze(Object.fromEntries(Object.entries(value).map(([key, item]) => [key, frozenCopy(item)])));
}

/** A frozen copy of the `/auth/me` payload, nested values included, or null without an account. */
export function accountView(account: object | null | undefined): ExtensionAccount | null {
  return account ? (frozenCopy(account) as ExtensionAccount) : null;
}

function shownTo(account: object | null): (item: { id: string; visible?: ExtensionVisibility }) => boolean {
  const view = accountView(account);
  return (item) => {
    if (!item.visible) return true;
    try {
      return item.visible(view) === true;
    } catch (failure) {
      reportVisibilityFailure(item.id, failure);
      return false;
    }
  };
}

/**
 * Navigation entries for one placement that the signed-in account may see; an
 * entry that opens an extension tab the account may not see stays hidden too.
 */
export function navItems(placement: ExtensionNavPlacement, account: object | null): readonly ExtensionNavItem[] {
  const shown = shownTo(account);
  const tabShown = (target: string) => {
    const tab = SETTINGS_TABS.find((candidate) => candidate.id === target);
    return tab === undefined || shown(tab);
  };
  return NAVIGATION.filter(
    (item) => item.placement === placement && shown(item) && (item.settingsTab === undefined || tabShown(item.settingsTab)),
  );
}

/** Extension settings tabs that the signed-in account may see. */
export function settingsTabs(account: object | null): readonly ExtensionSettingsTab[] {
  return SETTINGS_TABS.filter(shownTo(account));
}

/** The tabs among `tabs` that the settings dialog lists right after the community tab `tab`. */
export function settingsTabsAfter(
  tab: CommunitySettingsTabId,
  tabs: readonly ExtensionSettingsTab[],
): readonly ExtensionSettingsTab[] {
  return tabs.filter((candidate) => (candidate.after ?? LAST_COMMUNITY_TAB) === tab);
}

/** Components contributed to one slot, in order. */
export function slotComponents(slot: ExtensionSlotName): readonly ExtensionSlotComponent[] {
  return SLOT_COMPONENTS.filter((component) => component.slot === slot);
}

/** The component an extension renders instead of the community default of one slot, if any. */
export function slotReplacement(slot: ExtensionReplaceableSlotName): ExtensionSlotReplacement | undefined {
  return REPLACEMENTS.find((replacement) => replacement.slot === slot);
}

/** Components mounted once in the signed-in workspace. */
export function overlayComponents(): readonly ExtensionOverlay[] {
  return OVERLAYS;
}

/** The text of a label in the interface language, falling back to English. */
export function extensionText(text: ExtensionText, language: string | undefined): string {
  if (typeof text === "string") return text;
  return language === "de" ? text.de : text.en;
}

/** True for the HTTP statuses of limit answers, which the API client offers to `claimLimit`. */
export function isLimitStatus(status: number): boolean {
  return LIMIT_STATUSES.has(status);
}

function limitCode(detail: unknown): string | null {
  if (!isObject(detail)) return null;
  if (typeof detail.code === "string") return detail.code;
  return isObject(detail.detail) && typeof detail.detail.code === "string" ? detail.detail.code : null;
}

function limitOf(error: ApiError): ExtensionLimit {
  const detail = error.detail;
  return Object.freeze({
    status: error.status,
    code: limitCode(detail),
    message: error.message,
    fields: (isObject(detail) && !Array.isArray(detail) ? frozenCopy(detail) : Object.freeze({})) as ExtensionLimit["fields"],
    error,
  });
}

/**
 * Offers a limit answer to each extension in turn; true means one of them
 * claimed it and presents the limit itself. Other statuses are never offered.
 */
export function claimLimit(error: ApiError): boolean {
  if (!isLimitStatus(error.status) || LIMIT_HANDLING.length === 0) return false;
  const limit = limitOf(error);
  const claimed = LIMIT_HANDLING.some((extension) => {
    try {
      return extension.onLimit?.(limit) === true;
    } catch (failure) {
      console.error(`The web extension "${extension.id}" failed while handling a limit answer.`, failure);
      return false;
    }
  });
  if (claimed) CLAIMED_ERRORS.add(error);
  return claimed;
}

/** True when an extension claimed this error, so the component that sent the request skips its own notice. */
export function claimedByExtension(error: unknown): boolean {
  return isObject(error) && CLAIMED_ERRORS.has(error);
}

/** Passes the path of a shown workspace page to every extension that records page views. */
export function reportPageView(path: string): void {
  for (const extension of PAGE_VIEW_REPORTING) {
    try {
      extension.analytics?.pageView?.(path);
    } catch (failure) {
      console.error(`The web extension "${extension.id}" failed to record a page view.`, failure);
    }
  }
}
