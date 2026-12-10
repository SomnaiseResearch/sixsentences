/**
 * Reads and installs the npm packages a web extension overlay declares.
 *
 * The overlay's root may hold extension.json, which names registry packages
 * with exact versions:
 *
 *   { "dependencies": { "example-package": "1.2.3" } }
 *
 * Ranges, tags, URLs, unknown fields and packages the app already installs are
 * refused, so an overlay adds packages without changing the community ones. The
 * packages are installed with `npm install --no-save`, which leaves package.json
 * and package-lock.json as they are; a run that changes either fails and puts
 * them back. Install scripts of the added packages do not run.
 */
import { execFileSync } from "node:child_process";
import { lstatSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

export const EXTENSION_MANIFEST = "extension.json";

const PACKAGE_NAME = /^(?:@[a-z0-9][a-z0-9._-]*\/)?[a-z0-9][a-z0-9._-]*$/;
const PACKAGE_NAME_LIMIT = 214;
const EXACT_VERSION =
  /^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$/;
const TOP_LEVEL_PACKAGE = /^node_modules\/((?:@[^/]+\/)?[^/]+)$/;
const PROJECT_FILES = ["package.json", "package-lock.json"];
const NPM_INSTALL = ["install", "--no-save", "--no-audit", "--no-fund", "--ignore-scripts", "--include=dev"];

const isRecord = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const spec = ({ name, version }) => `${name}@${version}`;

function manifestDependencies(overlayDirectory) {
  let manifest;
  try {
    manifest = JSON.parse(readFileSync(join(overlayDirectory, EXTENSION_MANIFEST), "utf8"));
  } catch (error) {
    throw new Error(`The web extension manifest ${EXTENSION_MANIFEST} is not valid JSON: ${error.message}`);
  }
  if (!isRecord(manifest)) throw new Error(`The web extension manifest ${EXTENSION_MANIFEST} must be a JSON object.`);
  const unknown = Object.keys(manifest).filter((key) => key !== "dependencies");
  if (unknown.length > 0) {
    throw new Error(`The web extension manifest ${EXTENSION_MANIFEST} may only hold "dependencies", but it holds: ${unknown.join(", ")}`);
  }
  const dependencies = manifest.dependencies ?? {};
  if (!isRecord(dependencies)) {
    throw new Error(`The dependencies in ${EXTENSION_MANIFEST} must map package names to exact versions.`);
  }
  return Object.entries(dependencies).map(([name, version]) => ({ name, version }));
}

function wellFormed({ name, version }) {
  return name.length <= PACKAGE_NAME_LIMIT
    && PACKAGE_NAME.test(name)
    && typeof version === "string"
    && EXACT_VERSION.test(version);
}

/** The names the app's lockfile installs directly below node_modules. */
function appPackages(appDirectory) {
  const lock = JSON.parse(readFileSync(join(appDirectory, "package-lock.json"), "utf8"));
  return new Set(
    Object.keys(lock.packages ?? {}).flatMap((path) => TOP_LEVEL_PACKAGE.exec(path)?.slice(1) ?? []),
  );
}

/** True when the overlay holds a manifest; anything but a regular file there throws. */
function hasManifest(overlayDirectory) {
  try {
    if (lstatSync(join(overlayDirectory, EXTENSION_MANIFEST)).isFile()) return true;
  } catch (error) {
    if (error.code === "ENOENT") return false;
    throw error;
  }
  throw new Error(`The web extension manifest ${EXTENSION_MANIFEST} must be a regular file.`);
}

/**
 * The packages the overlay's extension.json declares, as { name, version } in
 * manifest order, or none without a manifest. A malformed manifest throws.
 */
export function extensionDependencies(overlayDirectory, appDirectory) {
  if (!hasManifest(overlayDirectory)) return [];
  const dependencies = manifestDependencies(overlayDirectory);
  const malformed = dependencies.filter((dependency) => !wellFormed(dependency));
  if (malformed.length > 0) {
    const listed = malformed.map(({ name, version }) => `${name}: ${JSON.stringify(version)}`).join(", ");
    throw new Error(`The web extension manifest ${EXTENSION_MANIFEST} needs registry package names with exact versions such as "1.2.3", but it holds: ${listed}`);
  }
  const installed = appPackages(appDirectory);
  const present = dependencies.filter(({ name }) => installed.has(name)).map(({ name }) => name);
  if (present.length > 0) {
    throw new Error(`The web extension may only add npm packages, but the app already installs: ${present.join(", ")}`);
  }
  return dependencies;
}

function runNpm(args, cwd) {
  execFileSync("npm", args, { cwd, stdio: "inherit" });
}

function installedVersion(appDirectory, name) {
  try {
    return JSON.parse(readFileSync(join(appDirectory, "node_modules", name, "package.json"), "utf8")).version;
  } catch {
    return null;
  }
}

/**
 * Installs `dependencies` into the app with npm and returns them as
 * name@version; package.json and package-lock.json stay byte for byte as they were.
 */
export function installExtensionDependencies(appDirectory, dependencies, npm = runNpm) {
  if (dependencies.length === 0) return [];
  const before = PROJECT_FILES.map((file) => readFileSync(join(appDirectory, file)));
  npm([...NPM_INSTALL, ...dependencies.map(spec)], appDirectory);
  const changed = PROJECT_FILES.filter((file, index) => !readFileSync(join(appDirectory, file)).equals(before[index]));
  if (changed.length > 0) {
    PROJECT_FILES.forEach((file, index) => writeFileSync(join(appDirectory, file), before[index]));
    throw new Error(`Installing the web extension dependencies changed ${changed.join(" and ")}, which were put back.`);
  }
  const missing = dependencies.filter(({ name, version }) => installedVersion(appDirectory, name) !== version);
  if (missing.length > 0) {
    throw new Error(`npm did not install the web extension dependencies: ${missing.map(spec).join(", ")}`);
  }
  return dependencies.map(spec);
}
