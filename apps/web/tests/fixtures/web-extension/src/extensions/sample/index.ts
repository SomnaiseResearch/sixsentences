/**
 * Sample web extension used by the community tests. A build selects it with
 * SIX_WEB_EXTENSIONS=./src/extensions/sample/index.ts after the overlay in
 * tests/fixtures/web-extension has been added to the app.
 */
import { FlaskConical } from "lucide-react";

import type { WebExtension } from "@/extensions/types";

import {
  SampleAccountSection,
  SampleActivity,
  SampleArtwork,
  SampleBroken,
  SampleFooter,
  SampleHeader,
  SampleLegal,
  SampleOverlay,
  SampleReacceptanceLinks,
  SampleRights,
  SampleSettings,
  SampleSubtitle,
} from "./components";
import { recordSample } from "./log";

function errorCode(detail: unknown): string | null {
  if (detail === null || typeof detail !== "object" || !("code" in detail)) return null;
  return typeof detail.code === "string" ? detail.code : null;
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
      { id: "sample-menu-entry", label: "Sample menu entry", href: "/sample", placement: "user-menu" },
    ],
    settingsTabs: [
      { id: "ext:sample", label: "Sample settings", icon: FlaskConical, Component: SampleSettings },
    ],
    slots: [
      { id: "sample-broken", slot: "sidebar-footer", order: -1, Component: SampleBroken },
      { id: "sample-footer", slot: "sidebar-footer", Component: SampleFooter },
      { id: "sample-subtitle", slot: "user-menu-subtitle", Component: SampleSubtitle },
      { id: "sample-header", slot: "header-end", Component: SampleHeader },
      { id: "sample-account", slot: "account-settings", Component: SampleAccountSection },
      { id: "sample-rights", slot: "account-rights", Component: SampleRights },
      { id: "sample-legal", slot: "legal-documents", Component: SampleLegal },
      { id: "sample-reacceptance", slot: "reacceptance-links", Component: SampleReacceptanceLinks },
    ],
    replacements: [
      { id: "sample-artwork", slot: "auth-artwork", Component: SampleArtwork },
      { id: "sample-activity", slot: "agent-activity", Component: SampleActivity },
    ],
    overlays: [{ id: "sample-overlay", Component: SampleOverlay }],
    onApiError: (error) => {
      const code = errorCode(error.detail);
      if (code !== "sample_limit") return false;
      recordSample((log) => ({ ...log, handledErrors: [...log.handledErrors, code] }));
      return true;
    },
    analytics: {
      pageView: (path) => recordSample((log) => ({ ...log, pageViews: [...log.pageViews, path] })),
    },
  },
];
