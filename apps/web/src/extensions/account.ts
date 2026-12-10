"use client";

import { useMemo } from "react";

import { accountView } from "@/extensions/registry";
import type { ExtensionAccount } from "@/extensions/types";
import { useAuth } from "@/lib/auth";

/**
 * The signed-in account as `/auth/me` returned it, frozen with every nested
 * value and including the fields API extensions add; null while nobody is
 * signed in. `accountField` from `@/extensions/account-fields` reads one field.
 */
export function useExtensionAccount(): ExtensionAccount | null {
  const { me } = useAuth();
  return useMemo(() => accountView(me), [me]);
}
