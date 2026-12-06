"use client";

import { useSyncExternalStore } from "react";

import { API_URL } from "@/lib/api";
import { absoluteBaseUrl } from "@/lib/deployment-urls";

const subscribe = () => () => {};

const browserApiUrl = () => absoluteBaseUrl(API_URL, window.location.origin);

const serverApiUrl = () => API_URL;

/**
 * The API base as the browser reaches it, for text that must name a full
 * address. Server rendering has no page origin, so it renders the configured
 * value and hydration replaces it with the resolved one.
 */
export function useApiUrl(): string {
  return useSyncExternalStore(subscribe, browserApiUrl, serverApiUrl);
}
