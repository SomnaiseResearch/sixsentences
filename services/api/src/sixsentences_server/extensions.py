"""Operator-installed extensions: discovery and the contributions they declare.

An extension is a separately installed Python package that registers a factory
under the ``sixsentences.extensions`` entry point group. It is loaded only when
its name is listed in ``SIX_EXTENSIONS``. Without that setting nothing is
discovered or imported, and the community behaves as if this module did not
exist.

An extension can add routers to a deployable, deployables of its own, gateway
rules for its paths, command groups under ``six-community``, and tables with an
Alembic branch of their own. The modules that consume a contribution check it
there: ``api/gateway.py`` the deployables and rules, ``api/services.py`` the
routers, ``cli.py`` the command groups and ``migrations.py`` the branches.

It can also take part in signup, sign-in, account creation and confirmation,
``/auth/me``, the legal gate, the legal documents, workspace lists, account
export, account erasure and the erasure journal through hooks, open its
operations to API keys, decide model access, lay out community mails and provide
the usage policy. This module checks their shape
when the extension loads; ``extension_hooks`` runs the ones that need a database
session and applies their failure rules, and ``core/usage_policy.py`` checks the
answers of a usage policy. Extensions import community internals only through
``extension_api``.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
from importlib import import_module
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sixsentences_server.config import ExtensionSettings

if TYPE_CHECKING:
    import typer
    from fastapi import APIRouter
    from sqlalchemy.orm import Session

    from sixsentences_server.api.context import AppContext
    from sixsentences_server.api.gateway import GatewayRule
    from sixsentences_server.config import Settings
    from sixsentences_server.core.auth import AuthContext
    from sixsentences_server.core.db import Org, User
    from sixsentences_server.core.legal import LegalDocuments
    from sixsentences_server.core.usage_policy import UsagePolicy
    from sixsentences_server.mail.templates import MailLayout
    from sixsentences_server.ops.erasure_ledger import ErasureEvent

ENTRY_POINT_GROUP = "sixsentences.extensions"

_WORD = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_CALLABLE_HOOKS = (
    "signup_open",
    "signup_gate",
    "account_fields",
    "erasure_blockers",
    "before_erasure",
    "export_tables",
    "model_access",
    "login_allowed",
    "account_created",
    "account_confirmed",
    "before_list",
    "mail_layout",
)
_LEGAL_DOCUMENT_METHODS = (
    "versions",
    "acceptance",
    "privacy_notice",
    "age_declaration",
    "marketing_declaration",
    "participant_notice",
)
_USAGE_POLICY_METHODS = ("profile", "weights", "window", "allowance", "record", "limit_response")


AccountOrigin = Literal["signup", "google", "setup", "command", "member"]
ListedCollection = Literal["figures"]


class ExtensionError(RuntimeError):
    """An enabled extension is missing, invalid, or conflicts with the community or another one."""


@dataclass(frozen=True)
class RouterSpec:
    """Routes an extension adds to one deployable.

    ``deployable`` is a community deployable or one an enabled extension declares.
    ``build`` is called once for every application that serves the deployable and
    returns a new router, whose routes are mounted after the community routes.
    An ``internal`` router serves only calls between deployables on the backend
    network: no gateway rule may match its routes, so the gateway answers them
    with 404, and the extension authenticates their callers itself.
    """

    deployable: str
    build: Callable[[AppContext], APIRouter]
    internal: bool = False


class SignupDecision(StrEnum):
    """What a signup gate decides about one attempt to create an account.

    ``ALLOW`` admits the attempt even while public signup is closed, ``DENY``
    refuses it, and ``DEFER`` leaves the decision to the community.
    """

    ALLOW = "allow"
    DENY = "deny"
    DEFER = "defer"


@dataclass(frozen=True)
class SignupAttempt:
    """One attempt to create an account, as a signup gate sees it.

    ``email`` is the normalized address the account would get; for Google it is
    the address Google verified. ``headers`` holds the request headers under
    lower-case names, every value of a repeated header joined with ", ", and
    without credentials (authorization, cookie, proxy-authorization,
    set-cookie). ``payload`` is the validated request body without the password
    and without the Google credential. Only ``method`` appears in the repr, so a
    traceback or log line never shows the rest.
    """

    method: Literal["password", "google"]
    email: str = field(repr=False)
    headers: Mapping[str, str] = field(repr=False)
    payload: Mapping[str, Any] = field(repr=False)


@dataclass(frozen=True)
class ErasureBlocker:
    """A reason to refuse an account deletion for now; nothing is journaled or erased.

    ``status`` is 409 when the account holder can resolve the reason and 503 when
    the check could not run. The response detail is ``{"code": code}``.
    """

    status: int
    code: str

    def __post_init__(self) -> None:
        if self.status not in (409, 503):
            raise ValueError(f"an erasure blocker answers 409 or 503, not {self.status!r}")
        if not isinstance(self.code, str) or not _WORD.fullmatch(self.code):
            raise ValueError(f"an erasure blocker code is a lower-case word, not {self.code!r}")


@dataclass(frozen=True)
class ModelAccess:
    """Which chat models an account may use.

    ``unlocked`` lets the account choose the catalog's locked models, and
    ``GET /models`` shows them unlocked. ``scope`` is the lower-case word
    ``GET /models`` reports as ``scope``.
    """

    unlocked: bool
    scope: str

    def __post_init__(self) -> None:
        if not isinstance(self.unlocked, bool):
            raise ValueError(f"unlocked is True or False, not {self.unlocked!r}")
        if not isinstance(self.scope, str) or not _WORD.fullmatch(self.scope):
            raise ValueError(f"a model access scope is a lower-case word, not {self.scope!r}")


@dataclass(frozen=True)
class ErasureSubject:
    """A kind of erasure an extension records in the erasure journal.

    ``name`` is stored as the subject of the journal events. After a restore,
    ``replay`` erases the subject of one event again and returns True, or returns
    False when the restored data no longer holds it.
    """

    name: str
    replay: Callable[[Session, ErasureEvent, Settings], bool]


@dataclass(frozen=True)
class Extension:
    """Everything one extension contributes; only ``name`` is required.

    ``name`` is the name it is registered and listed under. ``deployables`` run
    with ``SIX_SERVICE=<name>`` and serve health checks plus the routers mounted
    on them. ``gateway_rules`` follow the community rules, so they route only
    paths no community rule claims. ``cli`` returns command groups by name.
    ``models_module`` is imported when the extension loads, which adds its
    tables to the community metadata. ``migrations`` is the version directory
    of its Alembic branch.

    The hooks below default to the community behaviour. ``signup_open`` can
    close public signup and ``signup_gate`` decides single attempts.
    ``account_fields`` adds fields to ``/auth/me``. ``legal_gate_exempt`` names
    extension operations that stay usable while account notices wait for
    acceptance. ``legal_documents`` provides the versions, declarations and
    texts of those notices. ``erasure_blockers`` can refuse an account deletion,
    ``before_erasure`` removes the extension's rows before the community erases
    an account or workspace, and ``export_tables`` adds tables to the account
    export. ``erasure_subjects`` and ``erasure_reasons`` extend the vocabulary
    of the erasure journal. ``usage_policy`` decides what workspaces may use and
    how a limit is answered. ``api_key_scopes`` opens operations of the
    extension to API keys that hold a community scope. ``model_access`` decides
    which chat models an account may use. ``login_allowed`` can refuse a sign-in
    once the credentials are verified, ``account_created`` adds the extension's
    rows in the transaction that creates an account, and ``account_confirmed``
    in the one that spends an email confirmation link. ``before_list`` can add
    rows to a workspace list, such as its figures, right before the list is read.
    ``mail_layout`` gives community mails the deployment's look without changing
    their texts. docs/EXTENSIONS.md describes when each one runs and what happens
    when it fails.
    """

    name: str
    deployables: tuple[str, ...] = ()
    routers: tuple[RouterSpec, ...] = ()
    gateway_rules: tuple[GatewayRule, ...] = ()
    cli: Callable[[], Mapping[str, typer.Typer]] | None = None
    models_module: str | None = None
    migrations: Path | None = None
    signup_open: Callable[[Session], bool] | None = None
    signup_gate: Callable[[Session, SignupAttempt], SignupDecision] | None = None
    account_fields: Callable[[Session, User], Mapping[str, Any]] | None = None
    legal_gate_exempt: frozenset[tuple[str, str]] = frozenset()
    legal_documents: LegalDocuments | None = None
    erasure_blockers: Callable[[Session, User, Org | None], Sequence[ErasureBlocker]] | None = None
    before_erasure: Callable[[Session, Literal["workspace", "member"], int], None] | None = None
    export_tables: Callable[[Session, User], Mapping[str, Sequence[Mapping[str, Any]]]] | None = (
        None
    )
    erasure_subjects: tuple[ErasureSubject, ...] = ()
    erasure_reasons: frozenset[str] = frozenset()
    usage_policy: UsagePolicy | None = None
    api_key_scopes: Mapping[tuple[str, str], str] = field(default_factory=dict, hash=False)
    model_access: Callable[[Session, AuthContext], ModelAccess] | None = None
    login_allowed: Callable[[Session, User], bool] | None = None
    account_created: Callable[[Session, User, AccountOrigin], None] | None = None
    mail_layout: Callable[[MailLayout], str] | None = None
    account_confirmed: Callable[[Session, User], None] | None = None
    before_list: Callable[[Session, AuthContext, ListedCollection], None] | None = None


@lru_cache(maxsize=1)
def loaded() -> tuple[Extension, ...]:
    """Load the extensions named in ``SIX_EXTENSIONS``, in that order, or fail closed.

    Every consumer in a process shares the result, so factories run once.
    """
    names = _enabled_names(ExtensionSettings().extensions)
    if not names:
        return ()
    registered = _registered()
    found = tuple(_load(name, registered.get(name, ())) for name in names)
    _check_together(found)
    return found


def legal_gate_exempt() -> frozenset[tuple[str, str]]:
    """The operations enabled extensions exempt from the legal gate, as (METHOD, path)."""
    return frozenset().union(*(extension.legal_gate_exempt for extension in loaded()))


def legal_documents() -> LegalDocuments | None:
    """The legal documents an enabled extension provides, if one does."""
    for extension in loaded():
        if extension.legal_documents is not None:
            return extension.legal_documents
    return None


def api_key_scopes() -> dict[tuple[str, str], str]:
    """The scope an API key needs for each operation enabled extensions open to API keys."""
    return {
        operation: scope
        for extension in loaded()
        for operation, scope in extension.api_key_scopes.items()
    }


def mail_layout() -> tuple[str, Callable[[MailLayout], str]] | None:
    """The mail layout an enabled extension provides, with that extension's name, if one does."""
    for extension in loaded():
        if extension.mail_layout is not None:
            return (extension.name, extension.mail_layout)
    return None


