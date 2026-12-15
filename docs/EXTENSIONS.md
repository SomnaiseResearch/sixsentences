# Extensions

An extension is a separately packaged Python distribution that adds routes,
deployables, gateway rules, `six-community` command groups and database tables to
the API. Through [hooks](#hooks) it takes part in signup, sign-in, account
creation and confirmation, account and participant notices, workspace lists,
export and erasure, decides what workspaces may use and which chat models an
account may choose, opens its operations to API keys and lays out the
community's mails, without changing community files. It is inert until the operator names it in `SIX_EXTENSIONS`:
without that setting nothing is discovered or imported, and the route table, the
gateway, the CLI, the migrations and every hooked decision are exactly the
community ones.

| Contribution | `Extension` field | Effect |
| --- | --- | --- |
| Routers | `routers=(RouterSpec("identity", build),)` | mounted after the community routes of that deployable, and in the all-in-one application |
| Internal routers | `routers=(RouterSpec("notes", build, internal=True),)` | the same, for calls between deployables on the backend network only: no gateway rule may match them, so the gateway answers 404, and the extension authenticates the callers |
| Deployables | `deployables=("notes",)` | `SIX_SERVICE=notes` runs one; it serves its health checks and the routers mounted on it |
| Gateway rules | `gateway_rules=(GatewayRule("notes", r"^/notes(/\|$)", "notes"),)` | appended after the community rules of the generated Caddy routes |
| Command groups | `cli=lambda: {"notes": notes_cli}` | `six-community notes ...` |
| Tables | `models_module="notes_extension.models"`, `migrations=MIGRATIONS` | added to the community metadata on load; migrated as an Alembic branch of their own |

## Write one

Import community code only from `sixsentences_server.extension_api`. Its names
and signatures are pinned by `services/api/tests/test_extension_api.py`, so a
community change that would break an extension fails there and is announced in the
changelog. The community package ships `py.typed`, so a type checker such as mypy
checks an extension against the community's annotations. The package exposes a
factory that takes no arguments:

```python
from pathlib import Path

from fastapi import APIRouter, Depends

from sixsentences_server.extension_api import (
    AppContext, AuthContext, Extension, GatewayRule, RouterSpec, require_session,
)

MIGRATIONS = Path(__file__).resolve().parent / "migrations"


def build_router(ctx: AppContext) -> APIRouter:
    router = APIRouter(dependency_overrides_provider=ctx.app)

    @router.get("/notes")
    def notes(auth: AuthContext = Depends(require_session)) -> list[str]:
        return []

    return router


def create_extension() -> Extension:
    return Extension(
        name="notes",
        deployables=("notes",),
        routers=(RouterSpec("notes", build_router),),
        gateway_rules=(GatewayRule("notes", r"^/notes(/|$)", "notes"),),
        models_module="notes_extension.models",
        migrations=MIGRATIONS,
    )
```

- `build` runs once for every application that serves the deployable, and once
  more for the public API document when the extension opens operations to API
  keys. Protect routes with `require_session`, `require_owner` or `require_auth`;
  API keys are refused on extension routes unless the extension opens one with
  [`api_key_scopes`](#api-key-scopes-api_key_scopes), and only those appear in
  the public OpenAPI document (`/public-api/openapi.json`).
- A route may not answer a request that a community route or an earlier extension
  route already answers. That includes a different parameter name for the same
  path and a fixed path that a parameter matches: `GET /runs/summary` is answered
  by the community `GET /runs/{run_id}`.
- The gateway has to send every route to the deployable it is mounted on. Add a
  rule unless a community rule already does; `/auth/...` goes to `identity`, for
  example. Patterns use the regular expressions that Python and Caddy (RE2) both
  understand, without whitespace, quotes, braces or `#`.
- Declare tables on `extension_api.Base`, so foreign keys to `orgs` and `users`
  resolve. A table may live in a schema of its own (`schema="notes"` on
  PostgreSQL); `six-community doctor` looks for every table in its schema and
  names a missing one with it, such as `'notes.notes'`. The first revision in
  `migrations/` has `down_revision = None`, a `branch_labels` entry with the
  extension name, and `depends_on` set to the community revision that created the
  tables it refers to, such as `"20260912_0001"`. The application creates missing
  tables when it starts, so a revision that creates a table skips it when it
  already exists, as the sample's revision does.
- Read your own settings with your own `pydantic_settings.BaseSettings`; the
  community settings ignore `SIX_` variables they do not know.
- Rate limit public routes with `build_rate_limiter` and `throttle`, which answers
  429 when a caller is over the limit and 503 when the shared limiter cannot
  decide. Code that calls `limiter.allow(key)` itself catches
  `RateLimiterUnavailable` and refuses the request, so a limiter that cannot
  decide never admits unbounded traffic.

## Register it

```toml
[project.entry-points."sixsentences.extensions"]
notes = "notes_extension:create_extension"
```

The entry point name is the extension name, and the factory has to return an
`Extension` with that `name`.

## Enable it

1. Install the package into the API environment. For the Compose stack, build an
   image from the community API image that runs
   `uv pip install --python /workspace/services/api/.venv/bin/python <wheel>`.
2. Set `SIX_EXTENSIONS=notes` (comma-separated for several; their rules follow in
   that order) for every API service, worker, `migrate` and `ops` container.
   `compose.yaml` passes explicit variable lists, so set it with `ENV` in the
   derived image or in a Compose override file.
3. Migrate with `six-community db upgrade`, which upgrades the community chain and
   every extension branch. In Compose, override the `migrate` command with
   `["six-community", "db", "upgrade"]`. The community `alembic upgrade head`
   refuses to run while an enabled extension has migrations it would leave out.
4. Render the gateway with `SIX_EXTENSIONS=notes make gateway`, or write the same
   block into a Caddyfile you keep elsewhere with
   `python services/api/scripts/render_gateway.py --caddyfile PATH`; that file
   needs the two marker lines of the generated block. A new deployable also needs
   a Compose service with `SIX_SERVICE=notes` in the `services` profile, or the
   network alias `notes` on the `api` service in the `all-in-one` profile.

Every process that loads extensions, `six-community` included, stops with an
`ExtensionError` naming the extension when a listed name is not installed or is
listed twice, when two installed packages register the same name, when the factory
fails or returns another name, or when its models, migrations or command groups
cannot be loaded. It also stops when a hook has the wrong shape or is an async
or generator function, when two enabled extensions provide the legal documents,
the usage policy, the model access or the mail layout, when two open the same
operation to API keys, and when an erasure subject is taken. An API process also
stops when a router names an unknown deployable, when a gateway rule is invalid,
when another route already answers one of its routes or the gateway would send it
elsewhere (for an internal router, anywhere), when a deployable takes a name that
is in use, when a legal gate exemption names a community operation, when an
operation opened to API keys is a community one, no route of the extension or one
of an internal router, and when the legal documents an extension provides cannot
name their versions; the CLI stops when a command group does. Remove a broken
extension from `SIX_EXTENSIONS` to run the community commands again; if the
erasure journal holds its records, enable it again before a restore replays the
journal (see [the erasure journal](#erasure-journal-erasure_subjects-and-erasure_reasons)).

To remove an extension whose migrations ran, take its branch down while it is
still enabled, then remove it from `SIX_EXTENSIONS`; otherwise Alembic stops at a
revision it cannot find:

```python
from pathlib import Path

import alembic.command

from sixsentences_server.extension_api import alembic_config

alembic.command.downgrade(alembic_config(Path("alembic.ini")), "notes@base")
```

## Hooks

Hooks let an extension take part in decisions the community makes about accounts,
their data and what a workspace may use. Each one is an optional field of
`Extension`; left unset, the community decides exactly as it does without
extensions, and no hook opens a database session that the community would not
open. Hooks receive the
SQLAlchemy session of the request or command that runs them and community rows
such as `User` and `Org`. All types below are exported by `extension_api`.

The community calls every hook synchronously, extension by extension in the order
of `SIX_EXTENSIONS`. That order matters when the tables of one extension refer to
another's: list the extension whose rows have to go first, its `before_erasure`
runs first. An async function, an async generator or a generator function (or an
object whose call is one of them) would only return a coroutine or a generator
without doing its work, so loading an extension that uses one for a hook, an
erasure replay, a legal documents method or a usage policy method stops with an
`ExtensionError`.

| Hook | `Extension` field | Default | When the hook fails |
| --- | --- | --- | --- |
| Open signup | `signup_open(session) -> bool` | `SIX_SELF_SIGNUP` decides | signup stays closed |
| Signup gate | `signup_gate(session, attempt) -> SignupDecision` | the open signup decision | the attempt is refused |
| Login gate | `login_allowed(session, user) -> bool` | every sign-in with valid credentials | the sign-in is refused |
| Account creation | `account_created(session, user, origin) -> None` | nothing to add | the creation rolls back |
| Account confirmation | `account_confirmed(session, user) -> None` | nothing to add | the confirmation rolls back |
| Workspace lists | `before_list(session, ctx, collection) -> None` | the rows as stored | the request fails |
| Account fields | `account_fields(session, user) -> Mapping[str, Any]` | `/auth/me` unchanged | the request fails |
| Legal gate exemptions | `legal_gate_exempt: frozenset[tuple[str, str]]` | none | startup stops |
| Legal documents | `legal_documents: LegalDocuments` | `CommunityLegalDocuments` | nothing is stored; no participant notice is shown |
| Erasure blockers | `erasure_blockers(session, user, org) -> Sequence[ErasureBlocker]` | nothing blocks | the deletion is refused |
| Erasure participant | `before_erasure(session, scope, identifier) -> None` | nothing to erase | the erasure rolls back |
| Account export | `export_tables(session, user) -> Mapping[str, Sequence[Mapping[str, Any]]]` | community tables | the export fails |
| Erasure journal | `erasure_subjects: tuple[ErasureSubject, ...]`, `erasure_reasons: frozenset[str]` | community vocabulary | replay refuses |
| Usage policy | `usage_policy: UsagePolicy` | `CommunityUsagePolicy` | the metered operation stops; a limit gets the community answer |
| API key scopes | `api_key_scopes: Mapping[tuple[str, str], str]` | no extension operation takes API keys | loading or startup stops |
| Model access | `model_access(session, ctx) -> ModelAccess` | every model unlocked | locked models stay locked |
| Mail layout | `mail_layout(layout: MailLayout) -> str` | `community_mail_layout` | the community layout is used |

Gates fail closed: a check that raises or answers something other than the
documented values refuses, and the log names the extension and the exception type
only, never the attempt or the exception text. Hooks that add or remove data never
lose it quietly: when they raise, collide or answer the wrong shape, the request
or command stops with an `ExtensionError` that names the extension and its
transaction rolls back.
`services/api/tests/fixtures/extensions/sample_extension` implements every hook
(`identity.py`, `lists.py`, `mail.py`, `privacy.py`, `routes.py` and `usage.py`).

### Signup: `signup_open` and `signup_gate`

Use them to close public signup while something is not ready, to refuse
particular attempts, or to admit invited people while public signup is closed.

`signup_open(session) -> bool` narrows `SIX_SELF_SIGNUP`. `GET /auth/signup-status`
reports `SIX_SELF_SIGNUP` and every extension's answer together, and password and
Google signups follow the same decision. It is not asked while `SIX_SELF_SIGNUP`
is false, so it can close signup but never open it.

`signup_gate(session, attempt) -> SignupDecision` decides one attempt. The
`SignupAttempt` holds `method` (`"password"` or `"google"`), the normalized
`email` (for Google the address Google verified), `headers` under lower-case names
and `payload`, the validated request body without the password and without the
Google credential. A repeated header arrives once, its values joined with `", "`;
`authorization`, `cookie`, `proxy-authorization` and `set-cookie` are withheld.
Only `method` appears in the repr of an attempt, so a traceback never shows the
rest. Any `DENY` refuses the attempt with 403. Otherwise any `ALLOW` admits it,
even while public signup is closed; this is the only hook that can widen a
community decision, so keep it as narrow as an invitation or a signed probe.
Otherwise (`DEFER`) the open signup decision applies. While a gate is enabled,
every password signup spends the signup rate limit before the gates decide, and
a Google signup spends it before Google verifies the credential; the gates see a
Google attempt once Google has verified it, so a refused Google signup answers
403 after that verification.

Headers come from the client. Trust a header only when your proxy sets it after
removing what the client sent, or when you can verify it, for example a value
signed with a key the client does not have. An `ALLOW` is not tied to the
account it admits: the gate runs in a transaction of its own, and the signup can
still fail after the gates, for example on a weak password. An invitation that may
be used once therefore needs its own atomic consumption, such as a single statement
that deletes the invitation row and reports whether it was there;
[`account_created`](#account-creation-account_created) runs in the transaction
that creates the account.

Both run in a short transaction of their own before the account is created.
Without them, `SIX_SELF_SIGNUP` alone decides and no session is opened. A check
that raises or answers anything but `True` or `False` keeps signup closed, and a
gate that raises or answers anything but a `SignupDecision` refuses the attempt.

```python
def signup_gate(session: Session, attempt: SignupAttempt) -> SignupDecision:
    if attempt.email.endswith("@blocked.example"):
        return SignupDecision.DENY
    if hmac.compare_digest(attempt.headers.get("x-invitation", ""), INVITATION):
        return SignupDecision.ALLOW
    return SignupDecision.DEFER
```

### Login gate: `login_allowed`

Use it to refuse a sign-in the credentials alone would allow, for example of a
guest account whose access ended.

`login_allowed(session, user) -> bool` is asked once the credentials are verified:
the password matched or Google verified the identity of an existing account, the
account is active and its email confirmed, and before the second factor is asked.
It is asked again right before a session is issued after the second factor and
after an email confirmation. Every enabled extension has to answer True. A refused
sign-in answers 403 with `{"detail": {"code": "login_refused", "message": "This
account cannot sign in."}}`, issues no session and rolls the sign-in transaction
back, so a challenge, a recovery code or an email token stays unspent. Only a
caller who presented valid credentials sees that answer; a wrong password, an
unknown or inactive account and an unconfirmed email keep their community
answers, and the gate is not asked for them. A new account is not asked: the
signup gate decides about it. `user.first_login_at` is set by the first password,
Google or two-factor sign-in, but not by the session that a signup, the first-run
setup or an email confirmation link issues, so it alone does not show that an
account was never used. The default lets every sign-in with valid credentials
through. A check that raises or answers anything but True or False refuses the
sign-in, logged with the extension name and the exception type.

```python
def login_allowed(session: Session, user: User) -> bool:
    ends_at = access_end(session, user.id)
    return ends_at is None or ends_at > now()
```

### Account creation: `account_created`

Use it to add the extension's rows when an account or a workspace is created,
such as a profile of its own.

`account_created(session, user, origin) -> None` runs in the transaction that
creates the account, right after the account and, for every origin but
`member`, its new workspace are written; `user.org_id` names the workspace.
`origin` says where the account comes from: `signup` (`POST /auth/register`),
`google` (a Google signup), `setup` (the first account of a local workspace,
`POST /auth/setup`), `command` (`six-community auth create-owner`) or `member` (an
owner adds a member). It adds rows and returns None. The default adds nothing. A
hook that raises or returns anything else stops the creation with an
`ExtensionError` that names the extension, and its transaction rolls back: the
request answers 500 and the command fails, and neither the account nor the
workspace exists.

```python
def account_created(session: Session, user: User, origin: str) -> None:
    session.execute(insert(profiles).values(user_id=user.id, origin=origin))
```

### Account confirmation: `account_confirmed`

Use it to finish what `account_created` began for an account whose address had
to be confirmed first, such as content that only a confirmed account receives.

`account_confirmed(session, user) -> None` runs in the transaction that spends
an email confirmation link (`POST /auth/verify`): the address is confirmed
(`user.email_verified_at` is set), the login gate admitted the account, and the
session the link issues is not written yet. It runs for every link spent, which
is once per account unless an address was confirmed another way while a link
was still open, so add rows only when they are missing. An account created with
a confirmed address (a signup while `SIX_REQUIRE_EMAIL_VERIFICATION` is off, a
Google signup with a verified address, the first-run setup, a command or a
member) gets no link and is not confirmed again: `account_created` sees
`user.email_verified_at` set. A link that is unknown, spent or expired, or whose
account the login gate refuses, does not reach the hook. The default adds
nothing. A hook that raises or returns anything else stops the confirmation with
an `ExtensionError` that names the extension, and its transaction rolls back:
the request answers 500, the address stays unconfirmed and the link unspent.

```python
def account_confirmed(session: Session, user: User) -> None:
    if not has_welcome(session, user.org_id):
        session.execute(insert(welcomes).values(org_id=user.org_id))
```

### Workspace lists: `before_list`

Use it to add rows to a workspace list right before the list is read, such as
an example item the first time a workspace opens it.

`before_list(session, ctx, collection) -> None` runs in the transaction of the
request that lists `collection` for the workspace of `ctx`, before the rows are
read, so what it adds is in the same answer. The community asks it for
`GET /figures` (`collection` `"figures"`). It runs on every such request, so add rows only when they are missing; claiming a
row of your own with a single conditional update keeps two concurrent requests
from adding the same item twice. Rows it adds are workspace rows like any other:
the workspace exports and erases them. The default adds nothing and the list
answers what the workspace stores. A hook that raises or returns anything else
stops the request with an `ExtensionError` that names the extension (HTTP 500),
and its transaction rolls back, so nothing it added is kept.

```python
def before_list(session: Session, ctx: AuthContext, collection: str) -> None:
    if collection == "figures" and claim_example(session, ctx.org_id):
        add_example_figure(session, ctx.org_id)
```

### Account fields: `account_fields`

Use it to return account state a client of the extension needs with `/auth/me`.

`account_fields(session, user) -> Mapping[str, Any]` runs in the `/auth/me`
transaction, for sessions and API keys alike; the values have to be JSON. Its
fields are added to the community payload, which is otherwise unchanged. A field
the community or another extension already returns, a name that is not a string,
an answer that is not a mapping and an exception stop the request with an
`ExtensionError` (HTTP 500): fields are never replaced and never left out quietly.

```python
def account_fields(session: Session, user: User) -> dict[str, int]:
    return {"notes_count": count_notes(session, user.org_id)}
```

### Legal gate exemptions: `legal_gate_exempt`

While `SIX_ENFORCE_LEGAL_ACCEPTANCE` is on and an account has not accepted the
current notices, every operation outside a short community list answers 428 with
the code `legal_reaccept_required`. `legal_gate_exempt` adds operations of the
extension that should stay usable meanwhile, for example a page that shows an
open contract, as `(METHOD, path)` pairs with the route's path template:

```python
Extension(name="notes", legal_gate_exempt=frozenset({("GET", "/notes")}))
```

The default adds none. A pair without an upper-case HTTP method and a path that
starts with `/` stops loading, and a pair that names an operation the community
serves stops every API process: an extension cannot open community routes to an
account that has not accepted the notices.

### Legal documents: `legal_documents`

Use it to provide the account notices: their versions, the agreement's document
id, the declarations an account makes and the full document content stored with
each acceptance, and the operator's part of every participant notice. A provider
implements `LegalDocuments`; subclass `CommunityLegalDocuments` to change only part
of it.

```python
class LegalDocuments(Protocol):
    def versions(self) -> LegalVersions: ...
    def acceptance(self, user: User, kind: Literal["terms", "agreement"]) -> tuple[str, str]: ...
    def privacy_notice(self, user: User) -> tuple[str, str]: ...
    def age_declaration(self, user: User) -> str: ...
    def marketing_declaration(self, user: User) -> str: ...
    def participant_notice(
        self, language: Literal["de", "en"], study_privacy_url: str
    ) -> ParticipantNotice: ...
```

`LegalVersions(terms, privacy, agreement, agreement_document_id="operator_agreement",
age="operator-age-v1", marketing=None)` names the current versions; signup and
`POST /auth/legal-acceptance` check requests against them and record the versions
they checked, `/auth/me` and the 428 answer report them, and the agreement's
events are stored under `agreement_document_id`. `GET /auth/signup-status` names
them as `terms_version`, `privacy_version` and `dpa_version`, and the web client
sends those at signup; it falls back to the versions built into the web image only
when the API names none. Every value has 1 to 32 printable characters, and the
agreement cannot use the id of another notice (`terms`, `privacy`, `minimum_age`,
`marketing`). With `marketing` set, a signup that sends `marketing_consent: true`
records a `consent_granted` event with `marketing_declaration` and sets the
account's marketing columns; with None, signup records no marketing consent.
`acceptance` and `privacy_notice` return the declaration and the full content,
which is stored with its SHA-256; declarations may follow `user.language`.

`participant_notice(language, study_privacy_url)` gives the operator's part of the
participant notice that a public survey or interview shows, in the notice's
language, `de` or `en`: a `ParticipantNotice(privacy_url, hosting)`. `privacy_url`
is the platform privacy notice the notice links as `platform_privacy_url`, an HTTPS
address or empty; `hosting` opens the notice's section on processing by
SixSentences and says who stores responses and study content for the research
team, where, and how backups and erasures are handled. The rest of the notice
stays the community's. Participants consent to a notice by its fingerprint, so
answer the same arguments the same way.

Without a provider the community documents apply: the versions are
`SIX_TERMS_VERSION`, `SIX_PRIVACY_VERSION` and `SIX_DPA_VERSION`, or
`community-operator-v1` when they are unset; the agreement id is
`operator_agreement`, the age version `operator-age-v1`; declarations name the
document and version without content, and the privacy notice stores the address
of `/privacy`; a participant notice links the study's own privacy notice and leaves
storage, backups and deletion to it. When most accounts hold another version than
the one in use, an API process logs a warning at startup, because with
`SIX_ENFORCE_LEGAL_ACCEPTANCE` every such account is asked to accept again.

Only one enabled extension may provide the documents; a second stops loading, and
a provider whose `versions()` fails stops every API process at startup. A provider
that raises, or answers an empty declaration or invalid versions, fails the signup
or acceptance, and its transaction stores neither the account nor any evidence. A
`participant_notice` that raises, answers something other than a
`ParticipantNotice` or links a privacy notice outside HTTPS stops the notice with an
`ExtensionError` that names the extension: the public page answers 500, and no
participant sees or consents to a notice without the operator's part.

```python
VERSIONS = LegalVersions(terms="2027-01", privacy="2027-01", agreement="1.2")


class Documents(CommunityLegalDocuments):
    def versions(self) -> LegalVersions:
        return VERSIONS

    def acceptance(self, user: User, kind: Literal["terms", "agreement"]) -> tuple[str, str]:
        if kind == "terms":
            return f"I accept the terms version {VERSIONS.terms}.", TERMS
        return f"I accept the agreement version {VERSIONS.agreement}.", AGREEMENT

    def participant_notice(
        self, language: Literal["de", "en"], study_privacy_url: str
    ) -> ParticipantNotice:
        return ParticipantNotice(privacy_url=PRIVACY_URL, hosting=HOSTING[language])
```

### Erasure blockers: `erasure_blockers`

Use it to refuse `DELETE /auth/account` while something has to happen first, such
as the end of an open contract.

`erasure_blockers(session, user, org) -> Sequence[ErasureBlocker]` runs after the
password check and before anything is journaled or erased. `org` is the locked
workspace when an owner deletes it, and None when a member deletes their account.
`ErasureBlocker(status, code)` takes 409 when the account holder can resolve the
reason and 503 when the check could not run, and a lower-case word as `code`. The
first blocker answers with its status and `{"detail": {"code": code}}`; nothing
is journaled or erased. The default blocks nothing. A check that raises or answers
anything but `ErasureBlocker` values refuses the deletion with 503 and the code
`erasure_check_unavailable`, logged with the extension name.

```python
def erasure_blockers(session: Session, user: User, org: Org | None) -> list[ErasureBlocker]:
    if org is not None and has_open_contract(session, org.id):
        return [ErasureBlocker(409, "open_contract")]
    return []
```

### Erasure participants: `before_erasure`

Use it to erase, detach or anonymize the extension's rows of an account or a
workspace.

`before_erasure(session, scope, identifier)` runs in the erasing transaction
first: before the erasure is written to the erasure journal and before the
community deletes its own rows, so foreign keys to `orgs` and `users` need no
cascade. `scope` is `"workspace"` with the workspace id whenever a workspace is
erased: an owner's deletion, the cleanup of orphaned workspaces and expired
unverified signups, and journal replay after a restore. A workspace erasure
removes every account in it, so remove the rows of those accounts too. `scope` is
`"member"` with the account id when a member leaves a workspace. Without
participants, nothing of the extension is erased. It erases in place and returns
None. A participant that raises or returns anything else rolls the whole erasure
back and stops the request or command with an `ExtensionError`; the journal holds
no entry for it, so a restore never erases an account its owner still has. A
journal that cannot be written rolls the participants' work back as well.

```python
def before_erasure(session: Session, scope: str, identifier: int) -> None:
    if scope == "workspace":
        session.execute(delete(notes).where(notes.c.org_id == identifier))
    else:
        session.execute(update(notes).where(notes.c.author_id == identifier).values(author_id=None))
```

### Account export: `export_tables`

Use it to add the extension's personal data to `POST /auth/account/export`.

`export_tables(session, user) -> Mapping[str, Sequence[Mapping[str, Any]]]` returns
tables by name with rows as mappings. Follow the community's scope: an owner
receives the workspace, a member only the rows of their own account. Rows are
serialized like community rows: timestamps in ISO 8601 and bytes in base64.
Columns and nested keys whose names contain `password`, `secret`, `credential`,
`token`, `recovery_hash`, `storage_path`, `api_key`, `access_key`,
`authorization` or `passcode` are left out, which also leaves out an innocent
name such as `token_count`. The community replaces ids of other people's accounts
in its own tables; in extension rows that is the extension's job, so export
another account's id only when the person exporting may see it. Empty tables are
left out. Each table becomes
`data/<name>.json`, is counted in the manifest and described in `schema.json`,
with column types when it is declared on `extension_api.Base`. Without the hook
the export holds the community tables only. A table name the community or
another extension uses or that is not a lower-case word, a row that is not a
mapping, a value without a JSON form and an exception stop the export with an
`ExtensionError`; no archive goes out without the extension's tables.

```python
def export_tables(session: Session, user: User) -> dict[str, list[dict[str, Any]]]:
    query = select(notes).where(notes.c.org_id == user.org_id)
    return {"notes": [dict(row) for row in session.execute(query).mappings()]}
```

### Erasure journal: `erasure_subjects` and `erasure_reasons`

Use them to keep erasures of extension data effective after a restore, such as
the removal of a contact list entry of someone without an account.

Declare an `ErasureSubject(name, replay)` and the reasons the extension writes,
and record each erasure with `append_erasure_event(settings, subject=...,
reason=..., email=...)` before deleting. Records of extension subjects are
signed and chained like community records. After a restore,
`replay(session, event, settings) -> bool` erases the subject of one event again
and returns True, or False when the restored data no longer holds it;
`erasure_email_digest(email, settings)` compares an address with
`event.email_digest`. The replay report counts each subject under `applied` and
`already_absent`. Without the fields the journal knows the community subjects
`workspace`, `orphan_workspace` and `member` and their reasons only.

Names are lower-case words; a subject the community or another enabled extension
uses stops loading, and a new record has to use the vocabulary of the community
or of an enabled extension. A replay that raises or answers anything but True or
False stops the replay with an `ExtensionError`, and the replay's transaction
rolls back.

Records outlive the extension that wrote them. A well-formed, authentic record
whose subject or reason no enabled extension declares keeps the journal valid:
account deletions, `six-community-erasure verify` and restore verification go on,
and API processes and `verify` log a warning that names it. Only a replay needs
the extension: it refuses such a journal before it changes anything, naming the
subject, so enable the extension, or one that declares its vocabulary, before a
restore replays the journal.

```python
CONTACT = ErasureSubject("contact", replay_contact)


def erase_contact(session: Session, settings: Settings, email: str) -> None:
    append_erasure_event(settings, subject="contact", reason="contact_request", email=email)
    session.execute(delete(contacts).where(contacts.c.email == email))


def replay_contact(session: Session, event: ErasureEvent, settings: Settings) -> bool:
    for entry, address in session.execute(select(contacts.c.id, contacts.c.email)):
        if erasure_email_digest(address, settings) == event.email_digest:
            session.execute(delete(contacts).where(contacts.c.id == entry))
            return True
    return False
```

### Usage policy: `usage_policy`

Use it to give workspaces profiles of your own: other limits and capabilities,
other weights, a usage window that starts where you say or never ends, an extra
allowance beyond the window, and your own answer to a limit, such as HTTP 402 with
a hint where to get more. The community ledger keeps doing the accounting: it
reserves capacity before work starts, writes every unit and every provider cost,
and refuses what the allowance does not cover. The policy decides its inputs.

```python
class UsagePolicy(Protocol):
    def profile(self, org: Org) -> Plan: ...
    def weights(self, profile: Plan | str) -> CapacityProfile: ...
    def window(self, org: Org, now: datetime) -> tuple[datetime, datetime | None]: ...
    def allowance(self, session: Session, org: Org, profile: Plan) -> Allowance: ...
    def record(
        self, session: Session, org_id: int, *, units: int = 0, spend_usd: float = 0.0
    ) -> None: ...
    def limit_response(
        self, error: EntitlementError, status: int, detail: Mapping[str, Any]
    ) -> tuple[int, Mapping[str, Any]]: ...
```

Subclass `CommunityUsagePolicy`, the policy without extensions, to change only
part of it:

- `profile(org)` gives a workspace its `Plan`: a name in `tier`, its limits and
  its `capabilities`. It is asked wherever the community reads a workspace's
  profile, so it should be quick; `sqlalchemy.orm.object_session(org)` is the
  session the row belongs to. New workspaces have `org.plan == "community"`; give
  values you do not know a default profile. The community answers its one profile.
- `weights(profile)` gives the `CapacityProfile` that turns work into units. It
  receives a profile or the name of one, `str(plan.tier)`, that work stored when
  it started, such as a live answer that settles later; answer both. The
  community answers its weights for every profile.
- `window(org, now)` gives the start and end of the usage window that holds the
  aware `now`; usage counts from the start. An end of None means the window never
  ends, so its allowance is used once. A time without a time zone is read as UTC.
  The community window is the month that starts on the day of
  `capacity_cycle_anchor`, or of the workspace's creation without one.
- `allowance(session, org, profile)` gives an `Allowance(included_units,
  included_spend_usd, extra_units=0, extra_spend_usd=0.0)`. The included values
  are what the window holds, units None meaning unmetered; the extra values are
  what the workspace holds beyond its window right now and does not get again
  with the next window. New work may use `max(0, included - used) + extra -
  reserved` units, and provider spend alike. Values are whole numbers or finite
  amounts of at least 0; a search prices its work at the ratio of the included
  units to the included spend, so a profile that meters units needs both above 0.
  It is asked in the session of the operation that asks, never in one of its
  own, so read what you need and do not lock it. The community allows the
  profile's `monthly_credits` and `monthly_ai_cost_usd` and nothing extra.
- `record(session, org_id, *, units=0, spend_usd=0.0)` is called immediately
  before the community writes a usage event (`units`), a model call or another
  provider cost (`spend_usd`), in a savepoint of the transaction of the metered
  operation, so it never waits on rows that operation holds; what it writes is
  committed or rolled back with that operation. Mostly that transaction writes
  the row as well. On PostgreSQL a request writes each model call in a short
  transaction of its own, so that the cost outlives the request; `record` still
  runs in the request's transaction, so when the request rolls back, what
  `record` wrote goes and the cost stays. On SQLite, where a writer locks the
  whole database, `record` runs in that short transaction.
  `window_units_used(session, org_id)` and `window_spend_usd(session, org_id)`
  give the window's usage before the row, so the policy can take what goes beyond
  the included allowance out of its extra allowance. Do not take `FOR UPDATE` on
  `orgs` or update it there: those short transactions write rows that refer to
  the workspace, and the foreign key checks of those rows wait for such a lock.
  Serialize on a row of your own, as the sample does on `sample_allowances`, or
  lock the workspace row as the community's accounting does, with
  `with_for_update(key_share=True)`, which takes `FOR NO KEY UPDATE` and lets
  those checks pass; either lock is held until the operation ends. A `record` that fails keeps none of its writes. A usage event is then not
  written; a model call or another provider cost, which the provider was already
  paid for, is written first, so the ledger and the cost limits count it, and
  then the operation fails. Where a failed operation rolls its own transaction
  back, a cost written in it goes with it, as on any other failure at that point.
  Keep it quick and reliable. The community records nothing.
- `limit_response(error, status, detail)` receives a refused operation's
  `EntitlementError` and the community's answer, and returns the answer to give.
  `error.code` is the community code, and `error.details` names the workspace's
  `profile` and, when a capability is missing, the `capability`. `detail` is
  read-only, so answer a new mapping, such as `{**detail, "hint": ...}`. It
  answers every limit that reaches an account holder; answers to study
  participants, who cannot act on a workspace limit, and failures of work that is
  already running stay the community's. The community answers 403 or 429 with
  `{"error", "code"}`, or the live companion's `{"code", "message"}`.

A policy method that raises or answers the wrong type stops the metered operation
with an `ExtensionError` that names the extension (HTTP 500 in a request), so
nothing is admitted or charged on a guess; only provider spend already paid is
written, as described for `record`. A limit is refused either way: a
`limit_response` that raises, or answers a status outside 400 to 499 or a detail
that is not a JSON object, is logged with the extension name and the exception
type, and the community answer goes out. Only one enabled extension may provide a
policy; an object without the methods of `UsagePolicy` stops loading.

```python
FREE = Plan(
    tier="free",
    name="Free",
    monthly_credits=10_000,
    monthly_ai_cost_usd=0.25,
    capabilities=(Capability.CORE_WORKSPACE, Capability.BASIC_REVIEW),
)


class Policy(CommunityUsagePolicy):
    def profile(self, org: Org) -> Plan:
        return PROFILES.get(org.plan, FREE)

    def window(self, org: Org, now: datetime) -> tuple[datetime, datetime | None]:
        if self.profile(org) is FREE:
            return (org.created_at, None)
        return super().window(org, now)

    def limit_response(
        self, error: EntitlementError, status: int, detail: Mapping[str, Any]
    ) -> tuple[int, Mapping[str, Any]]:
        return (402, {**detail, "hint": HINTS.get(error.details.get("profile", ""))})
```

The sample's `usage.py` keeps extra capacity in a table of its own and uses it up
in `record`.

Provider spend reaches `record` and the ledger at the provider's own amounts. A
deployment whose provider usage carries an extra percentage charge, such as a
platform fee, sets `SIX_PROVIDER_PLANNING_FACTORS` (for example
`{"openrouter": 1.055}`) instead of scaling costs in its policy: the community then
admits each call at its projected cost times the provider's factor and counts the
spend a run or an action already used the same way, while recorded costs, monthly
totals and provider price limits stay unscaled. Every provider plans with 1.0 unless
the setting names it; `planned_cost_usd(amount_usd, provider=...)` from
`extension_api` gives the scaled amount, for example for an allowance meter that
should agree with admission
([self-hosting guide](../deploy/community/README.md#planning-factors)).

### API key scopes: `api_key_scopes`

Use it to let scripts and integrations call an operation of the extension with an
API key, such as a report they read.

`api_key_scopes` maps `(METHOD, path)` of an operation the extension serves, with
the route's path template, to the community scope an API key needs for it:
`research:read`, `research:write`, `library:read`, `library:write`,
`companion:read`, `companion:write`, `capture:read` or `capture:write`. A key that
holds the scope may call the operation, under the same rate limit and capability
check as the community's public API; protect the route with `require_auth`,
since `require_session` refuses API keys. The operation appears in
`/public-api/openapi.json` with the scope it needs, after the community's. The
default opens no extension operation, and the community operations and their
scopes stay as they are.

Loading stops for an operation that is not `(METHOD, '/path')`, for a `DELETE`
(deleting stays with interactive sessions), for a scope the community does not
know and for an operation another enabled extension opens. Every API process stops
when the operation is a community one, session-only operations included, when no
route of the extension answers it, and when an internal router serves it, which
the gateway never sends a request to.

```python
Extension(
    name="notes",
    routers=(RouterSpec("notes", build_router),),
    api_key_scopes={("GET", "/notes"): "research:read"},
)
```

### Model access: `model_access`

Use it to keep the catalog's locked chat models for some accounts, for example
the accounts of one profile.

`model_access(session, ctx) -> ModelAccess` decides for the signed-in account of
`ctx`. `ModelAccess(unlocked, scope)`: `unlocked` lets the account choose the
models the catalog marks locked, and `GET /models` shows them unlocked; `scope` is
the lower-case word `GET /models` reports as `scope`, for clients that explain the
choice. The community asks it for `GET /models` and whenever a request picks the
chat model of a question, a chat turn, writing help or an analysis; a locked model
the account may not use resolves to the default model, and work that runs later
keeps the model picked then. It runs in a savepoint of the request's transaction,
or in a short session of its own for `GET /models`.

The default is `ModelAccess(unlocked=True, scope="community")`, the catalog as
today, and no session is opened for it. A decision that raises or answers
something other than a `ModelAccess` keeps the locked models locked and reports
`scope` `"restricted"`; the log names the extension and the exception type, and
the savepoint keeps the request's transaction usable. Only one enabled extension
may decide.

```python
def model_access(session: Session, ctx: AuthContext) -> ModelAccess:
    org = session.get(Org, ctx.org_id)
    if org is not None and org.plan in ("community", "free"):
        return ModelAccess(unlocked=False, scope="economical")
    return ModelAccess(unlocked=True, scope="full")
```

### Mail layout: `mail_layout`

Use it to give the mails the community sends the deployment's look: the frame,
header, footer and brand name around the community's texts.

`mail_layout(layout: MailLayout) -> str` returns the HTML document of one mail.
`MailLayout` holds the parts the community places into it: `kind`
(`password_reset`, `signup_verification` or `voice_session`), `title`, `intro`,
`action_label` and `action_url`. Every part except `kind` is already escaped for
HTML; insert it as it is. The subject, the plain-text part and the texts stay the
community's; mails an extension sends itself with `send_email` are not laid out
again. The default is `community_mail_layout(layout)`, the community frame, which
a layout may also fall back to.

A layout that raises, answers something other than a string or leaves out one of
the parts is logged with the extension name, and the mail goes out in the
community layout, so a password reset never fails because of its frame. Only one
enabled extension may provide a layout.

```python
def mail_layout(layout: MailLayout) -> str:
    return (
        f"<!doctype html><html><body>{HEADER}<h1>{layout.title}</h1><p>{layout.intro}</p>"
        f'<p><a href="{layout.action_url}">{layout.action_label}</a></p>{FOOTER}</body></html>'
    )
```

## Erase a workspace nobody used

An extension that creates workspaces for other people, for example through an
invitation, can take one back while nobody has used it yet:

```python
purge_unused_workspace(org_id: int, *, reason: str) -> bool
```

It erases the workspace as an account deletion does, in a transaction of its own:
enabled extensions erase their rows (`before_erasure`), the erasure is written to
the erasure journal, then the workspace and every account in it are deleted, and
its files are removed after the commit. The journal records it under `reason`,
which an enabled extension declares in `erasure_reasons`, as subject `workspace`
(or `orphan_workspace` for a workspace without accounts), so a restore replays it
like every other workspace erasure. It returns True when it erased the workspace
and False, changing nothing, when the workspace does not exist or was used: an
account of it has signed in (`first_login_at` is set), holds a session or an API
key, even a revoked or expired one, or is older than
`SIX_AUTH_TOKEN_RETENTION_DAYS`, after which retention may have removed the record
of a session. A reason no enabled extension declares raises
`ErasureLedgerError` before anything changes; a participant or a journal that
fails rolls everything back, as in an account deletion; an `OSError` means the
database erasure is complete and files are left for the operator.

```python
DECLINED = "invitation_declined"  # listed in Extension.erasure_reasons


def decline(org_id: int) -> None:
    if not purge_unused_workspace(org_id, reason=DECLINED):
        logger.info("workspace %s was already used or erased; nothing to take back", org_id)
```

The sample extension offers it as `six-community sample purge-unused --org-id N`.

## Test it

Install the package into the API test environment and enable it in your tests.
The `settings` fixture of `services/api/tests/conftest.py` gives every test its
own database, and `init_db()` creates your tables because loading the extension
imports `models_module`. `services/api/tests/fixtures/extensions/sample_extension`
is a complete example; `services/api/tests/extension_site.py` registers it through
real entry points without building a wheel, and the `test_extension_*.py` files
show the checks worth repeating for your own extension: routes per deployable,
gateway reachability of every operation, the CLI, the migrations and every hook,
including how each one fails (`test_extension_identity_hooks.py`,
`test_extension_privacy_hooks.py`, `test_extension_usage_policy.py`,
`test_extension_api_key_scopes.py`, `test_extension_model_access.py`,
`test_extension_login_gate.py`, `test_extension_account_created.py`,
`test_extension_account_confirmed.py`, `test_extension_before_list.py` and
`test_extension_mail_layout.py`). `test_extension_hooks_inert.py`,
`test_usage_policy_inert.py` and `test_extension_points_inert.py` show that
signup, sign-in, email confirmation, `/auth/me`, the legal gate, the figure list,
export, erasure, journal replay, metering and its limit answers, API key scopes,
the model catalog and the mails answer and store exactly what the community does
when no hook is set, and when every hook keeps the community decision.
