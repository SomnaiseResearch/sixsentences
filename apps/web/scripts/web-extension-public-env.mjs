/**
 * Runs a command, normally `npm run build`, with the public build settings a
 * web extension needs.
 *
 * SIX_WEB_EXTENSION_PUBLIC_ENV holds whitespace-separated NAME=value pairs.
 * Names start with NEXT_PUBLIC_EXTENSION_ and use upper-case letters, digits
 * and underscores; values use letters, digits and . _ : / @ -. Next.js
 * compiles them into browser code, so they must be public. A malformed or
 * repeated pair stops the run before the command starts; an empty value runs
 * the command with the environment unchanged.
 *
 * Usage: node scripts/web-extension-public-env.mjs <command> [arguments...]
 */
import { spawnSync } from "node:child_process";
import { existsSync, realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";

export const PUBLIC_ENV_SETTING = "SIX_WEB_EXTENSION_PUBLIC_ENV";
const NAME = /^NEXT_PUBLIC_EXTENSION_[A-Z0-9_]+$/;
const VALUE = /^[A-Za-z0-9._:/@-]*$/;

/** The variables a SIX_WEB_EXTENSION_PUBLIC_ENV value sets, validated. */
export function extensionPublicEnvironment(setting = "") {
  const variables = {};
  for (const pair of setting.split(/\s+/).filter(Boolean)) {
    const separator = pair.indexOf("=");
    const name = separator < 0 ? pair : pair.slice(0, separator);
    const value = separator < 0 ? null : pair.slice(separator + 1);
    if (value === null || !NAME.test(name)) {
      throw new Error(`${PUBLIC_ENV_SETTING} only takes NEXT_PUBLIC_EXTENSION_<NAME>=<value> pairs, but holds: ${name}`);
    }
    if (!VALUE.test(value)) {
      throw new Error(`The value of ${name} may only use letters, digits and . _ : / @ -.`);
    }
    if (Object.hasOwn(variables, name)) {
      throw new Error(`${PUBLIC_ENV_SETTING} sets ${name} more than once.`);
    }
    variables[name] = value;
  }
  return variables;
}

function main([command, ...args]) {
  if (!command) {
    console.error("Usage: node scripts/web-extension-public-env.mjs <command> [arguments...]");
    return 2;
  }
  let variables;
  try {
    variables = extensionPublicEnvironment(process.env[PUBLIC_ENV_SETTING]);
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    return 1;
  }
  const names = Object.keys(variables);
  if (names.length > 0) console.log(`Public build settings of the web extension: ${names.join(", ")}`);
  const result = spawnSync(command, args, { stdio: "inherit", env: { ...process.env, ...variables } });
  if (result.error) {
    console.error(result.error.message);
    return 1;
  }
  return result.status ?? 1;
}

const invoked = process.argv[1];
if (invoked && existsSync(invoked) && realpathSync(invoked) === fileURLToPath(import.meta.url)) {
  process.exitCode = main(process.argv.slice(2));
}
