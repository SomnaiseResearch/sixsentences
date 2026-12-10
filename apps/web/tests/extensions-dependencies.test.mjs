import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import {
  chmodSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  extensionDependencies,
  installExtensionDependencies,
} from "../scripts/web-extension-dependencies.mjs";

const SCRIPT = fileURLToPath(new URL("../scripts/apply-web-extension.mjs", import.meta.url));
const PACKAGE_JSON = `${JSON.stringify({ name: "app", private: true, dependencies: { react: "19.3.0" } }, null, 2)}\n`;
const PACKAGE_LOCK = `${JSON.stringify({
  name: "app",
  lockfileVersion: 3,
  packages: {
    "": { name: "app", dependencies: { react: "19.3.0" } },
    "node_modules/react": { version: "19.3.0" },
    "node_modules/@scope/present": { version: "1.0.0" },
    "node_modules/react/node_modules/nested-only": { version: "1.0.0" },
  },
}, null, 2)}\n`;
const NPM_ARGUMENTS = ["install", "--no-save", "--no-audit", "--no-fund", "--ignore-scripts", "--include=dev"];

/** Creates `files` (path to content) below `directory`. */
function writeTree(directory, files) {
  for (const [path, content] of Object.entries(files)) {
    mkdirSync(join(directory, path, ".."), { recursive: true });
    writeFileSync(join(directory, path), content);
  }
}

