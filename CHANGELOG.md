# Changelog

All notable changes to the SixSentences open-source project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project follows [Semantic Versioning](https://semver.org/) with PEP 440
equivalents for Python package metadata.

## [Unreleased]

### Added

- Gemini Nano Banana 3 (`gemini-nano-banana-3`) for figures, in two picker modes:
  `nano-banana-3` renders at the requested size with high thinking, and
  `nano-banana-3-fast` renders at 1K with minimal thinking. Its requests ask for PNG
  output, send a thinking level and no `maxOutputTokens`, which the model does not
  take, and wait up to seven minutes, since a 4K image at high thinking can take
  minutes; a pending render of a slower model gets a correspondingly longer window
  before it counts as interrupted. Image output is priced at USD 30 per million
  tokens with 1,120, 1,680 and 3,780 tokens per 1K, 2K and 4K image, text and
  thinking at USD 7.50 and input at USD 1.50. Because no output cap can be sent, the
  reserve covers 16,384 output tokens at the image rate, about USD 0.50: four 4K
  images, or the model's whole 65,536-token output limit as text and thinking. Nano
  Banana Pro stays the default.
- Gemini 4 Hydrogen (`gemini-4-hydrogen`, USD 1.50 / 7.50 per million input and
  output tokens) and Gemini 4 Neon (`gemini-4-neon`, USD 3.00 / 15.00) as chat models
  on the direct Gemini route, locked like Gemini 3.1 Pro Preview, so a deployment's
  model access decides who may choose them; without an extension every account may.
  The default model does not change.
- Gemini Transcribe 1 (`gemini-transcribe-1`, picker id `gemini-transcribe`, USD 1.25
  per million audio input tokens and 7.50 per million output tokens) as a
  transcription option. It receives each ten-minute part with speaker diarization,
  word timestamps and the recording's language instead of instructions, and its
  speaker turns become transcript segments. Diarization covers up to 15 minutes per
  request, and the model labels the speakers of each request on its own, so every
  part's speakers get labels of their own, numbered on (S1 and S2 in the first part,
  S3 and S4 in the next), which the author joins by naming them alike. The default
  transcription model does not change.
- `SIX_PROVIDER_PLANNING_FACTORS`, a JSON object of per-provider factors from 1.0 to
  10.0 (default: none, so every provider plans with 1.0), for deployments whose
  provider usage carries an extra percentage charge. Names are the routed providers,
  with `google` standing for `gemini`; an unknown name or an invalid factor stops
  startup. The projected cost of a call and
  the spend a run or action plans with are scaled once; recorded costs, the usage
  policy's `record`, provider price limits such as OpenRouter's `max_price` and the
  monthly ledgers keep provider amounts. `extension_api` exports
  `planned_cost_usd(amount_usd, provider=...)` for extensions that meter the same
  way (docs/EXTENSIONS.md, deploy/community).
- Extension hooks for confirmed accounts and workspace lists: `account_confirmed`
  runs in the transaction that spends an email confirmation link, after the login
  gate and before the link's session is issued, so an extension can add rows for an
  account whose address had to be confirmed first; `before_list` runs before
  `GET /figures` reads a workspace's figures, so an extension can add an item to the
  list the first time a workspace opens it. Both add rows and return None; one that
  raises or answers a value stops the request with an `ExtensionError` and rolls its
  transaction back. Without an extension, confirmation and the figure list answer and
  store exactly what they did; the sample extension implements both
  (docs/EXTENSIONS.md).
- Web extension points for deployments that grant or distribute more than the
  community app: `features` locks named features in the interface (18 neutral
  feature names cover the review setup, extraction, living reviews, reference
  managers, API keys, webhooks, team members, Visual Lab, Data Hub charts,
  manuscript imports, projects and the writing assistant, and interview
  studies); locked controls show the extension's badge and call its `request`
  instead of the API, and `useFeatureLocks` from `@/extensions/features` reads
  the locks. `registrationFields` adds checkboxes to the registration page whose
  answers join the request, `signOutStorage` names browser storage cleared at
  the auth boundary, `modelPicker.showLockedModels` lists locked models
  disabled, `tourSteps` adds product tour steps after a community step, and
  `errorMessages` gives user-facing text for stable error codes of the
  deployment's API (never for 401 and 403). New replaceable slots:
  `login-signup-closed`, `user-menu-role`, `user-menu-feedback`,
  `desktop-client-intro`, `desktop-client-dialog-header` and
  `capture-install-description`; new slots: `desktop-client-entry`,
  `desktop-client-actions`, `desktop-client-setup`, `desktop-client-start` and
  `capture-install`. Slots and replacements at the desktop client places
  receive the client the API offers and the session purpose, and the desktop
  client dialog also opens on the event `six:open-desktop-client-setup`. The web
  Dockerfile takes public build settings of an extension in
  `SIX_WEB_EXTENSION_PUBLIC_ENV` (`NEXT_PUBLIC_EXTENSION_<NAME>=<value>` pairs,
  validated by `scripts/web-extension-public-env.mjs` and passed only to the
  build). Without an extension every page renders as before; the sample overlay
  uses every new contribution.
- `six-community doctor` reports `stored files`: document files, manuscript files and the
  folders of interviews, figures, datasets and templates that no record owns any more,
  and erasures that could not remove their files. It counts them without opening or
  naming them and skips files changed in the last hour, so an upload in progress does
  not count.
- `six-community-erasure retry-cleanup` finishes the file removal of erasures whose
  storage failed and exits non-zero while any of them is still pending.
- Web extension slots for account, usage and operator features. Settings tabs of an
  extension can follow a named community tab (`after`), and sidebar and user-menu
  entries can open a settings tab instead of a page (`settingsTab`). The new slots
  `account-workspace` (rows after the Workspace facts of the Account tab) and
  `account-deletion` (a notice in the account deletion confirmation) join the existing
  ones. `openSettings` and `closeSettings` from `@/extensions/actions` open and close the
  settings dialog. `useExtensionAccount` from `@/extensions/account` and `accountField`
  from `@/extensions/account-fields` read the `/auth/me` payload, including the fields
  API extensions add, as frozen and typed values; overlay pages below `src/app/(app)/`
  render inside the workspace shell. The limit handler `onLimit` replaces `onApiError`:
  it receives every 402, 403 and 429 answer to a signed-in request as a frozen
  `ExtensionLimit` with status, code, message and all detail fields, and a limit it
  claims skips the community notice for 402 and the error toasts of the actions that
  usually meet limits, which ask `claimedByExtension(error)`. Unknown contribution
  names, missing labels or components and unknown tab targets now fail the build.
  Without an extension every page, tab, menu, slot and notice stays as before; the
  sample overlay uses every contribution, and the opt-in build test builds it.
- Extension routers can be marked internal (`RouterSpec(..., internal=True)`): they serve calls between
  deployables on the backend network only. Startup refuses an internal route that any gateway rule would
  match, so the gateway answers it with 404; the extension authenticates its callers itself.
- An optional autoscaler (`services/autoscaler`, Go, standard library only) adds and
  removes replicas of the API services on CPU load and of the workers on the depth of
  their job queues, through the Docker Engine API. `COMPOSE_PROFILES=services,autoscale`
  enables it, and the preflight accepts the profile only together with `services`. A new
  replica is a copy of replica 1 with Compose's labels, so `docker compose ps` and
  `docker compose down` manage it; a scale-down stops the highest-numbered replica with
  its stop timeout and never touches replica 1. Bounds, thresholds, windows, cooldowns
  and a memory reserve are configurable, and `studies` is never scaled. `backup.sh` and
  `restore.sh` stop the autoscaler while they stop the application. CI tests, builds and
  scans it in the `Autoscaler service (Go)` job.
- Web extension registry. A deployment can add navigation entries, settings tabs,
  components in named slots, overlays, a handler for limit answers, page-view
  reporting and new pages to the web app without changing community files.
  `SIX_WEB_EXTENSIONS` selects the extension module at build time through a
  Turbopack alias; the community build selects the empty
  `apps/web/src/extensions/none.ts`. The web Dockerfile takes overlay files from a
  `web-extension` build context and adds them with
  `scripts/apply-web-extension.mjs`, which only adds files below `src/extensions/`,
  `src/app/` and `public/` and refuses to replace community files.
  Every extension component renders inside an error boundary, a malformed
  extension fails the build, and `apiRequest` gives extension code the client's
  session handling. `apps/web/README.md` documents the contract, and an opt-in
  test builds the app with the sample overlay in
  `apps/web/tests/fixtures/web-extension`.
- Replaceable visuals and npm packages for web extensions. Through the new
  `replacements` contribution an extension renders its own component instead of the
  sign-in artwork (`auth-artwork`) or the agent activity indicator (`agent-activity`);
  one replacement per slot, and a failing one gives way to the community default.
  Without a replacement both render exactly as before. An overlay may declare npm
  packages with exact versions in `extension.json` at its root;
  `scripts/apply-web-extension.mjs` refuses ranges and packages the app already
  installs, then installs them with `npm install --no-save` before the build and
  fails if `package.json` or `package-lock.json` changes, so the community lockfile
  and the build without an overlay stay as they are.
