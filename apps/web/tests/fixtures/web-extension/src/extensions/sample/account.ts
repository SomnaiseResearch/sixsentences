import { accountField } from "@/extensions/account-fields";
import type { ExtensionAccount } from "@/extensions/types";

const isTrue = (value: unknown): value is true => value === true;

/** True when the API marks the account as an operator through the `sample_operator` account field. */
export function isSampleOperator(account: ExtensionAccount | null): boolean {
  return accountField(account, "sample_operator", isTrue) === true;
}

/** True when the API marks the account as restricted through the `sample_restricted` account field. */
export function isSampleRestricted(account: ExtensionAccount | null): boolean {
  return accountField(account, "sample_restricted", isTrue) === true;
}
