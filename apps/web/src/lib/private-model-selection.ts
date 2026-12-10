import type { ChatModelCatalog, ChatModelOption } from "./types";

/** True when the connected server explicitly declares its workspace catalog. */
function declaredCatalog(
  catalog: ChatModelCatalog | null | undefined,
): catalog is ChatModelCatalog {
  const privateRoute = catalog?.content_scope === "private" && !!catalog.routing_mode?.trim();
  const deploymentRoute = catalog?.content_scope === "deployment_controlled"
    && catalog.routing_mode === "configured";
  // Community operators own their provider/contract policy. This declaration
  // enables selection, not a claim of hosted approval, EU residency or ZDR.
  if (!catalog || (!privateRoute && !deploymentRoute)) {
    return false;
  }
  return true;
}

/** Use only the connected server's explicitly declared workspace catalog. */
export function privateModelOptions(
  catalog: ChatModelCatalog | null | undefined,
): ChatModelOption[] {
  if (!declaredCatalog(catalog)) {
    return [];
  }
  return catalog.models.filter((model) => !model.locked);
}

/**
 * Every model of the declared catalog, including the ones the server marks as
 * locked, for a picker that shows them disabled; selection uses `privateModelOptions`.
 */
export function listedModelOptions(
  catalog: ChatModelCatalog | null | undefined,
): ChatModelOption[] {
  return declaredCatalog(catalog) ? catalog.models : [];
}

/** Resolve removed or unavailable preferences to the current server default. */
export function resolvePrivateModelId(
  requested: string | null | undefined,
  catalog: ChatModelCatalog | null | undefined,
): string {
  const available = privateModelOptions(catalog);
  const selected = available.find((model) => model.id === requested);
  if (selected) return selected.id;
  return (
    available.find((model) => model.id === catalog?.default_id)?.id ??
    available.find((model) => model.default)?.id ??
    available[0]?.id ??
    // This alias is resolved by the server; never send an unvalidated old ID
    // while the current catalog is loading or temporarily unavailable.
    "auto"
  );
}
