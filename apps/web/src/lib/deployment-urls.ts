/**
 * Build-time addresses of the deployment this client talks to.
 *
 * An empty value means the origin that served the page: the community proxy
 * serves the API at `/api` on that origin, so one image works on any domain.
 * Explicit values override that default and are compiled into browser code.
 */

/** API path of the community proxy on the app's own origin. */
export const SAME_ORIGIN_API_PATH = "/api";

/** The local API that `npm run dev` reaches when no address is configured. */
export const DEVELOPMENT_API_URL = "http://127.0.0.1:8000";

const SAME_ORIGIN_PATH = /^\/[\w.~-][\w.~/-]*$/;

/**
 * A configured base without a trailing slash: an absolute, credential-free
 * HTTP(S) URL or, with `allowPath`, a path on the page's own origin. Anything
 * else counts as not configured.
 */
export function configuredBaseUrl(
  value: string | undefined,
  allowPath = false,
): string | null {
  const candidate = value?.trim() ?? "";
  if (allowPath && SAME_ORIGIN_PATH.test(candidate)) {
    return candidate.replace(/\/+$/, "");
  }
  try {
    const url = new URL(candidate);
    if (!["http:", "https:"].includes(url.protocol)) return null;
    if (url.username || url.password || url.search || url.hash) return null;
    return `${url.origin}${url.pathname.replace(/\/+$/, "")}`;
  } catch {
    return null;
  }
}

/** The configured API base, else `/api` on the page's origin, else the local API under `next dev`. */
export function apiBaseUrl(
  configured: string | undefined,
  nodeEnv: string | undefined,
): string {
  return configuredBaseUrl(configured, true)
    ?? (nodeEnv === "development" ? DEVELOPMENT_API_URL : SAME_ORIGIN_API_PATH);
}

/** Resolve a configured base against the page's origin, as the browser does for requests. */
export function absoluteBaseUrl(base: string, pageOrigin: string): string {
  const url = new URL(base, pageOrigin);
  return `${url.origin}${url.pathname.replace(/\/+$/, "")}`;
}
