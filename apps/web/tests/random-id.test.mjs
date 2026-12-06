import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";

const source = readFileSync(join(process.cwd(), "src/lib/random-id.ts"), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

function helperWith(crypto) {
  const module = { exports: {} };
  vm.runInNewContext(compiled, { module, exports: module.exports, crypto });
  return module.exports.randomUUID;
}

function filledWith(byte) {
  return (array) => {
    array.fill(byte);
    return array;
  };
}

function sourceFiles(directory) {
  return readdirSync(join(process.cwd(), directory), { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name);
    return entry.isDirectory() ? sourceFiles(path) : [path];
  });
}

test("a secure context keeps the browser's own UUID", () => {
  let drawn = 0;
  const randomUUID = helperWith({
    randomUUID: () => "3d9d01c4-c0fb-4f2a-ae1e-f51365686958",
    getRandomValues: (array) => {
      drawn += 1;
      return array;
    },
  });
  assert.equal(randomUUID(), "3d9d01c4-c0fb-4f2a-ae1e-f51365686958");
  assert.equal(drawn, 0);
});

test("without crypto.randomUUID the fallback sets the version 4 and variant bits", () => {
  assert.equal(
    helperWith({ getRandomValues: filledWith(0xff) })(),
    "ffffffff-ffff-4fff-bfff-ffffffffffff",
  );
  assert.equal(
    helperWith({ getRandomValues: filledWith(0x00) })(),
    "00000000-0000-4000-8000-000000000000",
  );
});

test("the fallback draws fresh random bytes for every call", () => {
  const randomUUID = helperWith({
    randomUUID: undefined,
    getRandomValues: (array) => {
      array.set(webcrypto.getRandomValues(new Uint8Array(array.length)));
      return array;
    },
  });
  const values = Array.from({ length: 64 }, () => randomUUID());
  for (const value of values) assert.match(value, UUID_V4);
  assert.equal(new Set(values).size, values.length);
});

test("no client code calls crypto.randomUUID directly", () => {
  const offenders = sourceFiles("src")
    .filter((path) => path !== join("src", "lib", "random-id.ts"))
    .filter((path) => /crypto\??\.randomUUID/.test(readFileSync(join(process.cwd(), path), "utf8")));
  assert.deepEqual(offenders, []);
});