def model_access() -> tuple[str, Callable[[Session, AuthContext], ModelAccess]] | None:
    """The model access an enabled extension decides, with that extension's name, if one does."""
    for extension in loaded():
        if extension.model_access is not None:
            return (extension.name, extension.model_access)
    return None


def usage_policy() -> tuple[str, UsagePolicy] | None:
    """The usage policy an enabled extension provides, with that extension's name, if one does."""
    for extension in loaded():
        if extension.usage_policy is not None:
            return (extension.name, extension.usage_policy)
    return None


def erasure_subjects() -> dict[str, tuple[str, ErasureSubject]]:
    """The journal subjects of enabled extensions by name, with the extension declaring each."""
    return {
        subject.name: (extension.name, subject)
        for extension in loaded()
        for subject in extension.erasure_subjects
    }


def erasure_reasons() -> frozenset[str]:
    """The journal reasons enabled extensions add to the community's."""
    return frozenset().union(*(extension.erasure_reasons for extension in loaded()))


def _enabled_names(setting: str) -> tuple[str, ...]:
    """Parse the comma-separated setting; a name listed twice is a mistake."""
    names = tuple(name.strip() for name in setting.split(",") if name.strip())
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise ExtensionError(f"SIX_EXTENSIONS lists {', '.join(repeated)} more than once")
    return names