- Balance the gateway over every replica of a service. Each route resolves its deployable
  through Docker's DNS every five seconds, prefers the replica with the fewest open
  connections and retries another one when a connection is refused, so
  `docker compose up --scale` takes effect without a gateway reload and replicas that are
  starting or stopping do not fail requests.
- Run the API as separate services. `SIX_SERVICE` selects one deployable (identity,
  library, research, writing, datahub, studies, platform); the gateway table in
  `api/gateway.py` decides which deployable answers which path and renders the
  routes of `deploy/community/Caddyfile` (`make gateway`). Tests check that each of
  the API's operations reaches a deployable that serves it and that the Caddyfile is
  current. `deploy/community/smoke-services.sh` starts the services topology and sends
  one request per deployable through the gateway.
- Compose profiles: `services` (default for new installations) runs seven API
  containers and three workers (`chat`, `research`, and `background` for documents,
  compile, media and notifications); `all-in-one` runs one API process and one worker,
  and its API container answers to every service name so the gateway works
  unchanged. Every deployable answers its own health checks. One-off commands run in
  the `ops` container. Backup, restore and the quick start work in both profiles.
- `docs/ARCHITECTURE.md` documents the services, routing, background lanes,
  topologies, scaling and the steps towards separate databases.
- Systematic searches work on a fresh installation. Without a corpus snapshot, runs,
  snowballing and the assistant's literature tool search the live OpenAlex index
  through `corpus/live_openalex.py`; the run records `openalex-live-<date>` as its
  corpus version. A search that reaches the live cap of 5,000 records is marked
  as truncated in the search appendix and adds a quality warning, and an
  expansion round that loses the provider ends with a warning instead of failing
  the run. Installed snapshots are used as before.
- `make up` offers to store a free OpenAlex API key for a local workspace, since
  keyless requests share a small daily budget per IP address. A run whose live
  search fails says whether the key is missing or OpenAlex did not answer, and
  `make doctor` reports which index a deployment searches.
- First-run setup in the browser. A local workspace without any account opens on
  `/setup`, where the first owner is created and signed in. `GET /auth/setup` reports
  whether an account is still needed; `POST /auth/setup` creates it only while the
  deployment has no account at all, only when `SIX_DEPLOYMENT_MODE=local`, and under a
  PostgreSQL advisory lock so two browsers cannot both claim the workspace. TLS
  deployments keep creating the first owner with `six-community auth create-owner`.
- `GET /auth/signup-status`, which the sign-in and registration pages already polled.
  Without it `/register` reported registration as closed even with `SIX_SELF_SIGNUP=true`.
- Say when a workspace has no AI model instead of asking to try again. Quick answers,
  chat and writing help without a configured Gemini route now explain that the operator
  has to set one up, the model catalog reports `ai_available`, the composer links the
  setup guide, failed quick answers log the missing settings, and `doctor` lists
  `AI models` first among the providers. A configured deployment keeps the temporary
  "try again" message for provider outages.
- `make up` offers to store a Gemini API key for a local workspace. The key is read
  without echo, requires an explicit confirmation of the data processing, and is written
  into the mode-0600 environment file without appearing in output or process arguments.
- Compile Writer projects in a standalone LaTeX service, `services/latex`, written in Go
  with the standard library only. When `SIX_LATEX_SERVICE_URL` is set, the API and the
  worker send the prepared project there and keep their cancellation, error messages and
  SyncTeX source sync; without it they compile in process as before. The Compose stack
  runs it as the read-only `latex` service with a persistent package cache in both
  profiles; API services and workers do not wait for it, so a stopped LaTeX service
  fails compiles with a clear message and nothing else. Documents no longer compile
  in a process that holds application secrets, the API image drops Tectonic and
  texlive-binaries, and `make doctor` reports whether the LaTeX service is ready.
- Extensions for the API. A separately installed package that registers a factory
  under the `sixsentences.extensions` entry point group and is named in
  `SIX_EXTENSIONS` can mount routers on any deployable after the community routes,
  declare deployables of its own, add gateway rules after the community rules,
  add command groups under `six-community` and bring tables with an Alembic branch
  of its own. `six-community db upgrade` migrates the community schema and every
  enabled branch; `scripts/render_gateway.py --caddyfile` renders the routes into
  another Caddyfile. A missing or ambiguous extension, a route that another route
  already answers or that the gateway would send to another deployable, a router
  for an unknown deployable, an invalid gateway rule and a name that is already
  taken stop startup. `sixsentences_server.extension_api` is the import surface
  for extensions, and a contract test pins it. Without `SIX_EXTENSIONS` nothing is
  loaded: routes, gateway table and migrations are unchanged, and the CLI only gains
  `db upgrade`. `docs/EXTENSIONS.md` explains how to write, register, enable and
  test an extension.
- Identity and privacy hooks for extensions. `signup_open` can close public signup
  and `signup_gate` refuses or admits single password and Google signups;
  `account_fields` adds fields to `/auth/me`; `legal_gate_exempt` keeps extension
  operations usable while account notices wait for acceptance; `legal_documents`
  provides the notice versions, the agreement's document id, the declarations and
  the full document content stored with each acceptance, and an optional marketing
  consent; `erasure_blockers` can refuse an account deletion with 409 or 503 before
  anything is journaled; `before_erasure` erases an extension's rows in the same
  transaction as the account or workspace, before the erasure is journaled;
  `export_tables` adds tables to the account export; `erasure_subjects` and
  `erasure_reasons` extend the erasure journal, whose extension records are signed
  and chained like community records and replayed after a restore. Hooks run
  synchronously in the order of `SIX_EXTENSIONS`, and an async or generator hook
  stops startup. Gates fail closed and log only the extension and the exception
  type; hooks that add or remove data stop the request with an error that names
  the extension instead of losing data. A journal record of an extension that is
  no longer enabled keeps erasures and verification working and is named in a
  startup warning; only a replay refuses it, before it changes anything.
  `extension_api` exports the new types and the journal functions, and its
  contract test pins them. Without `SIX_EXTENSIONS` every response, status code and
  stored row stays the same apart from the versions `GET /auth/signup-status` now
  names, and a test pins that for signup, sign-in, `/auth/me`, the legal gate,
  export, erasure and replay.
- The community API package ships a `py.typed` marker, so type checkers read its
  annotations when they check an extension that imports `extension_api`.
- Usage policy for extensions. One policy decides what the metering ledger works
  with: the workspace's profile (`plan_for_org`), its weights (`capacity_profile`),
  its usage window (`usage_cycle`), which may start on a date of the extension's
  choice or never end, and its allowance, the window's units and provider spend plus
  an extra allowance beyond the window that the budget, availability and
  reservation checks add. `record` learns of every usage event, model call and
  provider cost immediately before the ledger writes it, in a savepoint of the
  metered operation's transaction, so it never waits on rows the operation holds,
  and `limit_response` chooses the answer to every limit that reaches an account
  holder, the live companion's included, for example HTTP 402 with fields of the
  extension's own; `EntitlementError` carries `details` with the workspace's
  `profile` and a missing `capability` for that. `CommunityUsagePolicy` reproduces
  today's numbers, windows and 403 and 429 answers, which tests recorded before the
  change pin, with and without a neutral extension policy. The metering call sites
  are unchanged. A policy that fails or answers the wrong type stops the metered
  operation with an error that names the extension. A failing `record` keeps none
  of its writes, and provider spend already paid is written before the operation
  stops. A failing limit answer gives the community
  answer, which the policy receives read-only. `Plan.tier` is now a string, so a
  policy can name its own profiles, and `extension_api` exports the policy types,
  `Plan`, `CapacityProfile`, `Capability`, `EntitlementError`, `window_units_used`
  and `window_spend_usd`. The sample extension adds a starter profile used once, extra
  capacity in a table of its own (migration `sample_0003`) and 402 answers.
- API key scopes for extension operations. `api_key_scopes` maps operations of an
  extension to a community scope, so API keys that hold it may call them, and the public
  OpenAPI document lists them after the community operations. An operation that is not
  the extension's own, a community operation included, one of an internal router, a
  delete operation, an unknown scope or an operation two extensions open stops loading
  or startup. Without such a mapping the scopes, the answers to API keys and the public
  document stay as they were. The sample extension opens `GET /sample/notes` to keys
  with `research:read`.
- Model access for extensions. `model_access(session, ctx)` decides whether an account
  may choose the catalog's locked models and which `scope` `GET /models` reports;
  `GET /models` and the model choice of every chat, question, writing and analysis
  request follow it. It runs in a savepoint of the request's transaction, and a
  decision that fails or answers the wrong type keeps the locked models locked and
  leaves the request usable. Without it every model stays unlocked as before and no
  session is opened. The sample extension keeps locked models for its starter profile.
- Login gate and account creation hooks for extensions. `login_allowed(session, user)`
  can refuse a sign-in once the credentials are verified and before the second factor,
  and again before a session is issued after the second factor or an email
  confirmation; a refusal answers 403 with the code `login_refused`, issues no session
  and leaves challenges and tokens unspent, a wrong password or an unknown account keep
  their answers without asking it, and a check that fails refuses. `account_created(session,
  user, origin)` runs in the transaction that creates an account, after password and
  Google signups, the first-run setup, `six-community auth create-owner` and an owner
  adding a member, so an extension adds its rows with the account; a hook that fails
  rolls the creation back. Without them sign-in and account creation answer and store
  what they did. The sample extension keeps one row per account (migration
  `sample_0004`) and refuses an account whose access ended.
