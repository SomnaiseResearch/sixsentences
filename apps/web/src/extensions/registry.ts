/**
 * Serves the contributions of the extension module selected at build time.
 *
 * The module is validated once when it loads, so a malformed extension fails
 * the build rather than a page. Extension callbacks run behind guards: a
 * visibility check that throws hides its contribution, and an error handler or
 * page-view reporter that throws is logged and skipped.
 */
import { webExtensions } from "@sixsentences/web-extensions";

import {
  EXTENSION_REPLACEABLE_SLOT_NAMES,
  EXTENSION_SLOT_NAMES,
  type ExtensionAccount,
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
const CONTRIBUTION_LISTS = ["nav", "settingsTabs", "slots", "replacements", "overlays"] as const;

const isObject = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object";

function requireShape(candidate: unknown): readonly WebExtension[] {
  if (!Array.isArray(candidate)) {
    throw new Error("The web extension module must export webExtensions as an array.");
  }
  for (const extension of candidate) {
    if (!isObject(extension)) throw new Error("Every web extension must be an object.");
    for (const list of CONTRIBUTION_LISTS) {
      const items = extension[list];
      if (items !== undefined && !(Array.isArray(items) && items.every(isObject))) {
        throw new Error(`The ${list} of the web extension "${String(extension.id)}" must be a list of objects.`);
      }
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

function validateExtensions(candidate: unknown): readonly WebExtension[] {
  const extensions = requireShape(candidate);
  const navigation = extensions.flatMap((extension) => extension.nav ?? []);
  const tabs = extensions.flatMap((extension) => extension.settingsTabs ?? []);
  const slots = extensions.flatMap((extension) => extension.slots ?? []);
  requireUniqueIds("web extension", extensions);
  requireUniqueIds("web extension navigation entry", navigation);
  requireUniqueIds("web extension settings tab", tabs);
  requireUniqueIds("web extension slot component", slots);
  requireUniqueIds("web extension overlay", extensions.flatMap((extension) => extension.overlays ?? []));
  for (const item of [...navigation, ...tabs, ...slots]) {
    if (item.order !== undefined && !Number.isFinite(item.order)) {
      throw new Error(`The web extension contribution "${item.id}" needs a finite order.`);
    }
  }
  for (const item of navigation) {
    if (!NAV_PLACEMENTS.has(item.placement) || !APP_PATH.test(item.href)) {
      throw new Error(`The web extension navigation entry "${item.id}" needs a sidebar or user-menu placement and an in-app path.`);
    }
  }
  for (const tab of tabs) {
    if (!SETTINGS_TAB_ID.test(tab.id)) {
      throw new Error(`The web extension settings tab "${tab.id}" needs an id such as "ext:example" in lowercase letters, digits, dots, underscores and hyphens.`);
    }
  }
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
const ERROR_HANDLING = EXTENSIONS.filter((extension) => extension.onApiError);
const PAGE_VIEW_REPORTING = EXTENSIONS.filter((extension) => extension.analytics?.pageView);

/** True when an extension records page views, which the Legal settings then disclose. */
export const reportsPageViews = PAGE_VIEW_REPORTING.length > 0;

let reportedVisibilityFailures: ReadonlySet<string> = new Set();

function reportVisibilityFailure(id: string, failure: unknown): void {
  if (reportedVisibilityFailures.has(id)) return;
  reportedVisibilityFailures = new Set([...reportedVisibilityFailures, id]);
  console.error(`The web extension contribution "${id}" failed its visibility check and stays hidden.`, failure);
}

function shownTo(account: object | null): (item: { id: string; visible?: ExtensionVisibility }) => boolean {
  const view = account === null ? null : (Object.freeze({ ...account }) as ExtensionAccount);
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

/** Navigation entries for one placement that the signed-in account may see. */
export function navItems(placement: ExtensionNavPlacement, account: object | null): readonly ExtensionNavItem[] {
  return NAVIGATION.filter((item) => item.placement === placement).filter(shownTo(account));
}

/** Extension settings tabs that the signed-in account may see. */
export function settingsTabs(account: object | null): readonly ExtensionSettingsTab[] {
  return SETTINGS_TABS.filter(shownTo(account));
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

/** Offers an API error to each extension in turn; true means one of them presented it. */
export function handleApiError(error: ApiError): boolean {
  return ERROR_HANDLING.some((extension) => {
    try {
      return extension.onApiError?.(error) === true;
    } catch (failure) {
      console.error(`The web extension "${extension.id}" failed while handling an API error.`, failure);
      return false;
    }
  });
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
