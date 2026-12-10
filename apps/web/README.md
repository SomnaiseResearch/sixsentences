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

A deployment can add pages, navigation entries, settings tabs, components in
named slots, replacements for named community visuals, overlays, a handler for
the limit answers of the API and page-view reporting without changing community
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
| `nav` | `sidebar`: after the workspace destinations; `user-menu`: after Settings. An entry opens either an in-app path (`href`) or the settings dialog at a community or extension tab (`settingsTab`); an entry for an extension tab the account may not see stays hidden. `visible(account)` receives a copy of the `/auth/me` payload, frozen with its nested values, fields of API extensions included |
| `settingsTabs` | after the community tab named by `after` (`account`, `assistant`, `api-keys`, `integrations`, `team`, `webhooks` or `legal`), or after the last one; tabs placed after the same tab follow their `order`. Ids look like `ext:example`; a tab also opens through `openSettings` and the `six:open-settings` event, and its panel gives way to a short notice when it fails |
| `slots` | the named places in the table below, in `order` |
| `replacements` | render instead of a community visual: `auth-artwork` (the artwork panel of the sign-in, registration and password pages; default: the CSS moss field) and `agent-activity` (the indicator while an agent works; default: the CSS activity orb). One replacement per slot; it receives the `className` the default gets, and the default takes its place again when it fails. Without a replacement the default renders as if there were no slot |
| `overlays` | mounted once in the signed-in workspace, for example a dialog that a limit handler opens |
| `onLimit` | sees the limit answers of the API before the community reacts; see [Limit answers](#limit-answers) |
| `analytics.pageView` | receives the path of each workspace page, ids of opened items included, without query or fragment; the Legal tab then says that an extension receives page paths |

| Slot | Place; without a contribution nothing renders there |
| --- | --- |
| `sidebar-footer` | above the user menu at the bottom of the sidebar |
| `user-menu-subtitle` | inline text after the role, inside the user-menu button |
| `header-end` | end of the compact header shown while the sidebar is closed |
| `account-settings` | Account tab, after the account data controls and before the danger zone |
| `account-workspace` | Account tab, after the facts of the Workspace section; a contribution renders one `<div>` holding a `<dt>` and a `<dd>` |
| `account-deletion` | the confirmation of an account deletion, after its description, in the Account tab and in the account controls of the re-acceptance gate |
| `account-rights` | account controls of the re-acceptance gate, after the data controls |
| `legal-documents` | end of the Legal tab |
| `reacceptance-links` | footer of the re-acceptance gate |

An overlay page below `src/app/(app)/` renders inside the signed-in workspace
shell like the community pages, with the sidebar, the settings dialog and the
overlays; it decides itself whom it serves, for example with `accountField`.
Extension code reaches the workspace through these helpers:

| Helper | Module | Purpose |
| --- | --- | --- |
| `apiRequest(path, init)` | `@/lib/api` | JSON request below the API base with the session token of the client, sign-out on 401 and limit handling |
| `openSettings(tab)`, `closeSettings()` | `@/extensions/actions` | open the settings dialog at a community or extension tab, or close it, for example before a tab opens a page |
| `useExtensionAccount()` | `@/extensions/account` | the signed-in `/auth/me` payload, frozen with its nested values and including the fields of API extensions, or null |
| `accountField(account, name, accepts)` | `@/extensions/account-fields` | one field of that payload, typed by the type guard `accepts`; undefined when the field is missing or `accepts` rejects it. The module has no client directive, so `visible` and server code can use it too |
| `claimedByExtension(error)` | `@/extensions/registry` | true when a limit handler claimed this error |

Sidebar entries and the `sidebar-footer` slot also render in the mobile
navigation sheet while it is open. Each contribution renders inside an error
boundary, so a failing component disappears on its own and is logged.
Duplicate ids, unknown contribution names, missing labels or components,
icons that are no components, paths outside the app, entries with both or
neither of `href` and `settingsTab`, malformed tab ids, unknown community tabs,
unknown slots, a second replacement for one slot and non-numeric orders fail
the build. Replacements are often heavier than the
defaults they replace; load such a component with `next/dynamic` from a
`"use client"` module, so its code is fetched only where it renders. Extension
modules are evaluated on the server too, and the API client imports the
registry and with it the extension module, so extension code may use
`@/lib/api` and `@/extensions/account` only inside functions and components,
must not touch browser globals at module scope, and nothing but the registry
should import the extension module itself. The selection is a Turbopack alias
and applies to Turbopack builds, the default.

### Limit answers

The API answers a request that meets a limit with HTTP 402, 403 or 429: the
community API sends 403 when the workspace lacks a capability and 429 for
capacity, concurrency and rate limits, and an API extension may answer its own
limits with 402. Each such answer to a signed-in request of the current
session goes to the `onLimit` handlers in the order of the extensions, before
the community reacts. A handler receives a frozen `ExtensionLimit` with the
`status`, the stable `code` of the answer or null, the `message` the community
would show, `fields`, a copy of every field of the answer's detail, frozen with
its nested values (fields an API extension adds included; their text is not
checked), and the `error` the caller receives. Answers about missing
permissions arrive with 403 as well, so a handler claims only the codes it
knows. Every answer is offered, including those of background refreshes, so a
handler presents a limit once rather than once per answer.

A handler that returns true claims the limit and presents it itself, for
example by opening an overlay dialog. The community then skips its notice for
402, and the actions that usually meet limits skip their own error toast:
starting a search or a question about a document, an answer in a run chat, a
report, a figure render, a living review and its monitor, adding a member and
creating an API key. Components check this with `claimedByExtension(error)`.
Other statuses, declined limits and handlers that throw (they are logged)
leave everything as it is: the notice for 402 and the toast of the caller.
Without an extension nothing is claimed.

`tests/fixtures/web-extension` holds a sample overlay with a manifest that uses
every contribution, slot and helper, including a page for operators;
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
