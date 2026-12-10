import { createElement } from "react";

import { createSourceLoader } from "./source-modules.mjs";

const SAMPLE_MODULE = new URL("../fixtures/web-extension/src/extensions/sample/index.ts", import.meta.url);
const STUB_NAVIGATION = { usePathname: () => "/", useRouter: () => ({ push() {}, replace() {} }) };

export const OWNER = Object.freeze({
  user_id: 1,
  email: "owner@example.org",
  org_id: 1,
  role: "owner",
  first_name: "Ada",
  language: "en",
});

/**
 * A module whose every export renders its children inside a marked element, so
 * dialogs, menus and selects show their content when rendered on the server.
 */
function inlinePrimitives() {
  const components = new Map();
  return new Proxy(
    {},
    {
      get(_, name) {
        if (typeof name !== "string" || name === "__esModule" || name === "then") return undefined;
        if (!components.has(name)) {
          components.set(name, ({ children }) => createElement("div", { "data-primitive": name }, children));
        }
        return components.get(name);
      },
    },
  );
}

/**
 * Loads app sources for rendering signed-in workspace components without a
 * browser: `webExtensions` replaces the selected extension module (the
 * community module without it), data hooks and toasts are stubs that record
 * into `record`, and dialog primitives render inline.
 */
export function workspaceLoader({ webExtensions, me = OWNER, overrides = {} } = {}) {
  const record = { mutations: [], toasts: [], pushes: [] };
  const notify = (kind) => (message) => record.toasts.push([kind, message]);
  const toast = Object.assign(notify("message"), { success: notify("success"), error: notify("error") });
  const stubs = {
    "@/lib/auth": {
      useAuth: () => ({
        me,
        status: me ? "signed-in" : "signed-out",
        signOut() {},
        refresh: async () => {},
        setLanguage: async () => {},
        setAssistantPreferences: async () => {},
      }),
    },
    "@tanstack/react-query": {
      useMutation: (options) => {
        record.mutations.push(options);
        return { mutate() {}, mutateAsync: async () => undefined, isPending: false };
      },
      useQueryClient: () => ({ invalidateQueries: async () => undefined }),
    },
    sonner: { toast },
    "next/navigation": {
      usePathname: () => "/",
      useRouter: () => ({ push: (href) => record.pushes.push(href), replace() {} }),
    },
    "next-themes": { useTheme: () => ({ theme: "light", setTheme() {} }) },
    "@/components/ui/alert-dialog": inlinePrimitives(),
    "@/components/ui/dialog": inlinePrimitives(),
    "@/components/ui/dropdown-menu": inlinePrimitives(),
    "@/components/ui/select": inlinePrimitives(),
  };
  const extensionModule = webExtensions ? { "@sixsentences/web-extensions": { webExtensions } } : {};
  const load = createSourceLoader({ overrides: { ...stubs, ...extensionModule, ...overrides } });
  return { load, record };
}

/** A stand-in for a module that only has a default export. */
export function defaultExport(component) {
  return { __esModule: true, default: component };
}

/** The sample overlay's extensions, loaded with stub navigation so their components render without a browser. */
export function sampleExtensions() {
  return createSourceLoader({ overrides: { "next/navigation": STUB_NAVIGATION } })(SAMPLE_MODULE).webExtensions;
}
