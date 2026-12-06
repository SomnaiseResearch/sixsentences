import type { WebExtension } from "@/extensions/types";

/** The community build ships no extensions; a deployment selects its own module with SIX_WEB_EXTENSIONS. */
export const webExtensions: readonly WebExtension[] = [];
