/**
 * Sample web extension used by the community tests. A build selects it with
 * SIX_WEB_EXTENSIONS=./src/extensions/sample/index.ts after the overlay in
 * tests/fixtures/web-extension has been added to the app.
 */
import { FlaskConical, Gauge, ShieldCheck } from "lucide-react";

import type { ExtensionLimit, WebExtension } from "@/extensions/types";

import { isSampleOperator } from "./account";
import {
  requestSampleFeature,
  SampleAccountSection,
  SampleActivity,
  SampleArtwork,
  SampleBroken,
  SampleCaptureDescription,
  SampleCaptureInstall,
  SampleDeletionNotice,
  SampleDesktopActions,
  SampleDesktopDialogHeader,
  SampleDesktopEntry,
  SampleDesktopIntro,
  SampleDesktopSetup,
  SampleDesktopStart,
  SampleFeedback,
  SampleFooter,
  SampleHeader,
  SampleLegal,
  SampleOverlay,
  SampleReacceptanceLinks,
  SampleRights,
  SampleRole,
  SampleSettings,
  SampleSignupHelp,
  SampleSubtitle,
  SampleUsage,
  SampleWorkspaceRow,
  useSampleLocks,
} from "./components";
import { recordSample } from "./log";

const SAMPLE_LIMIT_CODES: ReadonlySet<string> = new Set(["sample_limit", "sample_quota"]);

/** Claims the sample limit codes at any limit status and records them with the hint the API sent. */
function claimSampleLimit(limit: ExtensionLimit): boolean {
  if (limit.code === null || !SAMPLE_LIMIT_CODES.has(limit.code)) return false;
  const hint = typeof limit.fields.hint === "string" ? ` ${limit.fields.hint}` : "";
  recordSample((log) => ({ ...log, claimedLimits: [...log.claimedLimits, `${limit.status} ${limit.code}${hint}`] }));
  return true;
}

export const webExtensions: readonly WebExtension[] = [
  {
    id: "sample",
    nav: [
      {
        id: "sample-destination",
        label: { en: "Sample destination", de: "Beispielziel" },
        href: "/sample",
        placement: "sidebar",
        icon: FlaskConical,
        visible: (account) => account?.role === "owner",
      },
      {
        id: "sample-operator-entry",
        label: { en: "Sample operator console", de: "Beispiel-Betreiberkonsole" },
        href: "/sample-operator",
        placement: "sidebar",
        icon: ShieldCheck,
        visible: isSampleOperator,
      },
      {
        id: "sample-usage-entry",
        label: { en: "Sample usage", de: "Beispielnutzung" },
        settingsTab: "ext:sample-usage",
        placement: "user-menu",
        icon: Gauge,
        order: -1,
      },
      { id: "sample-menu-entry", label: "Sample menu entry", href: "/sample", placement: "user-menu" },
    ],
    settingsTabs: [
      { id: "ext:sample", label: "Sample settings", icon: FlaskConical, Component: SampleSettings },
      {
        id: "ext:sample-usage",
        label: { en: "Sample usage", de: "Beispielnutzung" },
        icon: Gauge,
        after: "assistant",
        Component: SampleUsage,
      },
    ],
    slots: [
      { id: "sample-broken", slot: "sidebar-footer", order: -1, Component: SampleBroken },
      { id: "sample-footer", slot: "sidebar-footer", Component: SampleFooter },
      { id: "sample-subtitle", slot: "user-menu-subtitle", Component: SampleSubtitle },
      { id: "sample-header", slot: "header-end", Component: SampleHeader },
      { id: "sample-account", slot: "account-settings", Component: SampleAccountSection },
      { id: "sample-workspace-row", slot: "account-workspace", Component: SampleWorkspaceRow },
      { id: "sample-deletion-notice", slot: "account-deletion", Component: SampleDeletionNotice },
      { id: "sample-rights", slot: "account-rights", Component: SampleRights },
      { id: "sample-legal", slot: "legal-documents", Component: SampleLegal },
      { id: "sample-reacceptance", slot: "reacceptance-links", Component: SampleReacceptanceLinks },
      { id: "sample-desktop-entry", slot: "desktop-client-entry", Component: SampleDesktopEntry },
      { id: "sample-desktop-actions", slot: "desktop-client-actions", Component: SampleDesktopActions },
      { id: "sample-desktop-setup", slot: "desktop-client-setup", Component: SampleDesktopSetup },
      { id: "sample-desktop-start", slot: "desktop-client-start", Component: SampleDesktopStart },
      { id: "sample-capture-install", slot: "capture-install", Component: SampleCaptureInstall },
    ],
    replacements: [
      { id: "sample-artwork", slot: "auth-artwork", Component: SampleArtwork },
      { id: "sample-activity", slot: "agent-activity", Component: SampleActivity },
      { id: "sample-signup-help", slot: "login-signup-closed", Component: SampleSignupHelp },
      { id: "sample-role", slot: "user-menu-role", Component: SampleRole },
      { id: "sample-feedback", slot: "user-menu-feedback", Component: SampleFeedback },
      { id: "sample-desktop-intro", slot: "desktop-client-intro", Component: SampleDesktopIntro },
      { id: "sample-desktop-dialog-header", slot: "desktop-client-dialog-header", Component: SampleDesktopDialogHeader },
      { id: "sample-capture-description", slot: "capture-install-description", Component: SampleCaptureDescription },
    ],
    overlays: [{ id: "sample-overlay", Component: SampleOverlay }],
    onLimit: claimSampleLimit,
    analytics: {
      pageView: (path) => recordSample((log) => ({ ...log, pageViews: [...log.pageViews, path] })),
    },
    features: { useLocks: useSampleLocks, request: requestSampleFeature },
    registrationFields: [
      {
        id: "sample-updates",
        name: "sample_updates",
        label: { en: "Send me sample updates.", de: "Schickt mir Beispielneuigkeiten." },
      },
    ],
    signOutStorage: { session: ["six:sample:"], local: ["six:sample-draft"] },
    modelPicker: { showLockedModels: true },
    tourSteps: [
      {
        id: "sample-tour-step",
        after: "figures-gallery",
        target: "sample-meter",
        route: "figures",
        chapter: { en: "Sample", de: "Beispiel" },
        title: { en: "The sample meter", de: "Der Beispielzähler" },
        body: { en: "The sample meter shows what the sample deployment counts.", de: "Der Beispielzähler zeigt, was die Beispielinstanz zählt." },
        features: [{ en: "One sample feature", de: "Eine Beispielfunktion" }],
        hint: "Sample hint.",
        placement: "right",
        padding: 8,
        desktopOnly: true,
      },
    ],
    errorMessages: {
      sample_refused: "The sample deployment refused this request.",
    },
  },
];