/** Runs `check` with a fresh app (package.json and lockfile only) and an overlay holding `files`. */
function withProject(files, check) {
  const root = mkdtempSync(join(tmpdir(), "six-web-extension-dependencies-"));
  try {
    const app = join(root, "app");
    const overlay = join(root, "overlay");
    writeTree(app, { "package.json": PACKAGE_JSON, "package-lock.json": PACKAGE_LOCK });
    writeTree(overlay, files);
    return check({ root, app, overlay });
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

const manifest = (value) => ({ "extension.json": typeof value === "string" ? value : JSON.stringify(value) });

/** An npm stand-in that installs each name@version it is given, optionally doing more. */
function fakeNpm(calls, { version = (requested) => requested, also = () => {} } = {}) {
  return (args, cwd) => {
    calls.push({ args, cwd });
    for (const spec of args.filter((arg) => !arg.startsWith("-") && arg !== "install")) {
      const at = spec.lastIndexOf("@");
      const name = spec.slice(0, at);
      writeTree(cwd, {
        [`node_modules/${name}/package.json`]: JSON.stringify({ name, version: version(spec.slice(at + 1)) }),
      });
    }
    also(cwd);
  };
}

test("an overlay without extension.json declares nothing and never runs npm", () => {
  withProject({ "src/extensions/added/index.ts": "added" }, ({ app, overlay }) => {
    assert.deepEqual(extensionDependencies(overlay, app), []);
    const calls = [];
    assert.deepEqual(installExtensionDependencies(app, [], fakeNpm(calls)), []);
    assert.deepEqual(calls, []);
  });
});

test("extension.json declares registry packages with exact versions, in its own order", () => {
  const dependencies = { "example-chart": "1.2.3", "@example/player": "0.17.15-beta.1+build.7", "react-extra": "10.0.0" };
  withProject(manifest({ dependencies }), ({ app, overlay }) => {
    assert.deepEqual(extensionDependencies(overlay, app), [
      { name: "example-chart", version: "1.2.3" },
      { name: "@example/player", version: "0.17.15-beta.1+build.7" },
      { name: "react-extra", version: "10.0.0" },
    ]);
  });
  withProject(manifest({}), ({ app, overlay }) => assert.deepEqual(extensionDependencies(overlay, app), []));
  withProject(
    manifest({ dependencies: { "nested-only": "2.0.0" } }),
    ({ app, overlay }) => assert.deepEqual(extensionDependencies(overlay, app), [{ name: "nested-only", version: "2.0.0" }]),
  );
});

test("extension.json refuses ranges, tags, URLs, odd names, unknown fields and malformed JSON", () => {
  const refuse = (value, message) =>
    withProject(manifest(value), ({ app, overlay }) => assert.throws(() => extensionDependencies(overlay, app), message));
  const exact = /needs registry package names with exact versions such as "1\.2\.3"/;

  for (const version of ["^1.2.3", "~1.2.3", "1.2", "1.2.x", ">=1.0.0", "1.2.3 || 2.0.0", "latest", "v1.2.3", "01.2.3", ""]) {
    refuse({ dependencies: { example: version } }, exact);
  }
  for (const version of ["git+https://example.org/example.git", "file:../example", "npm:other@1.0.0", "https://example.org/x.tgz"]) {
    refuse({ dependencies: { example: version } }, exact);
  }
  refuse({ dependencies: { example: 1 } }, /but it holds: example: 1$/);
  for (const name of ["Example", "../example", "@scope/", "@/example", "_example", ".example", "example name", "a".repeat(215)]) {
    refuse({ dependencies: { [name]: "1.0.0" } }, exact);
  }
  refuse({ dependencies: { example: "1.0.0" }, devDependencies: {}, scripts: {} }, /may only hold "dependencies", but it holds: devDependencies, scripts$/);
  refuse({ dependencies: ["example@1.0.0"] }, /must map package names to exact versions/);
  refuse([], /must be a JSON object/);
  refuse("{ dependencies: }", /is not valid JSON/);
});

test("extension.json must be a regular file, never a link or a directory", () => {
  withProject({ "elsewhere.json": JSON.stringify({ dependencies: {} }) }, ({ root, app, overlay }) => {
    symlinkSync(join(root, "overlay", "elsewhere.json"), join(overlay, "extension.json"));
    assert.throws(() => extensionDependencies(overlay, app), /extension\.json must be a regular file/);
  });
  withProject({ "extension.json/inner.json": "{}" }, ({ app, overlay }) => {
    assert.throws(() => extensionDependencies(overlay, app), /extension\.json must be a regular file/);
  });
});

test("extension.json may only add packages the app does not install yet", () => {
  withProject(manifest({ dependencies: { react: "18.3.1", "@scope/present": "1.0.0", added: "1.0.0" } }), ({ app, overlay }) => {
    assert.throws(
      () => extensionDependencies(overlay, app),
      /may only add npm packages, but the app already installs: react, @scope\/present$/,
    );
  });
});

test("the declared packages are installed without touching package.json or package-lock.json", () => {
  withProject({}, ({ app }) => {
    const calls = [];
    const dependencies = [
      { name: "example-chart", version: "1.2.3" },
      { name: "@example/player", version: "0.17.15" },
    ];

    assert.deepEqual(installExtensionDependencies(app, dependencies, fakeNpm(calls)), [
      "example-chart@1.2.3",
      "@example/player@0.17.15",
    ]);
    assert.deepEqual(calls, [{ args: [...NPM_ARGUMENTS, "example-chart@1.2.3", "@example/player@0.17.15"], cwd: app }]);
    assert.equal(readFileSync(join(app, "package.json"), "utf8"), PACKAGE_JSON);
    assert.equal(readFileSync(join(app, "package-lock.json"), "utf8"), PACKAGE_LOCK);
  });
});

test("an install that changes the community package files fails and puts them back", () => {
  withProject({}, ({ app }) => {
    const rewriteLock = (cwd) => writeFileSync(join(cwd, "package-lock.json"), "{}\n");
    assert.throws(
      () => installExtensionDependencies(app, [{ name: "example", version: "1.0.0" }], fakeNpm([], { also: rewriteLock })),
      /changed package-lock\.json, which were put back/,
    );
    assert.equal(readFileSync(join(app, "package-lock.json"), "utf8"), PACKAGE_LOCK);
    assert.equal(readFileSync(join(app, "package.json"), "utf8"), PACKAGE_JSON);
  });
});

test("a package npm did not install at the declared version fails the run", () => {
  withProject({}, ({ app }) => {
    assert.throws(
      () => installExtensionDependencies(app, [{ name: "example", version: "1.0.0" }], fakeNpm([], { version: () => "1.0.1" })),
      /npm did not install the web extension dependencies: example@1\.0\.0$/,
    );
  });
});

/** Runs the overlay script with an npm stand-in first on the PATH that logs its calls to npm.log. */
function runScript(root, overlay, app) {
  const bin = join(root, "bin");
  writeTree(bin, {
    npm: [
      "#!/usr/bin/env node",
      'const { appendFileSync, mkdirSync, writeFileSync } = require("node:fs");',
      'appendFileSync(process.env.SIX_TEST_NPM_LOG, JSON.stringify({ args: process.argv.slice(2), cwd: process.cwd() }) + "\\n");',
      'for (const spec of process.argv.slice(2).filter((arg) => !arg.startsWith("-") && arg !== "install")) {',
      '  const at = spec.lastIndexOf("@");',
      '  mkdirSync(`node_modules/${spec.slice(0, at)}`, { recursive: true });',
      '  writeFileSync(`node_modules/${spec.slice(0, at)}/package.json`, JSON.stringify({ version: spec.slice(at + 1) }));',
      "}",
    ].join("\n"),
  });
  chmodSync(join(bin, "npm"), 0o755);
  const log = join(root, "npm.log");
  const result = spawnSync(process.execPath, [SCRIPT, overlay, app], {
    encoding: "utf8",
    env: { ...process.env, PATH: `${bin}${delimiter}${process.env.PATH}`, SIX_TEST_NPM_LOG: log },
  });
  const calls = existsSync(log) ? readFileSync(log, "utf8").trim().split("\n").map((line) => JSON.parse(line)) : [];
  return { ...result, calls };
}

test(
  "the overlay script checks the manifest first, copies the files without it, then installs the packages",
  { skip: process.platform === "win32" ? "the npm stand-in is a POSIX executable" : false },
  () => {
    withProject(
      { ...manifest({ dependencies: { "example-chart": "1.2.3" } }), "src/extensions/added/index.ts": "added" },
      ({ root, app, overlay }) => {
        const first = runScript(root, overlay, app);
        assert.equal(first.status, 0, first.stderr);
        assert.match(first.stdout, /Added 1 web extension overlay files:\n {2}src\/extensions\/added\/index\.ts\n/);
        assert.match(first.stdout, /Installed 1 npm packages the web extension declares:\n {2}example-chart@1\.2\.3\n/);
        assert.deepEqual(first.calls, [{ args: [...NPM_ARGUMENTS, "example-chart@1.2.3"], cwd: realpathSync(app) }]);
        assert.equal(readFileSync(join(app, "src/extensions/added/index.ts"), "utf8"), "added");
        assert.equal(existsSync(join(app, "extension.json")), false, "the manifest is not copied");
        assert.equal(readFileSync(join(app, "package-lock.json"), "utf8"), PACKAGE_LOCK);

        const second = runScript(root, overlay, app);
        assert.equal(second.status, 0, second.stderr);
        assert.match(second.stdout, /^No web extension overlay files to add\.\n/);
      },
    );

    withProject(
      { ...manifest({ dependencies: { "example-chart": "^1.2.3" } }), "src/extensions/added/index.ts": "added" },
      ({ root, app, overlay }) => {
        const refused = runScript(root, overlay, app);
        assert.equal(refused.status, 1);
        assert.match(refused.stderr, /needs registry package names with exact versions/);
        assert.equal(existsSync(join(app, "src/extensions/added/index.ts")), false, "nothing is copied");
        assert.deepEqual(refused.calls, []);
      },
    );
  },
);