- Mail layout for extensions. `mail_layout(layout)` returns the HTML document of a
  community mail (password reset, signup verification, completed interview) from its
  parts, which the community escapes; the subject, the plain-text part and the texts stay
  the community's. A layout that fails, answers something other than a string or leaves
  out a part is logged and the community layout goes out instead. Without it every mail
  is byte for byte what the community rendered before, which a fixture pins.
  `extension_api` exports `MailLayout` and `community_mail_layout`, and the sample
  extension frames the mails with its own header and footer.
- Participant notices for extensions. The legal documents give the operator's part of
  every participant notice of a public survey or interview with
  `participant_notice(language, study_privacy_url) -> ParticipantNotice`: the platform
  privacy notice it links as `platform_privacy_url` and the paragraph that opens its
  section on processing by SixSentences, where an operator names its hosting, backups
  and erasure journal. `CommunityLegalDocuments` answers the study's own privacy notice
  and the community paragraph, so every notice is byte for byte what the community
  rendered before, which a fixture pins; a provider that implements `LegalDocuments`
  without subclassing it needs the method now. One that fails, answers another type or
  links a privacy notice outside HTTPS stops the notice with an error that names the
  extension, so no participant consents to a notice without the operator's part.
  `extension_api` exports `ParticipantNotice`, and the sample extension links an
  operator privacy notice and describes its hosting.
- `extension_api` exports `RateLimiterUnavailable`, which a shared rate limiter raises
  when it cannot decide, and `purge_unused_workspace(org_id, *, reason)`, which
  erases a workspace none of whose accounts ever signed in or held a session or an
  API key, as an account deletion does: extension rows first, then a journal entry
  under a reason an enabled extension declares, then the community purge, with
  files removed after the commit. It returns False and changes nothing for a used
  or missing workspace, so an extension can take back a workspace it created for
  someone who declined it, and a restore erases it again. An account older than
  `SIX_AUTH_TOKEN_RETENTION_DAYS` counts as used, since retention may have removed
  the record of its sessions.

### Changed

- Moved the setup of a Writer turn out of the 2,194-line `run_assistant_turn` in
  `services/api/src/sixsentences_server/writer/assistant/turn.py` into the new
  `writer/assistant/stages` package, the first step of breaking that function into stage
  functions. `stages/request.py` classifies the request (a local rewrite, a
  manuscript-only rewrite, research and dataset scope), narrows the linked datasets to
  that scope and answers a plain dataset-profile question from the saved statistics;
  `stages/context.py` builds the prompts and derives the contracts the request sets
  (template cleanup, required dataset reads, the visual outcome, named edit targets and
  the token budget). `stages/state.py` holds the frozen `WriterRequest`, the call's 20
  arguments and 5 request flags, and `WriterContext`, the 17 setup values, which carry
  them into the rest of the turn. Behaviour is unchanged: each of the 48 moved statements
  equals its original apart from reading the call's values as attributes, and the 72
  that stay read those values the same way, which a check of their syntax trees
  confirms. The setup statements the nested functions of the turn depend on stay in
  `run_assistant_turn` until a later change gives them a state object: the two receipt
  sets the tools fill, `try_completion` and the loop variables, eight of which nested
  functions rebind with `nonlocal`.
  `turn.py` shrinks from 2,319 to 2,126 lines. Tests patch `render_model_aware_context`
  in `writer.assistant.stages.context`, its only reader now.
- Moved the tool loop and the shared retrieval out of `answer_question`, which is now a
  short orchestration of the stages: validate the request, gather the context, open the
  turn, read shared URLs and plan the tools, run the rounds, finish. `stages/rounds.py`
  runs the rounds (decide, dispatch to a handler or retrieve) and returns the answer a
  handler ended the turn with; `stages/retrieval.py` runs searches, page reads and
  citation-graph lookups, including the read_webpage and citation_graph arguments that
  become the one query, records their findings and retries failed paper actions once a
  later step finds an open-access copy. Behaviour is unchanged: each moved statement
  equals its original apart from reading the turn's values as attributes, the loop exits
  of the retrieval return `STOP_ROUNDS` or `NEXT_ROUND`, and its end, where the round went
  on with the next one, returns `NEXT_ROUND`, which a check of their syntax trees
  confirms. `answer.py` shrinks from 296 to 112 lines. Tests patch `_execute_tool_live`
  and `_show_paper_step` in `chat.stages.retrieval` instead of `chat.answer`. New tests
  cover the retrieval exits no test reached: a page read or citation lookup without a
  target stops the rounds, a repeated citation lookup stops them, and a dry web search
  below the minimum number of searches goes on with the next round.
