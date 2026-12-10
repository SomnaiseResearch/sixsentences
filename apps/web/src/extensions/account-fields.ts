import type { ExtensionAccount } from "@/extensions/types";

/**
 * One field of the account, typed by `accepts`; undefined when there is no
 * account, the field is missing or `accepts` rejects its value. The module has
 * no client directive, so server code and visibility checks can use it too.
 */
export function accountField<T>(
  account: ExtensionAccount | null,
  name: string,
  accepts: (value: unknown) => value is T,
): T | undefined {
  if (account === null || !Object.prototype.hasOwnProperty.call(account, name)) return undefined;
  const value = account[name];
  return accepts(value) ? value : undefined;
}
