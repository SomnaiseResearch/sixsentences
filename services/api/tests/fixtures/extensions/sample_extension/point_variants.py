"""Extensions for the tests of API key scopes, model access, the login gate, account
creation and confirmation, workspace lists and the mail layout: one whose points keep
every community decision, and others that each change one decision or break one rule.
"""

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import insert, select, text
from sqlalchemy.orm import Session

from sixsentences_server.extension_api import (
    AppContext,
    AuthContext,
    CommunityLegalDocuments,
    Extension,
    MailLayout,
    ModelAccess,
    ParticipantNotice,
    RouterSpec,
    User,
    community_mail_layout,
    require_auth,
)

from .models import notes

REPORT = "/auth/sample-report"
INTERNAL_REPORT = "/internal/sample-report"
ASKED: list[str] = []
CREATED: list[tuple[str, str, str]] = []
CONFIRMED: list[tuple[str, bool]] = []
LISTED: list[tuple[str, int, str]] = []
EXAMPLE_TITLE = "Example figure"


def _report(path: str) -> Callable[[AppContext], APIRouter]:
    """A router with one route at ``path`` that answers any signed-in caller."""

    def build(ctx: AppContext) -> APIRouter:
        router = APIRouter(dependency_overrides_provider=ctx.app)

        @router.get(path)
        def report(auth: AuthContext = Depends(require_auth)) -> dict[str, int]:
            """The caller's workspace."""
            return {"org_id": auth.org_id}

        return router

    return build


def _broken(*_: object) -> Any:
    raise RuntimeError("the decision is broken")


def neutral_points() -> Extension:
    """Serves a route of its own and keeps every community decision."""
    return Extension(
        name="neutral_points",
        routers=(RouterSpec("identity", _report(REPORT)),),
        model_access=lambda session, ctx: ModelAccess(unlocked=True, scope="community"),
        login_allowed=lambda session, user: True,
        account_created=lambda session, user, origin: None,
        account_confirmed=lambda session, user: None,
        before_list=lambda session, ctx, collection: None,
        mail_layout=community_mail_layout,
        legal_documents=CommunityLegalDocuments(),
    )


def scoped_route() -> Extension:
    """Opens its one route to API keys that hold the research read scope."""
    return Extension(
        name="scoped_route",
        routers=(RouterSpec("identity", _report(REPORT)),),
        api_key_scopes={("GET", REPORT): "research:read"},
    )


class _FailingNotice(CommunityLegalDocuments):
    def participant_notice(self, language: Any, study_privacy_url: str) -> ParticipantNotice:
        raise RuntimeError("the notice is broken")


class _VagueNotice(CommunityLegalDocuments):
    def participant_notice(self, language: Any, study_privacy_url: str) -> Any:
        return {"privacy_url": "https://operator.example/privacy", "hosting": "Somewhere."}


class _UnsafeNotice(CommunityLegalDocuments):
    def participant_notice(self, language: Any, study_privacy_url: str) -> ParticipantNotice:
        return ParticipantNotice(privacy_url="javascript:alert(1)", hosting="Somewhere.")


class _AwaitedNotice(CommunityLegalDocuments):
    async def participant_notice(  # type: ignore[override]
        self, language: Any, study_privacy_url: str
    ) -> ParticipantNotice:
        return ParticipantNotice(privacy_url="", hosting="Somewhere.")


def failing_notice() -> Extension:
    """Cannot give the operator's part of a participant notice."""
    return Extension(name="failing_notice", legal_documents=_FailingNotice())


def vague_notice() -> Extension:
    """Gives the operator's part of a participant notice as a dict."""
    return Extension(name="vague_notice", legal_documents=_VagueNotice())


def unsafe_notice() -> Extension:
    """Links a participant privacy notice that is not an HTTPS address."""
    return Extension(name="unsafe_notice", legal_documents=_UnsafeNotice())


def async_notice() -> Extension:
    """Gives the operator's part of a participant notice from an async method."""
    return Extension(name="async_notice", legal_documents=_AwaitedNotice())


def internal_scope() -> Extension:
    """Opens the route of its internal router to API keys."""
    return Extension(
        name="internal_scope",
        routers=(RouterSpec("identity", _report(INTERNAL_REPORT), internal=True),),
        api_key_scopes={("GET", INTERNAL_REPORT): "research:read"},
    )


