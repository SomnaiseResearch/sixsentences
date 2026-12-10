import type { SettingsTab } from "@/components/settings/settings-dialog";

/**
 * Opens the settings dialog of the signed-in workspace at `tab`, a community
 * tab or an extension tab, as the entries of the user menu do.
 */
export function openSettings(tab: SettingsTab = "account"): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent("six:open-settings", { detail: { tab } }));
}

/** Closes the settings dialog, for example before an extension tab opens a page. */
export function closeSettings(): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent("six:close-settings"));
}