- Split the 5,232-line `services/api/src/sixsentences_server/writer/assistant.py` into
  the package `writer/assistant/` with 13 domain modules, layered so each imports only
  from those before it: `limits` (size budgets), `prompts` (system prompts), `intents`
  (what a request asks for), `replies` (reply and progress copy), `repair` (repair
  phases), `protocol` (the turn result and the reply contract), `structure` (sections,
  boilerplate and identity receipts), `edits` (checks of proposed edits and section
  deletion), `interviews` (interview attribution), `context` (prompt context),
  `project_tools` and `evidence_tools` (the agent's read-only tools) and `turn`, which
  holds `run_assistant_turn` whole until a later change breaks it up. Each of the 91
  top-level definitions moved unchanged, which a check of every definition's syntax
  tree and source text confirms. The package's `__init__.py` re-exports the public names
  callers imported (`run_assistant_turn`, `AssistantTurn`, `build_context`,
  `is_local_writer_edit_request`, `local_writer_project_context_chars`,
  `writer_selection_prompt` and `MAX_WRITER_EDITS`), so
  `from sixsentences_server.writer.assistant import run_assistant_turn` keeps working;
  code in this repository imports from the defining modules, and tests patch
  `render_model_aware_context` in `writer.assistant.turn`, its only reader.
- Moved the helpers of the live companion out of the 5,095-line
  `services/api/src/sixsentences_server/interviews/live.py` into the new
  `interviews/companion` package of 15 modules, layered so each imports only from those
  before it: `limits`, `hooks` (injected model pool factories and job enqueuers),
  `models` (request bodies and brainstorm results), `records` (timestamps, hashes,
  canonical JSON, write transactions and row locks), `access`, `sessions`, `payloads`,
  `transcripts`, `structural_terms`, `brainstorm`, `project_brainstorm`, `evidence`,
  `asks`, `project_documents` and `project_synthesis`. Each of the 124 moved top-level
  definitions is unchanged, which a check of every definition's syntax tree and source
  text confirms. `interviews/live.py` stays a module and keeps
  `install_live_companion_routes` whole until a later change breaks it up, together with
  `execute_live_companion_ask` and `_grounded_turn`, so `run_interview_agent`,
  `check_can_ask` and `begin_ai_action` are still read there at call time and patches of
  them on `sixsentences_server.interviews.live` keep working; it shrinks to 3,032 lines.
  `LIVE_ASK_MODEL_ID`, `terminalize_live_companion_ask`,
  `terminalize_project_brainstorm_synthesis` and `execute_project_brainstorm_synthesis`
  are imported from their defining modules. Routes and the OpenAPI document are
  unchanged. Tests patch `plan_for_org`, `MAX_BRAINSTORM_SEGMENTS`,
  `MAX_BRAINSTORM_TRANSCRIPT_CHARS` and `MAX_PROJECT_BRAINSTORM_INPUT_CHARS` in every
  module that reads them, and `_structure_project_brainstorm` in
  `interviews.companion.project_synthesis`.
- Split the 3,174-line `services/api/src/sixsentences_server/pipeline/ask.py` into the
  package `pipeline/ask/` with 12 domain modules, layered so each imports only from those
  before it: `limits` (source counts and text sizes), `intents` (what a question asks
  for), `prompts` (system prompts), `planning` (the plan step and its keyword fallback),
  `search` (queries, the quick search and the paper the reader opens), `library` (opening
  a paper from the workspace Library), `persistence` (cancellation, the finalization lock
  and stored sources), `attachments` (attached documents), `evidence` (the evidence parts
  of the answer prompt), `streaming` (the answer's live stream), `answer` (its language,
  the product answer and the calls sized to the budget) and `run`, which holds
  `execute_ask` whole until a later change breaks it up. Each of the 70 top-level
  definitions moved unchanged, which a check of every definition's syntax tree and source
  text confirms; the section comment on the plan step became the `planning` docstring.
  The package's `__init__.py` re-exports `execute_ask`, `AskPlan` and `ASK_SYSTEM`, so
  `from sixsentences_server.pipeline.ask import execute_ask` keeps working; code in this
  repository imports from the defining modules, and tests patch where a name is read:
  `_quick_search`, `_show_paper_step`, `_read_paper_step`, `_extract_data_table`,
  `_run_quick_answer_research_agent`, `verify_answer` and `_attached_documents` in
  `pipeline.ask.run`, `OpenAlexClient` and `ArxivClient` in `pipeline.ask.search`, and
  `table_extraction_cost` in `pipeline.ask.answer`. The warning for a missing AI model
  now logs as `sixsentences_server.pipeline.ask.run`, a child of the former logger name.
- Moved the decision at the start of each tool round out of `answer_question` into
  `stages/decision.py`. `decide_round` routes the round, applies the guarantees for
  explicit requests one rule at a time (search coverage, required sources, charts,
  citations, the reader, saving, claim checks, overview tables, workspace destinations),
  gates it and admits the tool; it returns the `ToolRound` the dispatch runs, or
  `STOP_ROUNDS` or `NEXT_ROUND` where a rule used to stop the rounds or go on with the
  next one. Behaviour is unchanged: each rule and the admission equal their former loop
  statements apart from reading the turn's values as attributes and those returns, the
  rest of the round reads the decided tool from the `ToolRound`, and a check of their
  syntax trees confirms it. `answer.py` shrinks from 832 to 296 lines. Tests patch
  `formulate_search_query` in `chat.stages.decision`, its only reader now. New tests check
  that a round decided as `NEXT_ROUND` leads to the next round and `STOP_ROUNDS` ends the
  rounds, and that a spent search budget or the web search ceiling goes on with the next
  round; no test reached those exits before.
- Moved the remaining 13 tool handlers that end a round out of the tool loop of
  `answer_question` and into `ROUND_HANDLERS`: paper handlers (read, cite, show, save
  and compare papers) in `stages/handlers/papers.py`, evidence handlers (claim checks,
  passage and Library searches, recalled searches) in `stages/handlers/evidence.py` and
  output handlers (exports, evidence tables, translations, charts) in
  `stages/handlers/outputs.py`. Behaviour is unchanged: each handler body equals its
  former block apart from reading the round's values as attributes and returning
  `NEXT_ROUND`, `STOP_ROUNDS` where the block continued or stopped, which a check of their
  syntax trees confirms; the 13 blocks stood directly after the dispatch, every one ended
  the round, and only the web reads and searches that continue into the shared retrieval
  code remain in the loop. `answer.py` shrinks from 1,275 to 832 lines. Tests patch
  `works_for_run` in the paper and output handler modules and `_show_paper_step` also in
  `chat.stages.handlers.papers`.
- Moved the first six tool handlers out of the tool loop of `answer_question`: table
  edits and PDF comments (`stages/handlers/edits.py`), follow-up choices, systematic
  search proposals, workspace destinations and clarification forms
  (`stages/handlers/interaction.py`). Each handler receives the turn's request, context,
  loop state and a frozen `ToolRound` and returns a `RoundOutcome`; the loop looks the
  tool up in `ROUND_HANDLERS` where the first of those blocks stood and continues, stops
  or returns the answer as the outcome says. Behaviour is unchanged: each handler body
  equals its former block apart from reading the round's values as attributes and
  returning `NEXT_ROUND`, `STOP_ROUNDS` or `RoundOutcome("break", answer=...)` where the
  block continued, stopped or returned, which a check of their syntax trees confirms;
  the tool names are distinct and every block ended the round, so the lookup selects the
  same code. `answer.py` shrinks from 1,555 to 1,275 lines.
- Moved the phase before the tool loop out of `answer_question`. `stages/opening.py`
  attributes the turn's model spend, stores and publishes the user message, returns the
  conversation history and reads the URLs the user shared; `stages/planning.py` settles
  the tool call limits in the frozen `ToolPlan`, runs the research agent ahead of the
  rounds and counts the rounds left. What the tool rounds accumulate (steps, found works,
  the narrowing tool menu, the web search budget and the decisions already made) now
  lives in `ToolLoopState`, the only mutable stage state; the loop reads and updates it
  there. Behaviour is unchanged: each moved statement equals its original apart from
  reading request, context, state and plan values as attributes, which a check of their
  syntax trees confirms, and the seven statements that only initialised the loop's values
  became the construction of `ToolLoopState` and its defaults. `answer.py` shrinks from
  1,789 to 1,555 lines. Tests patch `_run_quick_answer_research_agent` in
  `chat.stages.planning` and `_execute_tool_live` also in `chat.stages.opening`.
- Moved the setup of a chat turn out of `answer_question` into the `chat/stages`
  package. `stages/request.py` checks the call's arguments and settles their defaults
  into the `TurnRequest`; `stages/context.py` gathers the marked passage, the works and
  documents in play, what the question asks for and the tool menu that allows, and
  returns the `TurnContext` with that menu. `TurnContext` now holds the setup's 23
  values, none of which changes later; the conversation history and the evidence flag,
  which later phases compute, go to `finish_turn` as arguments. Behaviour is unchanged:
  each of the 78 statements from the start of `answer_question` to the end of its tool
  loop equals its original apart from reading the turn's values from those objects, which
  a check of their syntax trees confirms. `answer.py` shrinks from 2,079 to 1,789 lines.
  Tests patch `_context_works` in `chat.stages.context`.
- Moved the end of a chat turn out of the 2,560-line `answer_question` in
  `services/api/src/sixsentences_server/chat/answer.py` into the new `chat/stages`
  package, the first step of breaking that function into stage functions.
  `stages/synthesis.py` builds the answer prompt and now holds `CHAT_SYSTEM`,
  `stages/finish.py` writes, formats, checks and stores the answer, and
  `stages/state.py` holds the frozen `TurnRequest` and `TurnContext` that carry the
  turn's arguments and setup results into the stages. Behaviour is unchanged: each of
  the 88 moved statements equals its original apart from reading the turn's values from
  those objects, which a check of their syntax trees confirms, and the warning about a
  failed answer synthesis still comes from the logger `sixsentences_server.chat.answer`.
  `answer.py` shrinks from 2,874 to 2,079 lines. Tests patch `complete_public_answer`,
  `_split_evidence` and `verify_answer` in `chat.stages.finish` and import `CHAT_SYSTEM`
  from `chat.stages.synthesis`.
- Split the 10,605-line `services/api/src/sixsentences_server/chat/service.py` into 29
  domain modules. The chat package keeps the answer turn and the modules every part
  shares (`answer`, `types`, `turns`, `limits`, `work_ids`, `intents`,
  `public_web`, `model_json`); the rest sit in five subpackages, layered so each
  imports only from those before it: `discovery` (paper discovery topics,
  constraints and routing), `sources` (prompt context, reader focus, works and web
  pages), `editing` (editable resources, extracted tables and PDF annotations),
  `tools` (tool catalog, next-tool decision, execution, live steps, searches, paper
  steps and the quick-answer research pool) and `output` (evidence, answer text,
  claim checks and summaries). Each of the 282 top-level definitions moved
  unchanged, which a check of every definition's syntax tree and source text
  confirms; `answer.py` holds `answer_question` whole until a later change breaks it
  up. `chat/service.py` stays as a facade for the public chat API (`answer_question`,
  `summarize_completed_run`, `chat_history`, `ChatAnswer`, `ChatError` and the other
  public names callers imported), so
  `from sixsentences_server.chat.service import answer_question` keeps working; code
  in this repository imports from the defining modules, and tests patch a dependency
  in every chat module that reads it. The warning about a failed answer synthesis now
  comes from the logger `sixsentences_server.chat.answer`.
- The default chat, planner, vision and transcription model is Gemini 3.6 Flash
  (`gemini-3.6-flash`). Google retired `gemini-3.5-flash` on 2026-10-08 and has served
  its requests with 3.6 Flash since, so the label and tariff now name the model that
  answers: USD 0.75 / 3.75 per million input and output tokens through 2026-12-31 and
  1.50 / 7.50 from 2027-01-01 (previously priced at 1.50 / 9.00). Calls are priced at
  the tariff of their day in UTC; announced tariff changes live in
  `TARIFF_CHANGES_PER_MTOK`, and catalog weights use the tariff after every announced
  change, so Gemini 3.1 Pro Preview now weighs 4.0 / 2.7 of the default instead of 4/3.
- Retired model ids resolve to their successors wherever they were stored: chat model
  choices and run settings, queued figures and recordings, `SIX_FIGURE_MODEL` and
  `SIX_LLM_ROUTING` (`gemini-3.5-flash` to `gemini-3.6-flash`, `gemini-3.1-flash-image`
  to `gemini-nano-banana-3`, `gpt-5` to `gpt-6.2-sol`, `gpt-5-mini` to
  `gpt-6.1-terra`, `gpt-5-nano` to `gpt-6-luna`); a routing override with a retired
  id is logged once. The figure picker id `nano-banana-2` selects the Nano Banana 3
  fast mode, which replaces Nano Banana 2.
- The OpenAI adapter defaults to `gpt-6.1-terra` for screening and `gpt-6.2-sol` for
  synthesis, OpenAI's named replacements for `gpt-5-mini` and `gpt-5`, which OpenAI
  shut down on 2026-12-11. Requests send `max_completion_tokens`, which current OpenAI
  reasoning models require instead of `max_tokens`, and a low reasoning effort, and
  the adapter prices the new models (USD 1.00 / 5.00 and 2.00 / 10.00, doubled input
  and 1.5 times output above 272,000 prompt tokens). The adapter remains limited to
  explicitly public routes; workspace content still goes only to Gemini.
- Every workflow job is skipped when the repository variable
  `SIX_SKIP_COMMUNITY_WORKFLOWS` is `true`, so a downstream copy of this repository
  runs only its own workflows. Unset, as here and in forks, nothing changes. The copy
  marks each workflow it adds with the first line `# Downstream workflow:`, and the
  repository tests exempt only those files from requiring the switch.
- Build the released web image without an API or app origin, so the same image serves
  `http://localhost` and a TLS deployment instead of `http://localhost` only. The
  browser calls the API at `/api` on the address that served the page and links legal
  documents below `/legal` there, where `init-env.sh` puts them. A deployment that
  publishes its legal documents outside `/legal` keeps building its own web image.
- CI runs `deploy/community/smoke-services.sh` after the release rehearsal, which starts
  the services topology and sends one request per deployable through the gateway, and a
  `LaTeX compile service (Go)` job checks formatting, runs `go vet` and `go test -race`,
  builds the image and scans it with Trivy.
- The preflight requires `COMPOSE_PROFILES`. Environment files from earlier releases
  need one line; `COMPOSE_PROFILES=all-in-one` keeps the single API process.
- Split the 35,000-line `services/api/src/sixsentences_server/api/app.py` into one
  package per service (`identity`, `library`, `review`, `assistant`, `writing`,
  `datahub`, `studies`, `platform`) with 56 route modules and topic modules for the
  helpers that several services share. Paths, methods and handlers are unchanged:
  the route contract digest is identical and each of the 405 operations resolves to
  the same handler in the same order. Background tasks are registered by name with
  the module that owns them, and tests patch API dependencies with
  `tests/api_seams.py`. Seven helpers that nothing referenced were removed.
- Let one web image serve any origin. Without `NEXT_PUBLIC_SIX_API_URL` and
  `NEXT_PUBLIC_APP_URL`, the browser calls the API at `/api` on the address that served
  the page and links legal documents below a same-origin `NEXT_PUBLIC_LEGAL_BASE_URL`
  such as `/legal`; the Dockerfile accepts those empty origins and same-origin paths.
  Explicit values still take precedence, and `npm run dev` without them still reaches the
  API at `http://127.0.0.1:8000`. Without an app origin, Next.js composes social-preview
  image URLs from its local default.
- Set the web client in the typefaces of the hosted SixSentences app: Geist Sans for
  interface text, Geist Mono for code and labels, and Instrument Serif for display
  headings, in place of the system fonts and Georgia. Both families are OFL-1.1 and
  bundled at build time from the `geist` package and `public/fonts`, so `next build`
  needs no network access. The `font-serif` utility, used by 28 dialog and survey
  titles, now resolves to Instrument Serif as well.
- Set the covers and headings of the run and interview PDF reports in Instrument Serif
  instead of the built-in Times faces. The web image now ships `public/`, which the
  reports load the font files from; before, the image copied only the server bundle
  and static assets.
- Rework the settings dialog after the hosted app's layout: a profile card with role,
  language and sign-out; appearance cards; a workspace card with the member count and
  the server's health; a guided two-factor setup with QR code and a recovery-code sheet
  to copy or download; API key scope cards with creation, use and expiry dates; separate
  Zotero and Citavi cards with one card per connected library; webhook event chips; and
  a danger zone whose "delete all chats" is offered to owners only. The hosted billing,
  plan and usage parts are not included.
- Update the Python engine to httpx 0.29.0 and pydantic 2.14.4, with mypy 2.4.1, pytest
  9.2.0, Ruff 0.17.3 and hatchling 1.32.4, and the API to FastAPI 0.143.5, SQLAlchemy 2.1.5,
  Alembic 1.20.0 and uvicorn 0.54.0, together with the httpx and pydantic pins it shares
  with the engine. SQLAlchemy 2.1 no longer installs greenlet, which the API never used, and
  FastAPI 0.143 adds `opentelemetry-api`, which does nothing without a tracing provider.
- Update the web client to Next.js 16.5.0, React 19.3.1, Motion 13.4.4, Radix UI 1.8.1,
  lucide-react 1.86.0, TanStack Query 5.108.4 and `@react-pdf/renderer` 4.9.2, and the shadcn
  CLI to 4.24.1, which no longer installs the MCP SDK, Express and Hono. Tailwind CSS stays at
  4.3.3: from 4.3.4 on it loads the ES-module-only magic-string 1 through `require()`, which
  Node 22.9, the version CI tests and `engines` allows, cannot do, so `next build` fails there.
- Update the pinned workflow actions (setup-uv 10.4.2, setup-node 7.2.0, CodeQL 4.39.5,
  dependency-review 5.0.1, download-artifact 8.0.2 and the TruffleHog action 3.100.1) and the
  macOS Companion's Sparkle to 2.10.1, which requires macOS 12 where the Companion requires 14.
  The TruffleHog `action.yml` is unchanged between the two pins, and the scanner itself stays
  at the pinned 3.97.4.
- Update the API to FastAPI 0.165.2, pydantic-settings 2.16.4 and websockets 17.4, Ruff to
  0.17.6 in the engine and the API, and the engine's build backend to hatchling 1.33.0.
  Starlette stays at 1.6.0, the lowest version FastAPI now accepts. A required JSON body sent
  as `null` is now refused as the wrong type instead of as missing, still with 422, and the
  voice relay's connection to its provider closes with code 1011 instead of 1000 when the
  relay leaves it on an exception. FastAPI 0.165.2, one patch above the proposed 0.165.1, only
  adapts its request logging to opentelemetry-api 1.46, whose 1.46.0 release makes every
  request fail on 0.165.1; the lock keeps opentelemetry-api 1.45.2. DuckDB stays at 1.5.5:
  2.0 rewrites the Python client, so results stream and an open one owns its connection, and
  every connection starts an I/O pool of up to four threads per CPU core, while the API opens
  one in-memory connection per call. The engine and API pins move together, in one tested
  change.
- Update the web client to lucide-react 1.87.0, which redraws the Send and SendHorizontal
  icons of the send buttons. Motion stays at 13.4.4: 14.2 moves x, y and scale animations,
  which the chat, onboarding and timeline use, onto a new accelerated path that needed four
  fixes within a month, and no test renders an animation.
- Pin actions/upload-artifact 7.0.2 in all four steps that upload artifacts. The CI and
  tagged-release rehearsal evidence moves from 4.6.2, on Node 20, to the Node 24 line that the
  release candidate and the image evidence already used at 7.0.1. None of the steps sets the
  new `archive` input, so every artifact is still a zip under its name.
- A new version of a dependency no longer needs a rewritten `COMMUNITY_EXPORT_MANIFEST.json`.
  Under `services/api/` the manifest binds `pyproject.toml`, `Dockerfile` and `compose.yaml`
  without their pinned versions, image tags and image digests, and of `uv.lock`, which carries
  a digest for every package itself, only that it is there. A new dependency or another image
  still needs a new manifest.
- Dependabot also watches the images of the API, autoscaler and LaTeX services and the
  PostgreSQL and Caddy images in the Compose files. Minor and patch updates arrive in one
  pull request per package system, each on its own weekday, at least a week after their
  release. Security updates do not wait.

### Fixed

- A quick answer or chat answer that the output cap cut off is written again instead
  of being published as finished. Native Gemini counts thinking as output, so thinking
  could spend the cap and leave a single sentence that the run stored as a complete
  answer. `LLMResponse` now carries the provider's `finish_reason` (`MAX_TOKENS` on
  Gemini, `length` on OpenAI-compatible routes), and where a route reports none, an
  output count within 16 tokens of the cap counts as cut off. The repair is the same
  metered call as for other unusable answers; a cut-off answer stays the result only
  when no complete one follows, for instance when the question's budget cannot carry
  the repair. A quick answer's output cap rises from 1,300 to 2,048 tokens, so its
  projected cost, and the share it holds while optional steps run, grows by up to
  USD 0.0028 at the current Gemini 3.6 Flash tariff and USD 0.0056 from 2027-01-01.
  On a USD 0.05 question at the 2027 tariff, that can leave a requested comparison
  table too little room; it is then skipped and named below the answer.