def _registered() -> dict[str, tuple[EntryPoint, ...]]:
    """Every installed entry point of the extension group, by name."""
    found: dict[str, tuple[EntryPoint, ...]] = {}
    for entry in entry_points(group=ENTRY_POINT_GROUP):
        found[entry.name] = (*found.get(entry.name, ()), entry)
    return found


def _load(name: str, candidates: tuple[EntryPoint, ...]) -> Extension:
    """Create the extension registered as ``name`` and import its models."""
    if not candidates:
        raise ExtensionError(
            f"SIX_EXTENSIONS lists {name!r}, but no installed package registers it "
            f"in the {ENTRY_POINT_GROUP!r} entry point group"
        )
    if len(candidates) > 1:
        raise ExtensionError(
            f"extension {name!r} is registered by more than one installed package "
            f"({_packages(candidates)}); keep exactly one"
        )
    extension = _create(name, candidates[0])
    if extension.migrations is not None and not Path(extension.migrations).is_dir():
        raise ExtensionError(
            f"extension {name!r} names {extension.migrations} as its migrations, "
            "which is not a directory"
        )
    _check_hooks(extension)
    if extension.models_module is not None:
        _import_models(name, extension.models_module)
    return extension


def _create(name: str, entry: EntryPoint) -> Extension:
    """Call the registered factory and check that it describes ``name``."""
    try:
        extension = entry.load()()
    except ExtensionError:
        raise
    except Exception as exc:
        raise ExtensionError(f"extension {name!r} could not be loaded: {exc}") from exc
    if not isinstance(extension, Extension):
        raise ExtensionError(
            f"the factory of extension {name!r} returned {type(extension).__name__}, "
            "not an Extension"
        )
    if extension.name != name:
        raise ExtensionError(
            f"extension {name!r} calls itself {extension.name!r}; "
            "the registered and the declared name must match"
        )
    return extension


