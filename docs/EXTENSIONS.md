# Extensions

An extension is a separately packaged Python distribution that adds routes,
deployables, gateway rules, `six-community` command groups and database tables to
the API without changing community files. It is inert until the operator names it
in `SIX_EXTENSIONS`: without that setting nothing is discovered or imported, and
the route table, the gateway, the CLI and the migrations are exactly the
community ones.

| Contribution | `Extension` field | Effect |
| --- | --- | --- |
| Routers | `routers=(RouterSpec("identity", build),)` | mounted after the community routes of that deployable, and in the all-in-one application |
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
cannot be loaded. An API process also stops when a router names an unknown
deployable, when a gateway rule is invalid, when another route already answers one
of its routes or the gateway would send it elsewhere, and when a deployable takes
a name that is in use; the CLI stops when a command group does. Remove a broken
extension from `SIX_EXTENSIONS` to run the community commands again.

To remove an extension whose migrations ran, take its branch down while it is
still enabled, then remove it from `SIX_EXTENSIONS`; otherwise Alembic stops at a
revision it cannot find:

```python
from pathlib import Path

import alembic.command

from sixsentences_server.extension_api import alembic_config

alembic.command.downgrade(alembic_config(Path("alembic.ini")), "notes@base")
```

## Test it

Install the package into the API test environment and enable it in your tests.
The `settings` fixture of `services/api/tests/conftest.py` gives every test its
own database, and `init_db()` creates your tables because loading the extension
imports `models_module`. `services/api/tests/fixtures/extensions/sample_extension`
is a complete example; `services/api/tests/extension_site.py` registers it through
real entry points without building a wheel, and the `test_extension_*.py` files
show the checks worth repeating for your own extension: routes per deployable,
gateway reachability of every operation, the CLI and the migrations.
