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
];

function clientChunks(app) {
  const directory = join(app, ".next", "static", "chunks");
  return readdirSync(directory)
    .filter((file) => file.endsWith(".js"))
    .map((file) => readFileSync(join(directory, file), "utf8"))
    .join("\n");
}

test(
  "a production build with the sample overlay serves its page and contributions",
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
      execFileSync(process.execPath, ["node_modules/next/dist/bin/next", "build"], {
        cwd: app,
        stdio: "inherit",
        env: { ...process.env, ...BUILD_ENVIRONMENT },
      });

      const routes = Object.values(
        JSON.parse(readFileSync(join(app, ".next", "app-path-routes-manifest.json"), "utf8")),
      );
      assert.ok(routes.includes("/sample"), "the overlay page is routed");
      const client = clientChunks(app);
      for (const marker of SAMPLE_MARKERS) assert.ok(client.includes(marker), marker);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  },
);
