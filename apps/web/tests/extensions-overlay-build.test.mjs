import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { constants, cpSync, mkdtempSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const APP_DIRECTORY = fileURLToPath(new URL("../", import.meta.url));
const BUILD_ENVIRONMENT = {
  NEXT_TELEMETRY_DISABLED: "1",
  NEXT_PUBLIC_SIX_API_URL: "",
  NEXT_PUBLIC_APP_URL: "",
  NEXT_PUBLIC_LEGAL_BASE_URL: "/legal",
  NEXT_PUBLIC_TERMS_VERSION: "test-v1",
  NEXT_PUBLIC_PRIVACY_VERSION: "test-v1",
  NEXT_PUBLIC_DPA_VERSION: "test-v1",
  NEXT_PUBLIC_GOOGLE_CLIENT_ID: "",
  SIX_WEB_EXTENSIONS: "./src/extensions/sample/index.ts",
};
const SAMPLE_MARKERS = [
  "Sample destination",
  "Sample menu entry",
  "Sample overlay",
  "Sample settings panel",
  "sample_limit",
  "Sample extension page",
  "Sample artwork",
  "Sample activity",
  "Sample usage panel",
  "Sample tier row",
  "Sample deletion notice",
  "Sample operator console",
  "sample_quota",
  "Request sample access",
  "Sample role",
  "Sample ideas",
  "Sample desktop client",
  "Set up the sample client",
  "Sample setup step",
  "Install the sample capture",
  "Sample browsers connected here",
  "Sample features unlock on the sample tier.",
  "Send me sample updates.",
  "six:sample-draft",
  "The sample meter shows what the sample deployment counts.",
  "The sample deployment refused this request.",
];
const PROJECT_FILES = ["package.json", "package-lock.json"];

function clientChunks(app) {
  const directory = join(app, ".next", "static", "chunks");
  return readdirSync(directory)
    .filter((file) => file.endsWith(".js"))
    .map((file) => readFileSync(join(directory, file), "utf8"))
    .join("\n");
}

test(
  "a production build with the sample overlay installs its packages and serves its page and contributions",
  {
    skip: process.env.SIX_WEB_EXTENSION_BUILD === "1"
      ? false
      : "set SIX_WEB_EXTENSION_BUILD=1 to build the app with the sample overlay",
    timeout: 900_000,
  },
  () => {
    const root = mkdtempSync(join(tmpdir(), "six-web-extension-build-"));
    const app = join(root, "web");
    try {
      cpSync(APP_DIRECTORY, app, {
        recursive: true,
        mode: constants.COPYFILE_FICLONE,
        verbatimSymlinks: true,
        filter: (source) => !/[\\/]\.next([\\/]|$)/.test(source) && !source.endsWith(".tsbuildinfo"),
      });
      execFileSync(process.execPath, ["scripts/apply-web-extension.mjs", "tests/fixtures/web-extension"], {
        cwd: app,
        stdio: "inherit",
      });
      const declared = JSON.parse(readFileSync(join(app, "tests/fixtures/web-extension/extension.json"), "utf8"));
      for (const [name, version] of Object.entries(declared.dependencies)) {
        const installed = JSON.parse(readFileSync(join(app, "node_modules", name, "package.json"), "utf8"));
        assert.equal(installed.version, version, name);
      }
      for (const file of PROJECT_FILES) {
        assert.ok(readFileSync(join(app, file)).equals(readFileSync(join(APP_DIRECTORY, file))), `${file} is unchanged`);
      }
      execFileSync(process.execPath, ["node_modules/next/dist/bin/next", "build"], {
        cwd: app,
        stdio: "inherit",
        env: { ...process.env, ...BUILD_ENVIRONMENT },
      });

      const routes = JSON.parse(readFileSync(join(app, ".next", "app-path-routes-manifest.json"), "utf8"));
      for (const page of ["sample", "sample-operator"]) {
        assert.equal(routes[`/(app)/${page}/page`], `/${page}`, `the overlay page /${page} renders inside the app shell`);
      }
      const client = clientChunks(app);
      for (const marker of SAMPLE_MARKERS) assert.ok(client.includes(marker), marker);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  },
);