- A quick answer on a tight question budget, such as a deployment's USD 0.05 per
  question, no longer fails after its research steps. The smallest useful answer, over
  three sources, is held while optional steps run: a comparison table, reading full
  texts, opening a paper, web research and a detailed workspace proposal each run only
  when their projected cost and what they add to the answer fit beside it. A step the
  user asked for competes only with sources beyond those three, so a requested table is
  built over as many candidates as fit; a step the planner added on its own competes
  with every source. The answer then draws on as many ranked sources as the budget left
  can carry over its exact prompt, attached documents and read full texts included, and
  the model is told when only the strongest of the retrieved sources are listed. When
  the budget refuses a call of the answer, such as the pricier route's fallback after an
  empty answer or the repair of an unusable one, the answer is sized once more for the
  pricier of its first two routes and written again; an answer that still cannot fit
  ends the question with a capacity message in the question's language instead of
  "Something went wrong". Skipped and early-stopped steps, and a claim check the budget
  refused, are named in one sentence in the answer's language below the answer. A
  refused second highlight pass keeps the paper's first highlights.
- A quick answer's `sources_considered` counts the sources given to the answer, with
  `sources_retrieved` for all the search returned, and capacity settles on the sources
  given to the answer; a workspace action that needed no answer reports none.
- A routed model that answers with no visible text gets a fallback for that call only;
  two such answers in a row set the route aside for the run, so a route that only
  answers emptily costs at most two calls. Invalid structured output, often JSON cut
  off at a short output cap, falls back for that call and never sets a route aside.
  Before, one empty answer of the default model moved every later call of the run to
  the premium model. The OpenAI-compatible routes say `empty_response` when every retry
  came back empty, keep `retry_exhausted` for invalid structured output as before, and
  now report what answered but rejected attempts cost, so the budget records it.
