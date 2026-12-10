# SixSentences web application

The open-source Next.js application for the self-hosted SixSentences research
workspace.

It provides the browser interface for literature search and review, the
research library, projects, research data, figures, surveys, interviews,
knowledge, brainstorming, manuscript/LaTeX workflows, and the scoped developer
API reference. It connects to the API shipped in this repository at
[`services/api`](../../services/api).

> [!IMPORTANT]
> Run this application as part of the repository's self-hosted stack. Browser
> requests, Server-Sent Events, public written interviews, and spoken-interview
> WebSockets must all target the same trusted API deployment. The web image never
> falls back to the hosted SixSentences service.

## Community boundary

The community application contains the complete research workspace UI. Its
boundary removes hosted commercial and operator-only surfaces, not research
features.

Included:

- the Next.js 16 and React 19 application;
- typed browser-side API contracts and query state;
- interfaces for the multi-stage research workflow;
- source, citation, review, and provenance presentation;
- authentication, public sharing, written and spoken interview flows;
- the deployment-scoped developer API reference; and
- focused UI, accessibility, privacy, and security tests.

Not included:

- billing, pricing, checkout, subscriptions, administration, or operator tools;
- the separate marketing/landing website;
- the browser-extension runtime, which is built separately from
  `../browser-extension`;
- the macOS Companion source, which lives separately at
  `../companion-macos`; or
- production configuration, credentials, customer data, or historical binary
  downloads.

Optional provider-backed capabilities remain unavailable until the deployment
operator configures them in the self-hosted API. The client handles unavailable
capabilities explicitly and never redirects a community build to an official
production API.

## Requirements

- Node.js 22.9 or newer
- npm with the committed `package-lock.json`
- the repository's self-hosted API for authenticated and research-workflow actions

## Configure

Copy the local development defaults:

```bash
cp .env.example .env.local
```

The application recognizes these build-time variables:

| Variable | Purpose | Development default |
| --- | --- | --- |
| `NEXT_PUBLIC_SIX_API_URL` | Trusted self-hosted API origin, or a path on the app's origin; empty means `/api` on the origin that served the page (the local API under `npm run dev`) | `http://127.0.0.1:8000` |
| `NEXT_PUBLIC_APP_URL` | Canonical client origin for server-rendered metadata; links in the browser use the origin that served the page | `http://localhost:3000` |
| `NEXT_PUBLIC_LEGAL_BASE_URL` | Origin, or path on the app's origin such as `/legal`, serving the deployment's `/terms`, `/privacy`, `/dpa`, and `/imprint` documents | empty |
| `NEXT_PUBLIC_TERMS_VERSION` | Operator-published Terms version accepted during registration | empty |
| `NEXT_PUBLIC_PRIVACY_VERSION` | Operator-published privacy-notice version acknowledged during registration | empty |
| `NEXT_PUBLIC_DPA_VERSION` | Operator-published processing-agreement version sent to the API contract | empty |
| `NEXT_PUBLIC_GOOGLE_CLIENT_ID` | Optional public OAuth client identifier | empty |

The development defaults deliberately do not invent legal documents at the
local app origin. Until an operator configures the legal origin and all three
versions, registration fails closed and legal navigation is omitted. Existing
account, export, and security controls remain available when the API requires a
new acceptance.

Every `NEXT_PUBLIC_*` value is embedded in browser-delivered JavaScript. Never
put a secret, private API key, OAuth client secret, or privileged credential in
one of these variables.

The self-hosted API must explicitly allow the client's origin. Authentication,
authorization, storage, retention, provider policy, and migrations are owned by
the server and deployment configuration. Review [`src/lib/api.ts`](src/lib/api.ts)
and the focused contract tests when changing the browser/server contract.

## Run

```bash
npm ci
npm run dev
```

Open <http://localhost:3000>. Start the repository's API first; authenticated
and research-workflow actions deliberately fail closed when it is unavailable.

For a production-oriented source build:

```bash
npm run typecheck
npm run test:security
npm run test:ui
npm run build
```

The included Dockerfile builds the production web service. Production builds
require a legal-document location and operator-owned legal-document versions.
Without an app and API origin, the browser calls the API at `/api` on the origin
that served the page, so one image serves any deployment behind the
repository's proxy. Explicit origins must be HTTPS (or loopback HTTP with the
local-build opt-in); this prevents an image from silently targeting local
development or hosted infrastructure.

## Deployment extensions

A deployment can add navigation entries, settings tabs, components in named
slots, replacements for named community visuals, overlays, a handler for HTTP
402 answers, page-view reporting and new pages without changing community
files. An extension is chosen at build time; the community build selects
`src/extensions/none.ts`, which exports an empty list, so nothing changes
without one.

An overlay is a directory that mirrors this app and only adds files below
`src/extensions/`, `src/app/` and `public/`, for example
`src/extensions/<name>/index.ts` and `src/app/(app)/<route>/page.tsx`.
`node scripts/apply-web-extension.mjs <overlay>` copies it into the app; it
refuses any other path and any file that would replace a different one, and a
second run changes nothing. `SIX_WEB_EXTENSIONS` then names the extension
module by its path in the app; Turbopack (the default bundler) aliases
`@sixsentences/web-extensions` to it.

An overlay that needs npm packages the app does not ship declares them in
`extension.json` at its root, with exact versions:

```json
{ "dependencies": { "example-package": "1.2.3" } }
```

The script checks the manifest before it copies anything and refuses ranges,
tags, URLs, other fields and packages the app already installs. After copying
it runs `npm install --no-save --ignore-scripts --include=dev` with the declared
packages, so `package.json` and `package-lock.json` stay as they are; a run that
changes either fails and puts them back. Without a manifest, as in the
community build, it never calls npm. Packages that a declared package depends on
resolve within that package's own ranges; declare them as well to pin them.
`npm ci` removes the declared packages again, so apply the overlay after it.

