# Extensions

An extension is a separately packaged Python distribution that adds routes,
deployables, gateway rules, `six-community` command groups and database tables to
the API, and takes part in signup, account notices, account export and erasure
through [hooks](#hooks), without changing community files. It is inert until the
operator names it in `SIX_EXTENSIONS`: without that setting nothing is discovered
or imported, and the route table, the gateway, the CLI, the migrations and every
hooked decision are exactly the community ones.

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
changelog. The package exposes a factory that takes no arguments:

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

- `build` runs once for every application that serves the deployable. Protect
  routes with `require_session`, `require_owner` or `require_auth`; API keys are
  refused on extension routes, and the public OpenAPI document
  (`/public-api/openapi.json`) does not list them.
- A route may not answer a request that a community route or an earlier extension
  route already answers. That includes a different parameter name for the same
  path and a fixed path that a parameter matches: `GET /runs/summary` is answered
  by the community `GET /runs/{run_id}`.
- The gateway has to send every route to the deployable it is mounted on. Add a
  rule unless a community rule already does; `/auth/...` goes to `identity`, for
  example. Patterns use the regular expressions that Python and Caddy (RE2) both
  understand, without whitespace, quotes, braces or `#`.
- Declare tables on `extension_api.Base`, so foreign keys to `orgs` and `users`
  resolve. The first revision in `migrations/` has `down_revision = None`, a
  `branch_labels` entry with the extension name, and `depends_on` set to the
  community revision that created the tables it refers to, such as
  `"20260912_0001"`. The application creates missing tables when it starts, so a
  revision that creates a table skips it when it already exists, as the sample's
  revision does.
- Read your own settings with your own `pydantic_settings.BaseSettings`; the
  community settings ignore `SIX_` variables they do not know.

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
and when an erasure subject is taken. An API process also stops when a router
names an unknown deployable, when a gateway rule is invalid, when another route
already answers one of its routes or the gateway would send it elsewhere (for
an internal router, anywhere), when a deployable takes a name that is in use, when a legal gate exemption names a
community operation, and when the legal documents an extension provides cannot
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

Hooks let an extension take part in decisions the community makes about accounts
and their data. Each one is an optional field of `Extension`; left unset, the
community decides exactly as it does without extensions, and no hook opens a
database session that the community would not open. Hooks receive the
SQLAlchemy session of the request or command that runs them and community rows
such as `User` and `Org`. All types below are exported by `extension_api`.

The community calls every hook synchronously, extension by extension in the order
of `SIX_EXTENSIONS`. That order matters when the tables of one extension refer to
another's: list the extension whose rows have to go first, its `before_erasure`
runs first. An async function, an async generator or a generator function (or an
object whose call is one of them) would only return a coroutine or a generator
without doing its work, so loading an extension that uses one for a hook, an
erasure replay or a legal documents method stops with an `ExtensionError`.

| Hook | `Extension` field | Default | When the hook fails |
| --- | --- | --- | --- |
| Open signup | `signup_open(session) -> bool` | `SIX_SELF_SIGNUP` decides | signup stays closed |
| Signup gate | `signup_gate(session, attempt) -> SignupDecision` | the open signup decision | the attempt is refused |
| Account fields | `account_fields(session, user) -> Mapping[str, Any]` | `/auth/me` unchanged | the request fails |
| Legal gate exemptions | `legal_gate_exempt: frozenset[tuple[str, str]]` | none | startup stops |
| Legal documents | `legal_documents: LegalDocuments` | `CommunityLegalDocuments` | nothing is stored |
| Erasure blockers | `erasure_blockers(session, user, org) -> Sequence[ErasureBlocker]` | nothing blocks | the deletion is refused |
| Erasure participant | `before_erasure(session, scope, identifier) -> None` | nothing to erase | the erasure rolls back |
| Account export | `export_tables(session, user) -> Mapping[str, Sequence[Mapping[str, Any]]]` | community tables | the export fails |
| Erasure journal | `erasure_subjects: tuple[ErasureSubject, ...]`, `erasure_reasons: frozenset[str]` | community vocabulary | replay refuses |

Gates fail closed: a check that raises or answers something other than the
documented values refuses, and the log names the extension and the exception type
only, never the attempt or the exception text. Hooks that add or remove data never
lose it quietly: when they raise, collide or answer the wrong shape, the request
or command stops with an `ExtensionError` that names the extension and its
transaction rolls back.
`services/api/tests/fixtures/extensions/sample_extension` implements every hook
(`identity.py` and `privacy.py`).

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
account it admits: no hook runs once the account exists, and the signup can still
fail after the gates, for example on a weak password. An invitation that may be
used once therefore needs its own atomic consumption, such as a single statement
that deletes the invitation row and reports whether it was there.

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
each acceptance. A provider implements `LegalDocuments`; subclass
`CommunityLegalDocuments` to change only part of it.

```python
class LegalDocuments(Protocol):
    def versions(self) -> LegalVersions: ...
    def acceptance(self, user: User, kind: Literal["terms", "agreement"]) -> tuple[str, str]: ...
    def privacy_notice(self, user: User) -> tuple[str, str]: ...
    def age_declaration(self, user: User) -> str: ...
    def marketing_declaration(self, user: User) -> str: ...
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

Without a provider the community documents apply: the versions are
`SIX_TERMS_VERSION`, `SIX_PRIVACY_VERSION` and `SIX_DPA_VERSION`, or
`community-operator-v1` when they are unset; the agreement id is
`operator_agreement`, the age version `operator-age-v1`; declarations name the
document and version without content, and the privacy notice stores the address
of `/privacy`. When most accounts hold another version than the one in use, an API
process logs a warning at startup, because with `SIX_ENFORCE_LEGAL_ACCEPTANCE`
every such account is asked to accept again.

Only one enabled extension may provide the documents; a second stops loading, and
a provider whose `versions()` fails stops every API process at startup. A provider
that raises, or answers an empty declaration or invalid versions, fails the signup
or acceptance, and its transaction stores neither the account nor any evidence.

```python
VERSIONS = LegalVersions(terms="2027-01", privacy="2027-01", agreement="1.2")


class Documents(CommunityLegalDocuments):
    def versions(self) -> LegalVersions:
        return VERSIONS

    def acceptance(self, user: User, kind: Literal["terms", "agreement"]) -> tuple[str, str]:
        if kind == "terms":
            return f"I accept the terms version {VERSIONS.terms}.", TERMS
        return f"I accept the agreement version {VERSIONS.agreement}.", AGREEMENT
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

## Test it

Install the package into the API test environment and enable it in your tests.
The `settings` fixture of `services/api/tests/conftest.py` gives every test its
own database, and `init_db()` creates your tables because loading the extension
imports `models_module`. `services/api/tests/fixtures/extensions/sample_extension`
is a complete example; `services/api/tests/extension_site.py` registers it through
real entry points without building a wheel, and the `test_extension_*.py` files
show the checks worth repeating for your own extension: routes per deployable,
gateway reachability of every operation, the CLI, the migrations and every hook,
including how each one fails (`test_extension_identity_hooks.py` and
`test_extension_privacy_hooks.py`). `test_extension_hooks_inert.py` shows that
signup, sign-in, `/auth/me`, the legal gate, export, erasure and journal replay
answer and store exactly what the community does when no hook is set.