def misrouted_scope() -> Extension:
    """Opens its route to API keys but lists something else as a router."""
    return Extension(
        name="misrouted_scope",
        routers=("not a router",),  # type: ignore[arg-type]
        api_key_scopes={("GET", REPORT): "research:read"},
    )


def community_scope() -> Extension:
    """Opens a community operation to API keys."""
    return Extension(name="community_scope", api_key_scopes={("GET", "/runs"): "research:write"})


def session_scope() -> Extension:
    """Opens a community operation that only interactive sessions may call."""
    return Extension(
        name="session_scope", api_key_scopes={("POST", "/auth/password"): "research:write"}
    )


def unserved_scope() -> Extension:
    """Opens an operation no route of it answers."""
    return Extension(name="unserved_scope", api_key_scopes={("GET", REPORT): "research:read"})


def foreign_scope() -> Extension:
    """Opens an operation of the sample extension."""
    return Extension(
        name="foreign_scope", api_key_scopes={("POST", "/sample/notes"): "research:write"}
    )


def twice_scope() -> Extension:
    """Opens the operation the sample extension already opens."""
    return Extension(name="twice_scope", api_key_scopes={("GET", "/sample/notes"): "research:read"})


def unknown_scope() -> Extension:
    """Opens its route to a scope the community does not know."""
    return Extension(
        name="unknown_scope",
        routers=(RouterSpec("identity", _report(REPORT)),),
        api_key_scopes={("GET", REPORT): "notes:read"},
    )


def delete_scope() -> Extension:
    """Opens a delete operation to API keys."""
    return Extension(name="delete_scope", api_key_scopes={("DELETE", REPORT): "research:write"})


def malformed_scope() -> Extension:
    """Names an operation as one string."""
    return Extension(
        name="malformed_scope",
        api_key_scopes={f"GET {REPORT}": "research:read"},  # type: ignore[dict-item]
    )


def listed_scopes() -> Extension:
    """Lists its scopes instead of mapping operations to them."""
    return Extension(
        name="listed_scopes",
        api_key_scopes=[(("GET", REPORT), "research:read")],  # type: ignore[arg-type]
    )


def locked_models() -> Extension:
    """Keeps the locked models locked for every account."""
    return Extension(
        name="locked_models",
        model_access=lambda session, ctx: ModelAccess(unlocked=False, scope="limited"),
    )


def failing_model_access() -> Extension:
    """Cannot decide which models an account may use."""
    return Extension(name="failing_model_access", model_access=_broken)


def vague_model_access() -> Extension:
    """Answers with a mapping instead of a ModelAccess."""
    return Extension(
        name="vague_model_access", model_access=lambda session, ctx: {"unlocked": True}
    )


def wordless_model_access() -> Extension:
    """Names its scope with words a client cannot compare."""
    return Extension(
        name="wordless_model_access",
        model_access=lambda session, ctx: ModelAccess(unlocked=True, scope="Full Access"),
    )


def _breaking(session: Session, ctx: AuthContext) -> ModelAccess:
    session.execute(text("SELECT missing FROM no_such_table"))
    return ModelAccess(unlocked=True, scope="community")


def breaking_model_access() -> Extension:
    """Fails on a query of its own inside the request's transaction."""
    return Extension(name="breaking_model_access", model_access=_breaking)


async def _awaited(session: Session, ctx: AuthContext) -> ModelAccess:
    return ModelAccess(unlocked=True, scope="community")


def async_model_access() -> Extension:
    """Decides in a coroutine function."""
    return Extension(name="async_model_access", model_access=_awaited)


def closing_login() -> Extension:
    """Refuses the sign-in of accounts whose address starts with ``closed``."""
    return Extension(
        name="closing_login",
        login_allowed=lambda session, user: not user.email.startswith("closed"),
    )


def _asking(session: Session, user: User) -> bool:
    ASKED.append(user.email)
    return True


def recording_login() -> Extension:
    """Lets everyone sign in and keeps who it was asked about."""
    return Extension(name="recording_login", login_allowed=_asking)


def failing_login() -> Extension:
    """Cannot decide about a sign-in."""
    return Extension(name="failing_login", login_allowed=_broken)


def vague_login() -> Extension:
    """Answers a sign-in with a word."""
    return Extension(name="vague_login", login_allowed=lambda session, user: "yes")


async def _awaited_login(session: Session, user: User) -> bool:
    return True