- The Live Companion and project brainstorm lanes name the default catalog model
  instead of `mistral-small-4`, which the private catalog does not contain and which
  fell back to the default silently while the usage ledger recorded the wrong model.
  A chat model id the catalog does not know still resolves to the default and is now
  logged.
- OpenRouter models whose reasoning is mandatory (Gemini 3.6 Flash, 3.8 Flash and 3.1
  Pro Preview) receive a supported low effort instead of the economical `none`; the
  special case named Gemini 3.7 Flash, which Google retired in favour of 3.8 Flash.
- Deleting a manuscript removes its SyncTeX file and its folder too; before, both stayed
  on disk after the PDF, assets and sources were gone.
- An account deletion whose files cannot be removed retries the removal and then keeps a
  content-free record of what is left next to the erasure journal, instead of only
  logging the failure. The answer is still a 500 that asks for operator attention;
  `six-community doctor` reports the record until `six-community-erasure retry-cleanup`
  has removed the files. A member's deletion handles its documents the same way.
- Stop chat turns that waited for themselves on PostgreSQL. The streamed interview chat,
  which the web app uses, and the streamed Writer chat on linked interview evidence locked
  their own agent turn row in the egress fence for the whole provider call, so the agent's
  first progress event, which updates that row from a second session, waited forever. The
  fence now checks the turn's lease without holding the row; the answer is still fenced
  before it is stored. After opening a paper, the non-streamed run chat waited for itself:
  its storage check locked the workspace row with `FOR UPDATE`, which also blocks the
  foreign key check of the model usage a second session records. Capacity, storage and
  member accounting lock the workspace row with `FOR NO KEY UPDATE` now, which still
  serializes the accounting but no longer blocks rows that only reference the workspace.
- A lock wait of the API on PostgreSQL fails after `SIX_DATABASE_LOCK_TIMEOUT_SECONDS`
  (120 by default, 0 for no limit), as SQLite's busy timeout already bounds waits there. A
  wait that PostgreSQL's deadlock detection cannot see no longer holds a connection and its
  locks forever.
- `POST /mcp` answers a body that is not JSON with a JSON-RPC parse error (`-32700`,
  HTTP 400) instead of HTTP 500.
- Make the API behave on PostgreSQL, which deployments run, as it does on the SQLite of the
  test suite. Two saves of the same paper, through Browser Capture or an upload, deadlocked:
  an upload took the PDF's checksum lock and locked its workspace row for the storage or
  capacity check before it waited for the Library lock, while a capture held that lock and
  then needed the checksum lock or inserted a row whose foreign key needed the workspace
  row. An upload now takes the Library lock, and for a PDF its checksum lock, before
  anything else. A run's evidence graph answered HTTP 500 because `SELECT DISTINCT`
  compared the JSON payload of its works, and PostgreSQL has no equality operator for
  `json`; it selects the run's works by id now and lists works without a year last, as
  SQLite does. The Library's web-source search read a backslash in the search text as an
  escape character; it matches backslashes, `%` and `_` literally now.
- Store text on PostgreSQL that SQLite already accepted. A NUL character, which a PDF title,
  an extracted text or a JSON request value can carry, failed every write and lookup with
  HTTP 500; PostgreSQL now receives bound text without it. Values built from bounded parts
  or copied from a wider column overflowed their `VARCHAR` column and failed the request:
  the file name of a photographed upload in the capacity ledger, a license text that names
  no known license, Writer snapshot notes and the titles of retargeted documents and
  slides, an import label as run provenance, interview titles taken from a study, a live
  session or a file name, numbered participant labels, dataset names taken from a survey
  title or a file name, connector import labels and the workspace name taken from a long
  email address. They are cut to fit their column now. A webhook secret, a screening
  decision's work id and a voice turn offset that cannot be stored are refused with 422.
- CI runs the whole API suite on the PostgreSQL 16 image of `compose.yaml` as well, in four
  shards (`Application API tests on PostgreSQL`). The tests that assumed SQLite are
  portable: reads without `ORDER BY`, child rows flushed before their parents, a comparison
  of JSON values in SQL, a `PRAGMA` statement, a file-level SQLite backup, and a simulated
  transcript edit that waited for a row lock its own request held.
- Behind another reverse proxy the API rate limited all clients as one, because the gateway
  replaced the forwarded client address with the proxy's. `SIX_TRUSTED_PROXIES` names the
  proxies whose forwarded address the gateway keeps; unset, client-sent headers stay ignored.
- The API checks account notices against `SIX_TERMS_VERSION`, `SIX_PRIVACY_VERSION`
  and `SIX_DPA_VERSION` instead of the fixed `community-operator-v1`, and
  `GET /auth/signup-status` names the versions in use, which the web client now
  sends at signup instead of the values built into its image; a deployment that
  published other versions could not register anyone while acceptance was enforced.
  Compose passes the three values to every API service, and unset values keep
  `community-operator-v1`. A version has at most 32 characters, the length the
  account columns store: the API refuses to start with a longer one, and the
  preflight and the web image build now say so before that. Upgrading: accounts
  recorded `community-operator-v1` whatever these variables said, so a deployment
  that set them to other values asks every account to accept again (HTTP 428 while
  `SIX_ENFORCE_LEGAL_ACCEPTANCE` is on, for the agreement until each workspace's
  owner accepts). Set them to `community-operator-v1` to keep the recorded
  acceptances; API processes log a warning at startup while most accounts hold
  another version than the one in use.
- Sharded API test runs in one working tree no longer fail while pytest collects.
  Test modules build the application, and with it the default SQLite database under
  `./data`, during collection, so two `--shard-count` processes created that database
  at the same moment unless each was given its own `SIX_DATA_DIR`. Every pytest
  process now gets a data directory of its own unless `SIX_DATA_DIR` names one, and
  removes it when it ends.
- `six-community doctor` reported the tables of an enabled extension as missing when the
  extension keeps them in a schema of its own, as an extension on PostgreSQL may. It now
  looks for each table in its schema and names a missing one with the schema; a schema
  the database does not have counts as holding none of its tables.
- The web test suite passes on machines with a German or other non-English locale; the
  writer selection test expected the English thousands separator.
- Point the self-hosting commands at the services topology. The guides still ran
  `doctor` with `exec api`, created owners with `run --rm api` and read logs of `api
  worker`, which the default `services` profile does not run; they now use the `ops`
  container, read every service's logs and describe the per-lane workers.
- `backup.sh` stops a service that runs several replicas. It inspected the container ids
  of all replicas as one name, took the service for stopped and backed up while it ran.
- Show which password rule the server applied. Setup, registration and password changes
  answered a rejected password with "That didn't work with the current input"; they now
  name the rule, for example "do not use your name or email address". Only the server's
  four fixed rules are shown; any other text stays behind the generic message.
- Verify releases against `SomnaiseResearch/sixsentences`. The release bundle check still
  expected the image source and release repository of the old `SixSentences` organization,
  while the workflows label and publish under the renamed one, so the next release would
  have failed verification. Repository, badge, citation, package, governance and issue links
  point at the renamed organization as well, so they no longer depend on GitHub's redirect
  from a name that someone else could register.
- Keep the API test suite offline. Upload, paper chat, agent tool and voice relay tests
  sent real requests to OpenAlex, arXiv and the Gemini API from every run, waited through
  provider retries and depended on the providers' answers. An autouse fixture now refuses
  every request that would leave the machine with HTTP 403, which the code under test
  already handles as a provider refusal; the suite runs about a third faster.
- Keep local backups where their user can write them. `init-env.sh --local` set
  `SIX_BACKUP_DIR` to `/var/backups/sixsentences-community`, which an ordinary macOS or
  Linux account cannot create, so `make backup` failed on a local workspace. Local mode
  now proposes `~/sixsentences-backups`; TLS deployments keep `/var/backups`.
- Connect spoken interviews behind the reference proxy. The browser refused every API
  address with a path, so with the API at `/api`, as `init-env.sh` configures it, the
  audio relay never connected. The relay socket now keeps the API's path prefix and,
  for an API on the page's own origin, uses that origin. The one-use ticket still goes
  only to that origin and the exact relay route the server names, never to a host or
  path taken from the response.
