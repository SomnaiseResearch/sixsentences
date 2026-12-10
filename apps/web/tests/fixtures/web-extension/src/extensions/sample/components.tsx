"use client";

import { useState } from "react";

import type { ExtensionReplacementProps } from "@/extensions/types";
import { apiRequest } from "@/lib/api";

import { useSampleLog } from "./log";

/** Marks one contribution so end-to-end checks can find it in its slot. */
function Marker({ name, children }: { name: string; children: string }) {
  return <span data-sample={name}>{children}</span>;
}

export function SampleFooter() {
  return (
    <p className="px-2 pb-1 text-[0.6875rem] text-muted-foreground">
      <Marker name="sidebar-footer">Sample footer note</Marker>
    </p>
  );
}

/** Fails on every render to prove that one broken contribution leaves the shell intact. */
export function SampleBroken(): never {
  throw new Error("The sample extension failed on purpose.");
}

export function SampleSubtitle() {
  return <Marker name="user-menu-subtitle"> · sample subtitle</Marker>;
}

export function SampleHeader() {
  return <Marker name="header-end">Sample header</Marker>;
}

export function SampleAccountSection() {
  return (
    <section className="rounded-2xl border border-border p-4 text-sm">
      <Marker name="account-settings">Sample account section</Marker>
    </section>
  );
}

export function SampleRights() {
  return (
    <section className="rounded-2xl border border-border p-4 text-sm">
      <Marker name="account-rights">Sample account rights</Marker>
    </section>
  );
}

export function SampleReacceptanceLinks() {
  return (
    <p className="mt-2 text-xs text-muted-foreground">
      <Marker name="reacceptance-links">Sample reacceptance link</Marker>
    </p>
  );
}

/** Takes the place of the community artwork on the authentication pages. */
export function SampleArtwork({ className }: ExtensionReplacementProps) {
  return (
    <div className={className}>
      <p className="p-10 pt-24 text-sm text-ivory">
        <Marker name="auth-artwork">Sample artwork</Marker>
      </p>
    </div>
  );
}

/** Takes the place of the community indicator while an agent works. */
export function SampleActivity({ className }: ExtensionReplacementProps) {
  return (
    <span className={className}>
      <Marker name="agent-activity">Sample activity</Marker>
    </span>
  );
}

export function SampleLegal() {
  return (
    <section className="rounded-2xl border border-border p-4 text-sm">
      <Marker name="legal-documents">Sample legal section</Marker>
    </section>
  );
}

/** Calls the API from a contribution module, which the API client itself imports through the registry. */
export function SampleSettings() {
  const [status, setStatus] = useState("");

  function checkStatus() {
    apiRequest<{ status: string }>("/sample/status")
      .then((result) => setStatus(result.status))
      .catch(() => setStatus("unavailable"));
  }

  return (
    <div className="mx-auto max-w-3xl space-y-3 text-sm">
      <Marker name="settings-tab">Sample settings panel</Marker>
      <button type="button" className="block underline underline-offset-4" onClick={checkStatus}>
        Check the sample status
      </button>
      <p data-sample="status">{status}</p>
    </div>
  );
}

export function SampleOverlay() {
  const { handledErrors, pageViews } = useSampleLog();
  return (
    <aside
      data-sample="overlay"
      className="fixed bottom-4 left-1/2 z-50 -translate-x-1/2 rounded-xl border border-border bg-card px-4 py-2 text-xs shadow-sm"
    >
      <p>Sample overlay</p>
      <p data-sample="handled-errors">{handledErrors.join(" ") || "none"}</p>
      <p data-sample="page-views">{pageViews.join(" ")}</p>
    </aside>
  );
}