def _check_hooks(extension: Extension) -> None:
    """Refuse hooks of the wrong shape before anything calls them."""
    name = extension.name
    for hook in _CALLABLE_HOOKS:
        value = getattr(extension, hook)
        if value is not None and not callable(value):
            raise ExtensionError(f"extension {name!r} sets {hook} to {value!r}, not a callable")
        if value is not None:
            _check_synchronous(name, hook, value)
    if not isinstance(extension.legal_gate_exempt, frozenset):
        raise ExtensionError(
            f"extension {name!r} lists its legal gate exemptions as "
            f"{type(extension.legal_gate_exempt).__name__}, not a frozenset"
        )
    for operation in sorted(extension.legal_gate_exempt, key=repr):
        if not _is_operation(operation):
            raise ExtensionError(
                f"extension {name!r} exempts {operation!r} from the legal gate; "
                "name each operation as (METHOD, '/path')"
            )
    if extension.legal_documents is not None:
        from sixsentences_server.core.legal import LegalDocuments

        if not isinstance(extension.legal_documents, LegalDocuments):
            raise ExtensionError(
                f"extension {name!r} provides {type(extension.legal_documents).__name__} "
                "as its legal documents, which lacks methods of LegalDocuments"
            )
        for method in _LEGAL_DOCUMENT_METHODS:
            _check_synchronous(
                name, f"legal_documents.{method}", getattr(extension.legal_documents, method)
            )
    if extension.usage_policy is not None:
        from sixsentences_server.core.usage_policy import UsagePolicy

        if not isinstance(extension.usage_policy, UsagePolicy):
            raise ExtensionError(
                f"extension {name!r} provides {type(extension.usage_policy).__name__} "
                "as its usage policy, which lacks methods of UsagePolicy"
            )
        for method in _USAGE_POLICY_METHODS:
            _check_synchronous(
                name, f"usage_policy.{method}", getattr(extension.usage_policy, method)
            )
    _check_erasure_vocabulary(extension)
    _check_api_key_scopes(extension)


def _check_synchronous(name: str, hook: str, value: object) -> None:
    """Refuse a hook that a plain call would not run to its end.

    Calling an async function or a generator function only creates a coroutine
    or a generator; the community calls hooks synchronously and would go on as
    if the hook had done its work.
    """
    candidates = [value]
    if not inspect.isroutine(value) and not inspect.isclass(value):
        candidates.extend(
            vars(klass)["__call__"] for klass in type(value).__mro__ if "__call__" in vars(klass)
        )
    for candidate in candidates:
        if (
            inspect.iscoroutinefunction(candidate)
            or inspect.isasyncgenfunction(candidate)
            or inspect.isgeneratorfunction(candidate)
        ):
            raise ExtensionError(
                f"extension {name!r} sets {hook} to an async or generator function; the "
                "community calls hooks synchronously, so it has to return its answer"
            )


def _is_operation(operation: object) -> bool:
    """Whether ``operation`` is a (METHOD, '/path') pair the legal gate can compare."""
    if not isinstance(operation, tuple) or len(operation) != 2:
        return False
    method, path = operation
    return (
        method in _METHODS
        and isinstance(path, str)
        and path.startswith("/")
        and not any(character.isspace() for character in path)
    )


