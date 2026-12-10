/**
 * Adds a deployment's web extension overlay to this app before a build.
 *
 * The overlay mirrors the app's layout and may only add files below
 * src/extensions/, src/app/ and public/; its root may also hold extension.json,
 * which declares npm packages with exact versions (see
 * web-extension-dependencies.mjs). A path outside those places, a file that
 * would replace a different community file, anything other than a regular file
 * or a directory, and a malformed manifest stop the run before anything is
 * copied. Files already present with the same content are left alone, so a
 * second run changes nothing. The declared packages are installed after the
 * files are copied. The Dockerfile runs this script on the `web-extension`
 * build context, and local builds run it the same way.
 *
 * Usage: node scripts/apply-web-extension.mjs <overlay directory> [app directory]
 */
import {
  closeSync,
  constants,
  copyFileSync,
  existsSync,
  fstatSync,
  lstatSync,
  mkdirSync,
  openSync,
  readFileSync,
  readdirSync,
  realpathSync,
} from "node:fs";
import { dirname, join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

import {
  EXTENSION_MANIFEST,
  extensionDependencies,
  installExtensionDependencies,
} from "./web-extension-dependencies.mjs";

const OVERLAY_ROOTS = ["src/extensions/", "src/app/", "public/"];

/** Lists the overlay's files relative to its root and rejects links and special files. */
export function overlayFiles(root, directory = root) {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) return overlayFiles(root, path);
    if (entry.isFile()) return [relative(root, path)];
    throw new Error(`The web extension overlay may only hold regular files and directories: ${relative(root, path)}`);
  });
}

function insideOverlayRoots(file) {
  const path = file.split(sep).join("/");
  return OVERLAY_ROOTS.some((root) => path.startsWith(root));
}

function parentDirectories(file) {
  const parts = file.split(sep).slice(0, -1);
  return parts.map((_, index) => parts.slice(0, index + 1).join(sep));
}

/** True when `path` exists and is anything but a directory; one lstat, so no check-then-use gap. */
function existsAsNonDirectory(path) {
  try {
    return !lstatSync(path).isDirectory();
  } catch (error) {
    if (error.code === "ENOENT") return false;
    throw error;
  }
}

/**
 * The app file at `target`, opened once without following links: null when it
 * does not exist, otherwise whether it is a regular file and its content, both
 * taken from the same descriptor.
 */
function readAppFile(target) {
  let descriptor;
  try {
    descriptor = openSync(target, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0));
  } catch (error) {
    if (error.code === "ENOENT") return null;
    if (error.code === "ELOOP") return { regular: false, content: null };
    throw error;
  }
  try {
    return fstatSync(descriptor).isFile()
      ? { regular: true, content: readFileSync(descriptor) }
      : { regular: false, content: null };
  } finally {
    closeSync(descriptor);
  }
}

/** True when the app already holds `file` as anything other than identical content. */
function differsFromOverlay(overlayDirectory, appDirectory, file) {
  const existing = readAppFile(join(appDirectory, file));
  return existing !== null
    && (!existing.regular || !existing.content.equals(readFileSync(join(overlayDirectory, file))));
}

/** True when copying `file` would replace or break something that is already in the app. */
function replacesAppContent(overlayDirectory, appDirectory, file) {
  return parentDirectories(file).some((parent) => existsAsNonDirectory(join(appDirectory, parent)))
    || differsFromOverlay(overlayDirectory, appDirectory, file);
}

/** Copies `file` unless the app already has it; the exclusive copy cannot overwrite a file that appeared meanwhile. */
function addFile(overlayDirectory, appDirectory, file) {
  const target = join(appDirectory, file);
  mkdirSync(dirname(target), { recursive: true });
  try {
    copyFileSync(join(overlayDirectory, file), target, constants.COPYFILE_EXCL);
    return true;
  } catch (error) {
    if (error.code !== "EEXIST") throw error;
    if (differsFromOverlay(overlayDirectory, appDirectory, file)) {
      throw new Error(`The web extension overlay may only add files, but it would replace: ${file}`);
    }
    return false;
  }
}

/**
 * Copies the overlay's files into the app and returns the files it added; the
 * module comment lists the rules. The manifest stays behind.
 */
export function applyWebExtension(overlayDirectory, appDirectory) {
  const files = overlayFiles(overlayDirectory).filter((file) => file !== EXTENSION_MANIFEST).sort();
  const outside = files.filter((file) => !insideOverlayRoots(file));
  if (outside.length > 0) {
    const roots = `${OVERLAY_ROOTS.slice(0, -1).join(", ")} and ${OVERLAY_ROOTS.at(-1)}`;
    throw new Error(`The web extension overlay may only add files below ${roots}, but it holds: ${outside.join(", ")}`);
  }
  const replaced = files.filter((file) => replacesAppContent(overlayDirectory, appDirectory, file));
  if (replaced.length > 0) {
    throw new Error(`The web extension overlay may only add files, but it would replace: ${replaced.join(", ")}`);
  }
  return files.filter((file) => addFile(overlayDirectory, appDirectory, file));
}

function main([overlay, app = process.cwd()]) {
  if (!overlay) {
    console.error("Usage: node scripts/apply-web-extension.mjs <overlay directory> [app directory]");
    return 2;
  }
  try {
    const overlayDirectory = resolve(overlay);
    const appDirectory = resolve(app);
    const dependencies = extensionDependencies(overlayDirectory, appDirectory);
    const added = applyWebExtension(overlayDirectory, appDirectory);
    console.log(
      added.length === 0
        ? "No web extension overlay files to add."
        : `Added ${added.length} web extension overlay files:\n${added.map((file) => `  ${file}`).join("\n")}`,
    );
    const installed = installExtensionDependencies(appDirectory, dependencies);
    if (installed.length > 0) {
      console.log(`Installed ${installed.length} npm packages the web extension declares:\n${installed.map((name) => `  ${name}`).join("\n")}`);
    }
    return 0;
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    return 1;
  }
}

const invoked = process.argv[1];
if (invoked && existsSync(invoked) && realpathSync(invoked) === fileURLToPath(import.meta.url)) {
  process.exitCode = main(process.argv.slice(2));
}