- Leave out legal links that lead nowhere in a local workspace. `init-env.sh --local`
  points the legal-document location at `http://localhost/legal`, which nothing
  serves, so the sign-in footer, the public page footers, the settings legal section and
  several privacy links ended in a 404. When that location is a loopback address the
  client now omits this navigation, and the settings say that the local workspace
  publishes no legal documents. Registration and a required terms or processing
  agreement acceptance keep their links, so a confirmation the API demands can still be
  completed.
- Back off the run chat's history polling after failed requests. While a turn was
  active the page requested `/runs/{id}/chat` every 700 ms, and each request cancelled
  the previous one's retry, so a failing or unreachable API received a request every
  700 ms until the turn ended. Requests still start every 700 ms while they succeed, but
  never before the previous one has settled; after each consecutive failure the wait
  doubles up to 10 seconds and returns to 700 ms on the first success.
- Keep the web client working when it is opened over plain HTTP on a LAN address.
  Browsers offer `crypto.randomUUID` only in secure contexts, so adding a survey
  question or pinboard note, queueing or sending an assistant message, starting a paper
  enrichment and opening a shared manuscript for review threw there. One helper now
  falls back to the same version 4 UUID from `crypto.getRandomValues`, and replaces the
  three local fallbacks that used `Math.random`.
- Pull the released images from `ghcr.io/somnaiseresearch`, where they moved when the
  GitHub organization was renamed. The old `ghcr.io/sixsentences` path now answers
  "denied", so the upgrade rehearsal failed for every pull request. The digests are
  unchanged; CI, the release workflows, the baseline contract and the documentation
  now name the new path.
- Make `make up` work on a fresh checkout. The api, worker and migrate services
  each built the same `sixsentences-community-api:local` image, and current Compose
  releases build them in parallel and fail with "image already exists". Only the api
  service builds the image now; worker and migrate run the image it produced.
- Keep a local workspace on this machine and let its single user in directly.
  `init-env.sh --local` writes `SIX_BIND_ADDRESS=127.0.0.1`, which the proxy's
  published ports now honor, and `SIX_ENFORCE_LEGAL_ACCEPTANCE=false`, because the
  only person signing in is the operator. The preflight refuses a non-loopback bind
  address in local mode. TLS deployments keep listening on every interface and keep
  the acceptance gate; existing environment files behave as before.
- Signing out now revokes the session on the server. The web app cleared its token
  but never called `POST /auth/logout`, so the token stayed valid until it expired.