def _check_erasure_vocabulary(extension: Extension) -> None:
    """Refuse journal subjects and reasons the journal could not store or tell apart."""
    from sixsentences_server.ops.erasure_ledger import COMMUNITY_SUBJECTS

    name = extension.name
    if not isinstance(extension.erasure_subjects, tuple):
        raise ExtensionError(
            f"extension {name!r} lists its erasure subjects as "
            f"{type(extension.erasure_subjects).__name__}, not a tuple"
        )
    seen: set[str] = set()
    for subject in extension.erasure_subjects:
        if not isinstance(subject, ErasureSubject) or not callable(subject.replay):
            raise ExtensionError(
                f"extension {name!r} lists {subject!r} as an erasure subject, "
                "not an ErasureSubject with a replay callable"
            )
        _check_synchronous(name, f"the replay of erasure subject {subject.name!r}", subject.replay)
        if not isinstance(subject.name, str) or not _WORD.fullmatch(subject.name):
            raise ExtensionError(
                f"extension {name!r} names an erasure subject {subject.name!r}; "
                "use a lower-case word of letters, digits and underscores"
            )
        if subject.name in COMMUNITY_SUBJECTS:
            raise ExtensionError(
                f"extension {name!r} declares the erasure subject {subject.name!r}, "
                "which the community already uses"
            )
        if subject.name in seen:
            raise ExtensionError(
                f"extension {name!r} declares the erasure subject {subject.name!r} twice"
            )
        seen.add(subject.name)
    if not isinstance(extension.erasure_reasons, frozenset):
        raise ExtensionError(
            f"extension {name!r} lists its erasure reasons as "
            f"{type(extension.erasure_reasons).__name__}, not a frozenset"
        )
    for reason in sorted(extension.erasure_reasons, key=repr):
        if not isinstance(reason, str) or not _WORD.fullmatch(reason):
            raise ExtensionError(
                f"extension {name!r} names an erasure reason {reason!r}; "
                "use a lower-case word of letters, digits and underscores"
            )


def _check_api_key_scopes(extension: Extension) -> None:
    """Refuse API key scopes the community could not check or would not grant."""
    from sixsentences_server.core.auth import API_KEY_SCOPE_CATALOG

    name = extension.name
    if not isinstance(extension.api_key_scopes, Mapping):
        raise ExtensionError(
            f"extension {name!r} lists its API key scopes as "
            f"{type(extension.api_key_scopes).__name__}, not a mapping"
        )
    for operation, scope in extension.api_key_scopes.items():
        if not _is_operation(operation):
            raise ExtensionError(
                f"extension {name!r} names {operation!r} for an API key scope; "
                "name each operation as (METHOD, '/path')"
            )
        method, path = operation
        if method == "DELETE":
            raise ExtensionError(
                f"extension {name!r} opens DELETE {path} to API keys; "
                "deleting stays with interactive sessions"
            )
        if scope not in API_KEY_SCOPE_CATALOG:
            raise ExtensionError(
                f"extension {name!r} opens {method} {path} to the scope {scope!r}, which is "
                f"none of the community scopes ({', '.join(API_KEY_SCOPE_CATALOG)})"
            )


def _check_together(found: tuple[Extension, ...]) -> None:
    """Refuse a second provider of one point, and an operation or subject claimed twice."""
    for provided, what in (
        ("legal_documents", "legal documents"),
        ("usage_policy", "usage policy"),
        ("model_access", "model access"),
        ("mail_layout", "mail layout"),
    ):
        providers = [
            extension.name for extension in found if getattr(extension, provided) is not None
        ]
        if len(providers) > 1:
            raise ExtensionError(
                f"extensions {', '.join(repr(name) for name in providers)} all provide the "
                f"{what}; enable only one of them"
            )
    openers: dict[tuple[str, str], str] = {}
    for extension in found:
        for method, path in extension.api_key_scopes:
            if (method, path) in openers:
                raise ExtensionError(
                    f"extension {extension.name!r} opens {method} {path} to API keys, which "
                    f"extension {openers[(method, path)]!r} already opens"
                )
            openers[(method, path)] = extension.name
    owners: dict[str, str] = {}
    for extension in found:
        for subject in extension.erasure_subjects:
            if subject.name in owners:
                raise ExtensionError(
                    f"extension {extension.name!r} declares the erasure subject "
                    f"{subject.name!r}, which extension {owners[subject.name]!r} already declares"
                )
            owners[subject.name] = extension.name


def _import_models(name: str, module: str) -> None:
    """Import the module that declares the tables of extension ``name``."""
    try:
        import_module(module)
    except Exception as exc:
        raise ExtensionError(
            f"the models of extension {name!r} ({module}) could not be imported: {exc}"
        ) from exc


def _packages(candidates: tuple[EntryPoint, ...]) -> str:
    """Name the distributions behind ``candidates`` for an error message."""
    return ", ".join(
        sorted(
            f"{entry.dist.name} {entry.dist.version}" if entry.dist else entry.value
            for entry in candidates
        )
    )