| Build | Selection |
| --- | --- |
| `npm run dev`, `npm run build` | apply the overlay, then set `SIX_WEB_EXTENSIONS=./src/extensions/<name>/index.ts` |
| Dockerfile | `--build-context web-extension=<overlay> --build-arg SIX_WEB_EXTENSIONS=./src/extensions/<name>/index.ts`; the context replaces the empty `web-extension` stage. Pass both: overlay files without a selected module add pages but no contributions |

The module exports `webExtensions: readonly WebExtension[]`; the contract is in
[`src/extensions/types.ts`](src/extensions/types.ts).

| Contribution | Where it appears |
| --- | --- |
| `nav` | `sidebar`: after the workspace destinations; `user-menu`: after Settings. In-app paths only; `visible(account)` receives a frozen copy of the `/auth/me` payload, fields of API extensions included |
| `settingsTabs` | after the community tabs; ids look like `ext:example` and open through the `six:open-settings` event |
| `slots` | `sidebar-footer` (above the user menu), `user-menu-subtitle` (inline text after the role, inside the menu button), `header-end` (compact header), `account-settings` (before the danger zone), `account-rights` (account controls of the re-acceptance gate), `legal-documents` (end of the Legal tab), `reacceptance-links` (footer of the re-acceptance gate) |
| `replacements` | render instead of a community visual: `auth-artwork` (the artwork panel of the sign-in, registration and password pages; default: the CSS moss field) and `agent-activity` (the indicator while an agent works; default: the CSS activity orb). One replacement per slot; it receives the `className` the default gets, and the default takes its place again when it fails. Without a replacement the default renders as if there were no slot |
| `overlays` | mounted once in the signed-in workspace |
| `onApiError` | sees every HTTP 402 answer that would show the default notice; returning true skips the notice. `apiRequest` from `@/lib/api` calls the API with the same session handling |
| `analytics.pageView` | receives the path of each workspace page, ids of opened items included, without query or fragment; the Legal tab then says that an extension receives page paths |

Sidebar entries and the `sidebar-footer` slot also render in the mobile
navigation sheet while it is open. Each contribution renders inside an error
boundary, so a failing component disappears on its own and is logged.
Duplicate ids, paths outside the app, malformed tab ids, unknown slots, a
second replacement for one slot and non-numeric orders fail the build.
Replacements are often heavier than the defaults they replace; load such a
component with `next/dynamic` from a `"use client"` module, so its code is
fetched only where it renders. Extension modules are evaluated on the
server too, and the API client imports the registry and with it the extension
module, so extension code may use `@/lib/api` only inside functions, must not
touch browser globals at module scope, and nothing but the registry should
import the extension module itself. The selection is a Turbopack alias and
applies to Turbopack builds, the default.

`tests/fixtures/web-extension` holds a sample overlay with a manifest;
`SIX_WEB_EXTENSION_BUILD=1 node --test tests/extensions-overlay-build.test.mjs`
builds the app with it, which installs the declared package from the npm
registry.

## Application map

| Area | Representative source |
| --- | --- |
| Application and authentication routes | `src/app` |
| Personal pinboard and conflict-safe note persistence | `src/components/home`, `src/lib/pinboard.ts` |
| Literature runs, screening, extraction, and evidence views | `src/components/run` |
| Library, source identity, citations, and sharing | `src/components/library` |
| Research data and scientific figures | `src/app/(app)/data`, `src/app/(app)/figures` |
| Surveys and interviews | `src/app/(app)/surveys`, `src/app/(app)/interviews` |
| Developer API reference | `src/app/(app)/docs` |
| Manuscript and LaTeX workspace | `src/app/(app)/writer`, `src/components/writer` |
| Knowledge and brainstorming | `src/app/(app)/knowledge`, `src/app/(app)/brainstorming` |
| API types, transport, and error contracts | `src/lib/api.ts`, `src/lib/types.ts` |
| Deployment extension registry | `src/extensions` |
| Streaming run progress | `src/hooks/use-run-stream.ts` |
| Reusable interface components | `src/components/ui` |

## Security and privacy notes

- Personal pinboard content stays in the account's API storage and the current
  authenticated in-memory draft, not browser local/session storage. It is not
  added to AI prompts. See [pinboard behavior and privacy](docs/product/personal-pinboard.md).
- Treat the self-hosted API origin as a security boundary. The browser sends
  authenticated requests and research content to that origin.
- The current client keeps its opaque bearer token in browser local storage.
  A deployment must account for that model when reviewing XSS defenses, CSP,
  extensions, and third-party scripts.
- The client does not ship a product-analytics tracker. Server-side logging and
  data handling, if any, are properties of the connected API and deployment.
- Test fixtures must remain synthetic or clearly redistributable. Do not add
  production logs, user exports, research datasets, credentials, or `.env.local`.

Report vulnerabilities privately as described in the repository
[`SECURITY.md`](../../SECURITY.md).

## Contributing and license

Run the web checks relevant to a change and explain any API-contract,
accessibility, privacy, security, or dependency impact in the pull request.
Repository contributions require a per-commit
[Developer Certificate of Origin](../../DCO) sign-off; see
[`CONTRIBUTING.md`](../../CONTRIBUTING.md).

Except for separately identified marks and third-party material, the client is
licensed under [Apache-2.0](../../LICENSE). Generated or adapted shadcn/ui
components retain their MIT notice, and package dependencies retain their own
licenses; see [`THIRD_PARTY_NOTICES.md`](../../THIRD_PARTY_NOTICES.md) and
[`TRADEMARKS.md`](../../TRADEMARKS.md).