- Give the voice-relay tests ten seconds, named `HANG_GUARD_SECONDS`, to see the relay
  finish instead of one or two. The cancellation tests cancel the relay and then wait
  for its shielded cleanup, which on a runner at half speed took longer than the second
  they allowed and failed a pull request that did not touch the relay (#152). None of
  these waits measures latency: the relay's own deadlines are the limits each test
  passes in, and those are unchanged.
- Flag only retractions in the community API's retraction check. The API's copy of the
  Retraction Watch loader counted every row of the dataset, so a paper that was only
  corrected, or carried an expression of concern or a reinstatement notice, was flagged
  as retracted, ranked down, and reported by the living-review monitor. It now keeps
  only `RetractionNature` "Retraction", as the engine's loader already did.
- Report how old the cached Retraction Watch data is. `load_retractions()` returns the
  retracted DOIs with the time the cache was written, so a "no retractions found" can be
  told apart from one checked against a six-month-old copy: `describe()` gives
  "retraction data downloaded 2026-03-02 (195 days ago)" and adds a note past 30 days.
  A missing cache reads as missing, not as an empty list. Age never fails the check, so
  it keeps working offline.
- Explain a refused XLSX workbook in terms of the file and say what to do about it,
  instead of naming OOXML parts: a damaged workbook is to be saved again from Excel or
  LibreOffice, and a first worksheet kept in another file is to be copied in as values.
  Workbooks whose cells link to other workbooks were never refused; they import the
  values the links last showed, and a test now pins that.
- Accept uploaded PDFs that carry only an owner password, as publisher PDFs that
  restrict printing or copying usually do: they open with the empty user password
  and their text is extracted. A PDF that needs a password to open is still
  refused, no other password is tried, and page limits and page-tree checks still
  apply. A file whose content this server cannot decrypt (AES without a pypdf
  crypto backend) is refused as encrypted instead of as structurally invalid.
- Distinguish voice-provider disconnects, failed handshakes and refused redirects
  from internal relay failures with fixed operator diagnostics. Public session-end
  reasons, settlement and the no-redirect credential boundary remain unchanged.
- Reject filesystem-root and checkout-contained self-host backup destinations
  after resolving existing directory links and parent components, without
  creating directories or changing permissions during preflight. Use the same
  physical directory semantics when hashing backups and locating a restore.
- Reject conflicting inherited values and ambiguous environment-file syntax
  for self-host preflight settings, including disabled feature prerequisites,
  and redact Compose validation diagnostics. Document the literal configuration
  contract while preserving release-image overrides.
- Honor the explicit environment-file argument in the self-hosted backup
  command and its Makefile shortcut, including paths with spaces. Reject empty
  or extra arguments before preflight, while preserving the existing optional
  environment-variable and checkout-default selection.
- Extract article HTML with the HTML parser instead of the weak JATS/XML
  heuristic, preserving explicit XML and entity protections. Missing-MIME
  HTML roots now yield text sidecars without changing PDF landing-page policy;
  known HTML parser input errors fail closed without keeping partial text.
- Resolve complete legacy arXiv identifiers from explicit labels and canonical
  links in uploaded PDFs. Preserve label priority, remove supported legacy
  subject-class/version decorations, and reject truncated or malformed tokens
  before metadata lookup. Modern IDs remain supported; extraction is not proof
  of historical validity or article availability.
- Preserve parenthesized DOI suffixes when resolving uploaded PDFs, including
  suffix text after a closing parenthesis. Do not resolve an identifier prefix
  cut off by the bounded metadata scan. Contextual prose-wrapper handling remains
  a candidate-extraction heuristic, not full DOI validation.
- Keep files dropped in the Data Hub import dialog staged until confirmation;
  modal drops no longer trigger the page's immediate import action. Direct
  page and dataset-card imports remain available when no dialog is open.
- Preserve library search results matched by the server against authors, DOI,
  abstracts and grouped source metadata, while retaining collection filters
  and sorting in the web client.
- Accept a recovery code when turning off two-factor authentication. The code field
  kept digits only, so `XXXX-XXXX-XXXX-XXXX` recovery codes could not be entered.
  Settings can now also replace the recovery codes.
- Offer only the Member and Owner roles when adding a team member; the API always
  rejected the Reviewer role the form offered.
- Show revoked API keys as revoked instead of under "Active keys", where revoking them
  again failed.
- Give Citavi connections an import for new project exports and RIS, BibTeX and EndNote
  downloads instead of a Sync button that the API always refused.
- Close the confirmation after an integration is removed; it stayed open.
- Show members that webhooks are owner-only instead of "No webhooks configured", which
  hid the refused request.

### Security

- Build the API image on the current `python:3.12-slim`, whose `perl-base`
  5.40.1-6+deb13u1 fixes CVE-2026-13221, CVE-2026-42496 and CVE-2026-8376; the
  previously pinned base carried the vulnerable 5.40.1-6.
- Ship the web runtime image without npm, npx, Yarn and Corepack. The standalone
  server only needs node, and the npm bundled with `node:22-alpine` carried
  `cross-spawn` 7.0.6 (CVE-2026-137199, critical), which failed the image scan for
  every pull request. The build stages keep their package managers, and the lockfile
  now resolves `cross-spawn` 7.1.2 for the build tooling.

- Lock certifi 2026.10.19 and Pillow 13.0.0, past GHSA-6q48-6c7w-9gw2 (certifi bundled emSign
  root certificates that were compromised) and CVE-2026-112403 (Pillow). Both failed the
  dependency and container scans for every change.
- Lock pypdf 6.21.4, past the 18 advisories against 6.19.0 published between 2026-10-21 and
  2026-10-30, among them GHSA-5849-834g-hvw5, GHSA-cggf-277g-3q54 and GHSA-62m5-6wh8-28x7;
  the API parses uploaded PDFs with it. Since 6.21.3 pypdf counts the pages of a decrypted
  file from its validated page tree, so a PDF with only an owner password whose tree holds no
  page is refused with "the PDF does not contain any pages", the answer the same file gets
  without encryption, instead of as structurally invalid.
- Lock opentelemetry-api 1.45.2 (GHSA-mf5v-w3w3-f6cg, GHSA-xcq7-p3pf-p88h), which FastAPI now
  requires, and Mako 1.4.2 (GHSA-5639-2j2p-m4mx, Windows only), which Alembic requires.
- Raise the web override for sharp from 0.35.4 to 0.35.6, past GHSA-wq5f-xc86-pv6w in its
  bundled librsvg; the exact 0.35.4 had also held sharp below the 0.35.5 that Next.js asked
  for. Pin source-map-js 1.2.2 (GHSA-68fv-2mgg-jv7q). `npm audit --omit=dev` reported both as
  high and now reports nothing, and the full `npm audit` is clean as well after updates to
  undici, ip-address 10.7.7, systeminformation, fast-uri, brace-expansion, minimatch,
  postcss-selector-parser and zod in the build and development tools.
- Lock FastAPI 0.165.2, past GHSA-f56c-v883-vx8r (high): before 0.163.2, FastAPI scanned all
  query parameters of a request once for every distinct name in it, so a request with many
  parameters could block a worker's event loop. The advisory is published only in the
  FastAPI repository, so `pip-audit` does not report it.
- Lock websockets 17.4, past GHSA-6m5v-9gmr-5665 (medium): `recv()` buffered a fragmented
  message of empty frames without limit and now refuses more than 4096 fragments. The voice
  relay reads its provider connection through it. This advisory, too, is published only in
  the project's repository.

## [0.2.0-alpha.4] - 2026-10-01

### Fixed

- Orchestrate source and image evidence in one release workflow: prepare and
  validate the complete draft inventory before publishing the immutable release.
  This addresses #185 without overwriting images, clobbering assets or disabling
  release protection. Application logic and migrations are unchanged.
- Update the API's runtime PDF parser from pypdf 6.18.1 to 6.19.0 for three
  denial-of-service advisories. The specific vulnerable features are not used
  by the current API, but it processes untrusted PDFs. No other canonical
  third-party dependency versions change; see the dated dependency triage.
- Preserve the published alpha.3 source/Python release and its successful image
  builds, scans and isolated drill. GitHub rejected its later image-evidence
  upload because the release was already immutable; those assets remain absent.
  Alpha.4 must pass its own complete publication and verification gates.

## [0.2.0-alpha.3] - 2026-10-01

### Fixed

- Accept BuildKit's exact SLSA v1 provenance format when validating published
  container evidence, while preserving strict schema, digest, OCI source/tag
  and runtime-receipt checks. No application behavior, migration or third-party
  dependency version changes are included.
- Keep the published alpha.2 source release and Python artifacts valid and
  unchanged. Its image builds, scans and isolated drill passed, but provenance
  metadata validation prevented image-evidence publication; existing image tags
  are not overwritten. Alpha.3 uses new immutable tags and requires fresh evidence.

## [0.2.0-alpha.2] - 2026-10-01

### Added

- Persistent pinboard resizing, compact mobile editing and a no-write action
  to recover notes obscured by the composer. Old clients preserve saved sizes;
  downgrade compatibility is documented in the self-hosting guide.
- Required provider-free Compose startup, released-image upgrade and isolated
  restore rehearsal, including authenticated post-backup account-erasure replay
  and pre-upgrade snapshot rollback under the pinned prior API. Published image
  SBOM/provenance/checksum receipts require the same runtime checks by digest.

- A personal research pinboard on the workspace homepage: coloured notes, cards
  and circles with editable text, draggable or keyboard-controlled positions,
  responsive layouts and revision-bound autosave. Notes are creator-private,
  participate in account export/erasure, and are never implicit AI context.
  Self-hosted upgrades add the `20260928_0003` database migration; see the API
  README for its additive upgrade and destructive downgrade boundary.
- `sixsentences --version` and `six-community --version` report the installed
  version of each command-line tool.
- Every `sixsentences` subcommand accepts `--output PATH`. A file receives
  exactly the bytes stdout would have received, and is written only after the
  command succeeds.
- `six-community doctor --json` emits one object per check — `name`, `state` and
  `detail` — as the whole of standard output, so a deployment can be monitored
  rather than read. The exit code is unchanged in both modes.
- `sixsentences query --target central` translates a query for Cochrane CENTRAL,
  as searched in the Cochrane Library Search Manager. Every term carries a field
  label (`:ti,ab,kw` when the query names no field), `NOT` is written between its
  operands, and a literal the Search Manager would read as syntax is refused
  rather than rewritten. A query CENTRAL cannot express still translates for the
  other targets.

### Changed

- Update Next.js to 16.3.8 and repair an embedded Python syntax error in the
  self-hosted erasure-journal restore selector, covered by a compile regression.
- Replace the baseline migration's PostgreSQL-invalid Boolean default `0` with
  `sa.false()`. The alpha.1-schema upgrade rehearsal records this single-literal
  compatibility bootstrap and its original/corrected hashes; it does not
  misrepresent the unmodified historical installer as functional.
- Remove the API/worker readiness cycle during fresh startup and backup/restore.
  The optional literature corpus no longer blocks the wider workspace; actual
  database, storage, queue and live-worker health remain required. The immutable
  prior API receives an explicitly recorded synthetic corpus in upgrade tests;
  the fresh candidate is checked without one.
- Verify and select recovery journals as the ordinary API user, streaming
  host-owned staging bytes into private temporary files instead of inaccessible
  root-only container reads. Shutdown failures now stop restore before state
  replacement; authenticated journal and permission checks remain fail-closed.

- The server package reads its version from the installed distribution metadata
  instead of a second literal in `sixsentences_server/__init__.py`.
- `sixsentences prisma --format svg --output PATH` now ends the file with a
  newline, like every other written result.

### Fixed

- Participant-facing screens now declare the language they are written in: the
  participant information, the talk page, the voice and text interview screens,
  and the terms re-acceptance and privacy-update notices carry `lang="de"` or
  `lang="en"` from the study's or account's language. The document itself stays
  `lang="en"`, so a German screen is no longer read aloud with English
  pronunciation or offered for translation from English.

## [0.2.0-alpha.1] - 2026-09-14

### Added

- A self-hostable FastAPI application service with database migrations,
  background workers, authentication, mail delivery, and the API contracts used
  by the open web workspace.
- Community workflows for projects, literature discovery and review, research
  data, figures, surveys, text and spoken interviews, knowledge, brainstorming,
  and manuscript writing.
- Self-hostable browser-capture and macOS Companion source with deployment-bound
  origins, contract tests, and explicit distribution boundaries.
- Source and tests for the macOS Companion, including local Apple Speech for
  spoken interviews and brainstorming, native paper chat, explicit self-hosted
  origin binding, and account-data purge on disconnect.
- A PostgreSQL, API, worker, web, and Caddy reference deployment with generated
  local secrets, fail-closed preflight validation, backup, restore, and
  authenticated erasure-journal replay.
- Operator-configurable scholarly-metadata, model, web-search, speech, mail, and
  document-parser integrations with explicit processing and budget controls.
- Full application CI, source and configuration security scanning, container
  build validation, and release provenance/SBOM automation.

### Changed

- Reframed the repository from an engine plus inspectable client snapshot into
  the complete SixSentences community application.
- Updated contribution, governance, security, self-hosting, and release policy
  for the full application stack.

### Boundaries

- Billing, checkout, subscriptions, commercial-plan enforcement, hosted-service
  administration, the production deployment, and the marketing website remain
  separately operated and are not included.
- No provider credential, production configuration, customer data, participant
  data, backup, private prompt, proprietary corpus, signed native binary,
  signing identity, notarization credential, or update feed is distributed.

## [0.1.0-alpha.1] - 2026-09-12

### Added

- Boolean query parsing and transparent compilation for DuckDB, OpenAlex,
  PubMed, Scopus, Web of Science, and IEEE Xplore.
- A builder and verifier for caller-owned, checksummed DuckDB/Parquet corpora.
- Conservative DOI deduplication and non-destructive companion-report links.
- Decomposed ranking, citation snowballing, query-expansion validation, and
  capture-frequency coverage estimation.
- Screening calibration, reviewer-overlap assessment, source-quote matching,
  and method profiles.
- Caller-supplied PRISMA flow and PRISMA-S-style search-record rendering.
- Bounded CSV, TSV, JSON, and XLSX import with complete deterministic profiles.
- Typed missingness, descriptive, grouped-summary, Pearson-correlation, and
  DerSimonian-Laird random-effects analysis recipes.
- Typed Python library and command-line interfaces for Python 3.12 and newer.
- A sanitized Next.js research-workspace client covering literature, library,
  projects, data, figures, surveys, interviews, knowledge, brainstorming, and
  manuscript interfaces.
- Typed browser-side API contracts, streaming progress, provenance displays,
  responsive workspace layouts, and focused web-client tests.

### Boundaries

- The web client requires a separately supplied compatible API; the Python
  package is not that API and the release is not a complete self-hosting stack.
- The marketing site, hosted SaaS backend, billing, pricing, administration,
  operations, browser extension, and macOS companion are not included.

### Security

- Distribution boundaries exclude backend and operator code, credentials,
  production artifacts, private configuration, customer data, and proprietary
  datasets.

[Unreleased]: https://github.com/SixSentences/sixsentences/compare/v0.2.0-alpha.4...HEAD
[0.2.0-alpha.4]: https://github.com/SixSentences/sixsentences/releases/tag/v0.2.0-alpha.4
[0.2.0-alpha.3]: https://github.com/SixSentences/sixsentences/releases/tag/v0.2.0-alpha.3
[0.2.0-alpha.2]: https://github.com/SixSentences/sixsentences/releases/tag/v0.2.0-alpha.2
[0.2.0-alpha.1]: https://github.com/SixSentences/sixsentences/releases/tag/v0.2.0-alpha.1
[0.1.0-alpha.1]: https://github.com/SixSentences/sixsentences/releases/tag/v0.1.0-alpha.1