def async_login() -> Extension:
    """Decides about a sign-in in a coroutine function."""
    return Extension(name="async_login", login_allowed=_awaited_login)


def _recording(session: Session, user: User, origin: str) -> None:
    CREATED.append((user.email, user.role, origin))
    session.execute(
        insert(notes).values(org_id=user.org_id, body=f"created {user.email} by {origin}")
    )


def recording_creation() -> Extension:
    """Keeps every account it is told about and writes a note for it."""
    return Extension(name="recording_creation", account_created=_recording)


def failing_creation() -> Extension:
    """Cannot add its rows for a new account."""
    return Extension(name="failing_creation", account_created=_broken)


def returning_creation() -> Extension:
    """Answers a new account with a value."""
    return Extension(
        name="returning_creation", account_created=lambda session, user, origin: "done"
    )


async def _awaited_creation(session: Session, user: User, origin: str) -> None:
    return None


def async_creation() -> Extension:
    """Adds its rows in a coroutine function."""
    return Extension(name="async_creation", account_created=_awaited_creation)


def failing_mail_layout() -> Extension:
    """Cannot lay a mail out."""
    return Extension(name="failing_mail_layout", mail_layout=_broken)


def vague_mail_layout() -> Extension:
    """Answers a mail with bytes."""
    return Extension(name="vague_mail_layout", mail_layout=lambda layout: b"<html></html>")


def _without_link(layout: MailLayout) -> str:
    return f"<html><h1>{layout.title}</h1><p>{layout.intro}</p></html>"


def lossy_mail_layout() -> Extension:
    """Leaves the action of a mail out."""
    return Extension(name="lossy_mail_layout", mail_layout=_without_link)


async def _awaited_layout(layout: MailLayout) -> str:
    return community_mail_layout(layout)


def async_mail_layout() -> Extension:
    """Lays mails out in a coroutine function."""
    return Extension(name="async_mail_layout", mail_layout=_awaited_layout)


def _confirming(session: Session, user: User) -> None:
    CONFIRMED.append((user.email, user.email_verified_at is not None))
    session.execute(insert(notes).values(org_id=user.org_id, body=f"confirmed {user.id}"))


def recording_confirmation() -> Extension:
    """Keeps every confirmed account it is told about and writes a note for it."""
    return Extension(name="recording_confirmation", account_confirmed=_confirming)


def failing_confirmation() -> Extension:
    """Cannot add its rows for a confirmed account."""
    return Extension(name="failing_confirmation", account_confirmed=_broken)


def returning_confirmation() -> Extension:
    """Answers a confirmed account with a value."""
    return Extension(name="returning_confirmation", account_confirmed=lambda session, user: "done")


async def _awaited_confirmation(session: Session, user: User) -> None:
    return None


def async_confirmation() -> Extension:
    """Adds its rows for a confirmed account in a coroutine function."""
    return Extension(name="async_confirmation", account_confirmed=_awaited_confirmation)


def _adding_example(session: Session, ctx: AuthContext, collection: str) -> None:
    from sixsentences_server.core.db import FigureRow

    LISTED.append((collection, ctx.org_id, ctx.token_kind))
    example = session.scalar(
        select(FigureRow.id).where(
            FigureRow.org_id == ctx.org_id, FigureRow.prompt == EXAMPLE_TITLE
        )
    )
    if example is None:
        session.add(
            FigureRow(
                org_id=ctx.org_id,
                prompt=EXAMPLE_TITLE,
                status="ok",
                model="example",
                config={"title": EXAMPLE_TITLE, "is_example": True},
            )
        )


def adding_list() -> Extension:
    """Adds one example figure to a workspace the first time its figures are listed."""
    return Extension(name="adding_list", before_list=_adding_example)


def _adding_then_breaking(session: Session, ctx: AuthContext, collection: str) -> None:
    _adding_example(session, ctx, collection)
    session.flush()
    raise RuntimeError("the list is broken")


def failing_list() -> Extension:
    """Adds an example figure, then fails."""
    return Extension(name="failing_list", before_list=_adding_then_breaking)


def returning_list() -> Extension:
    """Answers a list with a value."""
    return Extension(name="returning_list", before_list=lambda session, ctx, collection: ["figure"])


async def _awaited_list(session: Session, ctx: AuthContext, collection: str) -> None:
    return None


def async_list() -> Extension:
    """Prepares a list in a coroutine function."""
    return Extension(name="async_list", before_list=_awaited_list)
