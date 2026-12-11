# Self-hosting SixSentences

This is the small reference deployment for one community installation. It runs
PostgreSQL, the API services and background workers (see [Topology](#topology)),
a LaTeX compile service, the open web client and Caddy. PostgreSQL remains only on
an internal backend network. The API publishes no host port and Caddy reaches it
over that backend; the API services and workers also use a separate outbound
network for operator-selected providers, which the LaTeX service uses to download
TeX packages into its cache volume. Caddy is the only public service.

The deployment creates no account with any SixSentences-operated service. Mail,
scholarly metadata, model processing, speech processing and optional document
extraction use only endpoints and credentials supplied by the operator.

## Requirements

- Docker Engine with Docker Compose 2.33.1 or newer;
- at least 4 GiB RAM plus space for the database, documents and backups;
- for internet deployment, one DNS name pointing to the host and inbound TCP
  ports 80/443 plus UDP 443;
- an SMTP account before enabling public registration; and
- reviewed privacy information and provider terms before enabling any external
  PubMed, model, web-search or spoken-interview processing.

## Quick start

One command writes a private local configuration, runs the preflight below,
starts the stack health-gated, and creates the first account:

```console
make up
```

It runs `quickstart.sh`, which is exactly the documented sequence with a health
gate and the owner prompt attached; every step can still be run by hand. The
same script serves a public deployment:

```console
bash deploy/community/quickstart.sh --domain research.example.org
```

An existing environment file is reused, never overwritten, so re-running the
script is a safe way to restart a deployment after a configuration change.

The workspace starts without downloading a literature corpus or contacting a
model provider. Corpus-dependent literature searches remain unavailable until
the operator imports a corpus; its status remains visible in operator diagnostics.
API readiness requires the database, storage, queue and a live background worker.
API services and workers start after migration without waiting on each other or
on the LaTeX service. Writer compiles, interview reports and SyncTeX lookups run
in the LaTeX service; the API image carries no TeX toolchain, so a stopped LaTeX
service makes compiles fail with a clear message and leaves everything else
working.

After the unified release workflow checks and attaches `IMAGE_DIGESTS` and its
runtime evidence before publication, a release supplies an API image and a web
image.
Pointing the deployment at them replaces the longest step of a first start:

```console
RELEASE=v0.2.0-alpha.4  # use a published release with IMAGE_DIGESTS attached
export SIX_API_IMAGE=ghcr.io/somnaiseresearch/community-api:$RELEASE
export SIX_WEB_IMAGE=ghcr.io/somnaiseresearch/community-web:$RELEASE-localhost
bash deploy/community/quickstart.sh --pull
```

Releases do not publish a LaTeX service image yet, so the first start also builds
`services/latex` from this checkout.

Web images released after v0.2.0-alpha.4 carry no origin, so the same image
serves a local and a TLS deployment. The browser calls the API at `/api` on the
address that served the page, where Caddy proxies it, and links legal documents
below `/legal` there, the location `init-env.sh` writes into
`SIX_LEGAL_BASE_URL`. A deployment that publishes its legal documents anywhere
else builds its own web image. Earlier releases serve `http://localhost` only.

## Checking a running deployment

The preflight proves a configuration is consistent before the stack starts.
Afterwards, one command reports what each part can actually do — whether the
database carries its tables, whether documents can be written, whether the
configured mail host accepts a session, and which optional features are off and
why:

```console
docker compose --env-file .env.selfhost run --rm --no-deps ops six-community doctor
```

A feature that is switched off is reported as off rather than as broken, and no
configured secret appears in the output, so the result can be pasted into an
issue. `quickstart.sh` runs it once after the stack starts.

To watch the same answers from a monitor rather than read them, add `--json`:

```console
docker compose --env-file .env.selfhost run --rm --no-deps ops six-community doctor --json
```

That prints one object per check — `name`, `state` (`ok`, `off` or `failed`) and
`detail` — as the whole of standard output, and nothing else, so it can be piped
straight into a parser. The exit code is the same in both modes: non-zero when
any check failed. Those three field names are a stable interface; alerting on
them is safe.

## First account

Public registration stays off until mail is configured, so the first account is
created on the command line — `quickstart.sh` prompts for it, and it can be run
again at any time:

```console
docker compose --env-file .env.selfhost run --rm ops \
  six-community auth create-owner --email you@example.org --org "My Lab"
```

The password is prompted twice and is never accepted as a flag, so it reaches
neither a shell history nor a process list.

## Production TLS setup

Generate a private configuration without printing its secrets:

```console
bash deploy/community/init-env.sh --domain research.example.org
chmod 600 .env.selfhost
```

Edit `.env.selfhost` and replace the example sender, legal-document location,
metadata contact and optional provider settings. Keep registration and spoken
interviews disabled until their respective mail and processing prerequisites
are complete. The three generated secrets serve different purposes and must
not be copied between fields.

Run the fail-closed check, then build and start:

```console
bash deploy/community/preflight.sh .env.selfhost
docker compose --env-file .env.selfhost build
docker compose --env-file .env.selfhost up --detach --wait
```

Caddy obtains and renews public certificates automatically. A web image built
from source bakes `SIX_PUBLIC_ORIGIN`, `SIX_PUBLIC_API_URL` and
`SIX_LEGAL_BASE_URL` into the client; changing one of them requires rebuilding
it, while a released web image needs no rebuild. The public API lives below
`/api`, while all other paths go to the web client.

Behind another reverse proxy or load balancer that terminates TLS, set
`SIX_TRUSTED_PROXIES` to that proxy's addresses (CIDR ranges, or
`private_ranges` when the gateway is reachable only through it). The gateway
then takes the client address from that proxy's `X-Forwarded-For` header and
passes exactly that address to the API, so rate limits stay per client instead
of applying to the proxy as a whole. Unset, only direct connections count and
any `X-Forwarded-For` sent by a client is ignored.

### Configuration precedence

Keep checked settings in the selected environment file, in the literal
`KEY=value` format generated by `init-env.sh`. Preflight rejects a different
exported shell value, even for a feature that is currently disabled. Unset the
named override or update the file before retrying; never paste secrets into an
issue. Run preflight and deployment with the same file and shell environment.

All assignments must use unindented ASCII names and `KEY=value` syntax, one
assignment per physical line. Multiline values are rejected so a quoted value
cannot hide another setting from Compose while leaving it visible to a helper.
Blank lines and full-line comments remain supported.

The stricter literal-value contract covers deployment mode and the local HTTP
exception; the site, public and legal URLs; the three generated keys and backup
directory; signup,
verification, SMTP host and sender; the spoken-interview switch, Gemini
confirmation and key; and the PubMed switch, contact and key. Each must have
exactly one printable-ASCII `KEY=value` line: no quotes, interpolation, escapes,
inline comments or surrounding whitespace. Empty optional values, CRLF line
endings and internal spaces in a backup path are supported.

Unchanged shell values are allowed, as are the documented `SIX_API_IMAGE` and
`SIX_WEB_IMAGE` overrides. Other settings, such as `SIX_SMTP_PASSWORD`, retain
single-line Compose quoting and interpolation. Compose validation errors are
redacted because its diagnostic output can include configured credentials.

Inspect state without exposing secret values:

```console
docker compose --env-file .env.selfhost ps
docker compose --env-file .env.selfhost logs --tail 100
curl --fail https://research.example.org/api/health/ready
```

## Topology

`init-env.sh` writes `COMPOSE_PROFILES=services`: one container per API service
(identity, library, research, writing, datahub, studies, platform) and three
workers (chat, research, background), about 1.2 GB of memory at idle. Set
`COMPOSE_PROFILES=all-in-one` for one API process and one worker, about 0.3 GB;
the gateway configuration is the same in both. An environment file from an earlier
release has no profile, and the preflight asks you to choose one:
`COMPOSE_PROFILES=all-in-one` keeps the previous single API process.

One-off commands run in the `ops` container, for example
`docker compose --env-file .env.selfhost run --rm ops six-community doctor`.
See [docs/ARCHITECTURE.md](../../docs/ARCHITECTURE.md) for scaling.

### Automatic scaling

`COMPOSE_PROFILES=services,autoscale` adds the autoscaler, which adds replicas of
the API services when their CPU load rises and of the workers when jobs queue
up, and removes them again when the load has stayed low for five minutes. The
preflight accepts `autoscale` only together with `services`. Apply the profile
with `docker compose --env-file .env.selfhost up --detach --wait` and follow
the decisions with `docker compose --env-file .env.selfhost logs --follow autoscaler`.

Bounds and thresholds are optional settings in `.env.selfhost`, for example
`SIX_AUTOSCALER_REPLICAS=research=1-6,worker-research=2-8` or
`SIX_AUTOSCALER_MEMORY_RESERVE=2GiB`; [services/autoscaler/README.md](../../services/autoscaler/README.md)
lists them all. `docker compose up` returns every service to one replica, and
`backup.sh` and `restore.sh` stop the autoscaler while they work. Removing
`autoscale` from `COMPOSE_PROFILES` does not stop a running autoscaler; stop it
with `docker compose --env-file .env.selfhost --profile autoscale stop autoscaler`.

The autoscaler mounts `/var/run/docker.sock`, which gives it control over every
container on this host. Its container has no capabilities, no egress and a
read-only file system, but leave the profile off if that access is not
acceptable on your host.

## Local HTTP mode

`init-env.sh --local` emits loopback-only HTTP URLs, configures Caddy not to
request certificates and sets the web image's explicit local-build opt-in. The
Dockerfile accepts that exception only for `localhost` and `127.0.0.1`; every
other non-HTTPS origin still fails the image build. TLS deployments must keep
the opt-in disabled.

A local workspace also listens on `SIX_BIND_ADDRESS=127.0.0.1`, so the proxy is
reachable from this machine only, and the preflight refuses any other address
in local mode. Because its single user is also its operator, local mode sets
`SIX_ENFORCE_LEGAL_ACCEPTANCE=false`: there are no operator terms to accept.
TLS mode listens on every interface and keeps the acceptance gate on.

## AI models

Quick answers, the research assistant, screening and writing help send workspace
content to one model route: Google Gemini, called directly with the operator's key.
Without that key these features report that no AI model is set up; the library,
manuscripts, data hub, surveys and literature metadata keep working.

`make up` offers to store a key for a local workspace. To add one later, set both
values in `.env.selfhost` and apply them:

```console
SIX_GEMINI_API_KEY=your-key
SIX_GEMINI_DATA_PROCESSING_CONFIRMED=true
make update
```

The confirmation records that the operator accepts Google's processing of the
content sent to these features under the key's terms; the key alone never enables
egress. `make doctor` reports the state as `AI models`.

### Models and prices

Every model below runs on the direct Gemini route with the same key. Prices are
Google's Standard paid tier in USD per million tokens, as published on
<https://aistudio.google.com/docs/pricing> on 2026-12-11; output includes thinking.

| Use | Model | Price (input / output) |
| --- | --- | --- |
| Default for chat, writing help, planning, image reading and transcription | Gemini 3.6 Flash, `gemini-3.6-flash` | 0.75 / 3.75 through 2026-12-31, then 1.50 / 7.50 |
| Chat choice | Gemini 3.1 Pro Preview, `gemini-3.1-pro-preview` | 2.00 / 12.00; 4.00 / 18.00 above 200,000 prompt tokens |
| Chat choice | Gemini 4 Hydrogen, `gemini-4-hydrogen` | 1.50 / 7.50 |
| Chat choice | Gemini 4 Neon, `gemini-4-neon` | 3.00 / 15.00 |
| Screening reviewers | Gemini 3.1 Flash Lite, `gemini-3.1-flash-lite`; Gemini 3.5 Flash Lite, `gemini-3.5-flash-lite` | 0.25 / 1.50; 0.30 / 2.50 |
| Figures, default | Nano Banana Pro, `gemini-3-pro-image` | 2.00 / 12.00; images 120.00, about 0.134 per 1K or 2K image and 0.24 per 4K image |
| Figures | Nano Banana 3, `gemini-nano-banana-3`: high thinking at the requested size, or the fast mode at 1K with minimal thinking | 1.50 / 7.50; images 30.00, about 0.034, 0.050 and 0.113 per 1K, 2K and 4K image |
| Transcription option | Gemini Transcribe 1, `gemini-transcribe-1` | 1.25 for audio / 7.50 |
| Spoken interviews | Gemini 3.1 Flash Live Preview, `gemini-3.1-flash-live-preview` | per modality, see the pricing page |

The economical default is open to every account. The other chat models are marked
locked; without an extension every account may choose them, and an extension's
model access decides otherwise (see [Extensions](../../docs/EXTENSIONS.md)).

- Calls are priced at the tariff of their day in UTC, so Gemini 3.6 Flash costs the
  higher rate from 2027-01-01 without a restart.
- Nano Banana 3 does not take an output cap, so a render reserves 16,384 output
  tokens at the image rate before it starts, about USD 0.50: four 4K images, or the
  model's whole 65,536-token output limit as text and thinking. The workspace is
  charged what Google reports. Its requests ask for PNG and wait up to seven
  minutes, since a 4K image at high thinking can take minutes. Nano Banana Pro stays
  the default until a comparison shows the newer model renders dense scientific
  labels as reliably.
- Gemini Transcribe 1 takes the audio of each ten-minute part, not instructions. It
  labels up to eight speakers on up to 15 minutes per request, each request on its
  own, so every part's speakers get labels of their own: S1 and S2 in the first
  part, S3 and S4 in the next. Name the labels that belong to one person alike.
- Google shuts down Gemini 3.1 Flash Lite on 2027-05-07 and names Gemini 3.5 Flash
  Lite as its replacement; the screening pair changes before then.
- Google names Gemini 4 Live as the replacement of the spoken-interview model, at the
  same prices and without a shutdown date. Spoken interviews keep the current model
  until the interviewer prompt, the transcripts and the relay's cost meter are tested
  with Gemini 4 Live.

### Retired model ids

Choices stored before a model was retired keep working on the model the provider
serves or names in its place: chat model choices, queued figures and recordings,
`SIX_FIGURE_MODEL` and `SIX_LLM_ROUTING`. A routing override that names a retired id
is logged once, so it can be updated.

| Retired id | Successor |
| --- | --- |
| `gemini-3.5-flash` | `gemini-3.6-flash` (Google has routed its requests there since 2026-10-08) |
| `gemini-3.1-flash-image` and the figure choice `nano-banana-2` | `gemini-nano-banana-3`, fast mode |
| `gpt-5`, `gpt-5-mini`, `gpt-5-nano` | `gpt-6.2-sol`, `gpt-6.1-terra`, `gpt-6-luna` (OpenAI shut the old ones down on 2026-12-11) |

The adapters for other providers, such as OpenAI, serve explicitly public routes
and tests only; workspace content goes to Gemini alone. The OpenAI adapter uses
`gpt-6.1-terra` and `gpt-6.2-sol`.

### Planning factors

A deployment whose provider usage carries an extra percentage charge, such as a
platform fee, can plan with it:

```console
SIX_PROVIDER_PLANNING_FACTORS={"openrouter": 1.055}
```

Each factor is a number from 1.0 to 10.0 for a provider name as in `SIX_LLM_ROUTING`
(`gemini`, `openrouter`, `openai`, ...; `google` stands for `gemini`); a provider
without one plans with 1.0, and an unknown name or an invalid value stops the API
at startup. The factor scales the projected cost of a
call and the spend a run or an action already used when the next call is admitted.
Recorded costs, monthly totals and the price limits sent to a provider, such as
OpenRouter's `max_price`, keep the provider's own amounts. Spoken interviews keep
their own per-minute reserve.

## Literature search

Systematic searches, snowballing and the assistant's literature tool use the
installed corpus snapshot when there is one. Without a snapshot they search the
live OpenAlex index and record the retrieval date as the corpus version, so a
report states what was searched and when. Each live search keeps at most 5,000
records, and the report says when a search reached that cap.

OpenAlex answers requests without a key only from a small daily budget shared by
everyone on the same IP address. Get a free key at
<https://openalex.org/settings/api-key>; `make up` offers to store it for a local
workspace. To add it later:

```console
SIX_OPENALEX_API_KEY=your-key
make update
```

Searches send their query terms to OpenAlex. `make doctor` reports which index a
deployment searches as `literature search`.

## External services

All external features are off when their credentials are empty.

- `SIX_SMTP_*` configures transactional mail. Public registration additionally
  requires email verification and a non-example sender.
- `SIX_OPENALEX_MAILTO` identifies scholarly-metadata requests; `SIX_OPENALEX_API_KEY`
  is described under [Literature search](#literature-search).
- `SIX_PUBMED_ENABLED=true` plus a valid contact `SIX_PUBMED_EMAIL` enables
  the optional native PubMed arm; `SIX_PUBMED_API_KEY` is optional and remains
  server-side. The browser sees only a boolean capability from `/models`.
  Enabling it sends the generated scholarly query, including year filters, to
  NCBI but sends no SixSentences account, workspace, project or protocol ID.
  Disclose that external query transfer in the deployment privacy information
  and make NCBI's [Disclaimer and Copyright notice](https://www.ncbi.nlm.nih.gov/home/about/policies/)
  visible before rollout.
- `SIX_OPENROUTER_*`, `SIX_WEBSEARCH_*`, `SIX_LLM_ROUTING` and the local budget
  configure optional model/search processing. Use a credential-free HTTPS base
  URL and archive the applicable processor assessment first.
- Spoken interviews require a server-side `SIX_GEMINI_API_KEY` plus both
  explicit confirmation switches. Those switches do not replace participant
  notice, consent, retention and transfer review.
- `SIX_TYPESAFE_API_KEY` only configures the isolated TypeSafe Jev shadow
  evaluator. It does not enable a product/API route or alter screening. Before
  using it, follow the [public-data, legal and validation boundary](../../docs/JEV-SHADOW-EVALUATION.md).
- `SIX_GROBID_URL` optionally selects an operator-controlled document parser.

Never put provider credentials in `NEXT_PUBLIC_*` values. Browser-visible build
arguments contain origins, versions and an optional public OAuth client ID only.
The full provider, provenance and rollout boundary is documented in
[Native multi-source retrieval](../../docs/NATIVE-MULTISOURCE-RETRIEVAL.md).

## Browser Capture

Build the extension in `apps/browser-extension` for this deployment's exact
`SIX_PUBLIC_ORIGIN` and `SIX_PUBLIC_API_URL`. Load the generated directory
unpacked, then copy the ID shown by Chrome or Edge. Set
`SIX_BROWSER_CAPTURE_REDIRECT_URIS` to exactly
`https://<extension-id>.chromiumapp.org/` and restart the API before pairing.
The variable is intentionally empty in generated configuration, so an unknown
extension can never pair by default. See the extension README for the stable-ID
option, local HTTP exception, permission boundary, and deterministic build.

## Updates and scaling

Create and verify a backup before changing images. Re-run the preflight, build
the new images and use `docker compose up --detach --wait`. The dedicated
one-shot `migrate` service owns schema migration; restore with the same source
revision before attempting a version upgrade.

Resizable pinboards add a `size` field to stored note JSON, without a new SQL
migration. Existing notes read as size `1.0` without being rewritten, and old
cached clients preserve saved sizes when editing. Once notes are saved by this
version, do not run a pre-size API against that database: its strict schema
rejects the new field. Prefer a forward fix; an old binary requires its matching
pre-upgrade database/files backup, with subsequent deletions replayed. Never
strip saved sizes to make a downgrade pass.

CI runs `rehearse.py` against a randomly named, loopback-only Compose project:
fresh released API, upgrade to candidate, authenticated pinboard round-trip,
database/file backup and restore, then a separate fresh candidate startup. It
requires `--confirm DISPOSABLE`, accepts no existing env file, generates new
credentials, strips inherited provider settings, and removes only its own
synthetic volumes. It uses an already running Docker engine and never starts
one. This gate does not send mail or make inference calls; normal operator
registration, browser, provider, and offsite recovery acceptance remain separate.

The `services` profile runs one worker per lane group (chat, research, and
background for documents, compile, media and notifications); `all-in-one` runs
one worker for every lane. Raise worker replicas or concurrency only after
measuring PostgreSQL connections, memory, provider limits and queue latency. Do not expose PostgreSQL or port 8000 merely
to scale the frontend.

## Security boundary

- Images run read-only and without Linux capabilities where their software
  permits it; persistent writes are limited to named volumes and bounded tmpfs.
- The environment file must be a regular mode-0600/0400 file. Preflight rejects
  placeholder keys, unsafe public URLs, a backup path inside the checkout and
  public registration without verified mail.
- Caddy access logging is intentionally not enabled by this reference config,
  because public participation capabilities may appear in URL paths.
- Docker administrators can inspect container environments. Protect host access
  and use an external secret manager when the installation outgrows one host.
- The compose file does not itself implement firewalling, OS updates, encrypted
  offsite backup, retention deletion or incident response; the operator owns
  those controls.

See [BACKUP-RESTORE.md](BACKUP-RESTORE.md) before accepting user data.
