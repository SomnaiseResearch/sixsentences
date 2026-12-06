import { configuredBaseUrl } from "@/lib/deployment-urls";

const LOOPBACK_HOSTNAMES = new Set(["localhost", "127.0.0.1", "[::1]"]);

/** The operator's legal-document location: an origin, or a path such as `/legal` on the app's origin. */
export const publicLegalBaseUrl =
  configuredBaseUrl(process.env.NEXT_PUBLIC_LEGAL_BASE_URL, true);

/** Whether a URL addresses this machine only, where nobody else can open it. */
export function isLoopbackUrl(value: string | null): boolean {
  if (!value) return false;
  try {
    return LOOPBACK_HOSTNAMES.has(new URL(value).hostname);
  } catch {
    return false;
  }
}

/**
 * A local workspace addresses its legal documents on this machine, where
 * nothing serves them: `init-env.sh --local` writes the local origin plus
 * `/legal`, and the preflight refuses a loopback address in TLS mode.
 */
export const legalDocumentsLocalOnly = isLoopbackUrl(publicLegalBaseUrl);

/** Build an operator-configured legal link without inventing local documents. */
export function publicLegalUrl(path: string): string | null {
  if (!publicLegalBaseUrl) return null;
  const relativePath = path.replace(/^\/+/, "");
  return relativePath ? `${publicLegalBaseUrl}/${relativePath}` : publicLegalBaseUrl;
}

/**
 * A legal link for informational navigation: footers, settings and notices.
 * A local workspace omits it. Flows in which the API requires an acceptance
 * keep `publicLegalUrl`, so a required confirmation can still be completed.
 */
export function legalNavigationUrl(path: string): string | null {
  return legalDocumentsLocalOnly ? null : publicLegalUrl(path);
}
