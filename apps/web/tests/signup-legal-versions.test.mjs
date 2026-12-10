import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";

import { createSourceLoader } from "./helpers/source-modules.mjs";

const read = (path) => readFileSync(join(process.cwd(), path), "utf8");

function signupControl(payload) {
  return createSourceLoader({
    overrides: {
      "@tanstack/react-query": { useQuery: () => ({}) },
      "@/lib/api": { API_URL: "https://research.example.org/api" },
    },
    globals: { fetch: async () => ({ ok: true, json: async () => payload }) },
  })("lib/signup-control.ts");
}

test("signup sends the notice versions the API checks", async () => {
  const { fetchSignupStatus } = signupControl({
    enabled: true,
    terms_version: "terms-2027",
    privacy_version: "privacy-2027",
    dpa_version: "agreement-2027",
  });

  assert.deepEqual(await fetchSignupStatus(), {
    enabled: true,
    versions: { terms: "terms-2027", privacy: "privacy-2027", dpa: "agreement-2027" },
  });
});

test("an API that names no versions leaves the build values in charge", async () => {
  const { fetchSignupStatus } = signupControl({ enabled: false });

  assert.deepEqual(await fetchSignupStatus(), { enabled: false, versions: null });
});

test("a version the API could not store is never sent", async () => {
  const { fetchSignupStatus } = signupControl({
    enabled: true,
    terms_version: "t".repeat(33),
    privacy_version: "privacy-2027",
    dpa_version: "agreement-2027",
  });

  assert.equal((await fetchSignupStatus()).versions, null);
});

test("registration prefers the API versions over the build values", () => {
  const register = read("src/app/(auth)/register/page.tsx");

  assert.match(register, /const legalVersions = signup\.versions \?\? SIGNUP_LEGAL_VERSIONS;/);
  assert.match(register, /terms_version: legalVersions\.terms/);
  assert.doesNotMatch(register, /SIGNUP_LEGAL_VERSIONS\.(terms|privacy|dpa)/);
});

test("versions follow the 32 character limit of the API", () => {
  const { signupLegalVersions } = createSourceLoader()("lib/legal.ts");
  const longest = "v".repeat(32);

  assert.deepEqual(
    signupLegalVersions({ terms_version: longest, privacy_version: " p ", dpa_version: "d" }),
    { terms: longest, privacy: "p", dpa: "d" },
  );
  assert.equal(
    signupLegalVersions({ terms_version: `${longest}v`, privacy_version: "p", dpa_version: "d" }),
    null,
  );
  assert.equal(signupLegalVersions({ terms_version: "t", privacy_version: "p" }), null);
});
