"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { closeSettings, openSettings } from "@/extensions/actions";
import type { ExtensionReplacementProps } from "@/extensions/types";
import { apiRequest } from "@/lib/api";

import { useSampleLog } from "./log";

/** Marks one contribution so end-to-end checks can find it in its slot. */
function Marker({ name, children }: { name: string; children: string }) {
  return <span data-sample={name}>{children}</span>;
}

/** A sidebar footer entry that opens the sample usage tab, like a meter would. */
export function SampleFooter() {
  return (
    <button
      type="button"
      onClick={() => openSettings("ext:sample-usage")}
      className="block w-full px-2 pb-1 text-left text-[0.6875rem] text-muted-foreground"
    >
      <Marker name="sidebar-footer">Sample footer note</Marker>
    </button>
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

/** One row of the workspace facts in the Account tab, as a term and its description. */
export function SampleWorkspaceRow() {
  return (
    <div>
      <dt className="text-muted-foreground">Sample tier</dt>
      <dd>
        <Marker name="account-workspace">Sample tier row</Marker>
      </dd>
    </div>
  );
}

export function SampleDeletionNotice() {
  return (
    <p className="text-[0.75rem] leading-relaxed text-muted-foreground">
      <Marker name="account-deletion">Sample deletion notice</Marker>
    </p>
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

/** A settings tab listed after AI behavior; it closes the dialog before it opens the sample page. */
export function SampleUsage() {
  const router = useRouter();

  return (
    <div className="mx-auto max-w-3xl space-y-3 text-sm">
      <Marker name="settings-usage-tab">Sample usage panel</Marker>
      <button
        type="button"
        className="block underline underline-offset-4"
        onClick={() => {
          closeSettings();
          router.push("/sample");
        }}
      >
        Open the sample page
      </button>
    </div>
  );
}

/** Lists what the sample extension observed and offers its usage tab, like a limit dialog would. */
export function SampleOverlay() {
  const { claimedLimits, pageViews } = useSampleLog();
  return (
    <aside
      data-sample="overlay"
      className="fixed bottom-4 left-1/2 z-50 -translate-x-1/2 rounded-xl border border-border bg-card px-4 py-2 text-xs shadow-sm"
    >
      <p>Sample overlay</p>
      <p data-sample="claimed-limits">{claimedLimits.join(" | ") || "none"}</p>
      <p data-sample="page-views">{pageViews.join(" ")}</p>
      {claimedLimits.length > 0 ? (
        <button
          type="button"
          className="underline underline-offset-4"
          onClick={() => openSettings("ext:sample-usage")}
        >
          Review the sample usage
        </button>
      ) : null}
    </aside>
  );
}
