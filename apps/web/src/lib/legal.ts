/** The API stores a version in at most 32 printable characters. */
const MAX_LEGAL_VERSION_LENGTH = 32;

function normalizedLegalVersion(value: unknown): string | null {
  const version = typeof value === "string" ? value.trim() : "";
  return version
    && version.length <= MAX_LEGAL_VERSION_LENGTH
    && !/[\u0000-\u001f\u007f]/.test(version)
    ? version
    : null;
}

export interface SignupLegalVersions {
  terms: string;
  privacy: string;
  dpa: string;
}

/**
 * Legal versions are deployment-owned public configuration. Registration
 * fails closed when an operator has not supplied the complete set.
 */
export const SIGNUP_LEGAL_VERSIONS: SignupLegalVersions | null = (() => {
  const terms = normalizedLegalVersion(process.env.NEXT_PUBLIC_TERMS_VERSION);
  const privacy = normalizedLegalVersion(process.env.NEXT_PUBLIC_PRIVACY_VERSION);
  const dpa = normalizedLegalVersion(process.env.NEXT_PUBLIC_DPA_VERSION);
  return terms && privacy && dpa ? { terms, privacy, dpa } : null;
})();

/**
 * The versions an API names in `GET /auth/signup-status`, the ones it checks at
 * signup. An API without them, or with any unusable one, yields null, and the
 * build values apply.
 */
export function signupLegalVersions(payload: unknown): SignupLegalVersions | null {
  if (!payload || typeof payload !== "object") return null;
  const record = payload as Record<string, unknown>;
  const terms = normalizedLegalVersion(record.terms_version);
  const privacy = normalizedLegalVersion(record.privacy_version);
  const dpa = normalizedLegalVersion(record.dpa_version);
  return terms && privacy && dpa ? { terms, privacy, dpa } : null;
}

export interface SignupLegalAcceptance {
  age_requirement_confirmed: boolean;
  terms_accepted: boolean;
  terms_version: string;
  privacy_acknowledged: boolean;
  privacy_version: string;
  dpa_accepted: boolean;
  dpa_version: string;
  /** Compatibility-only. The public client never opts users into operator marketing. */
  marketing_consent: boolean;
}
