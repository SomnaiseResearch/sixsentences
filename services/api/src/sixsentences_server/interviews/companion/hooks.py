"""Callables the application injects: model pool factories and job enqueuers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal, Protocol

from fastapi import BackgroundTasks
from sqlalchemy.orm import Session

from sixsentences_server.core.db import BrainstormProjectSynthesisRow, LiveCompanionAskRow, Org
from sixsentences_server.llm.pool import LLMPool

LiveAskPoolFactory = Callable[[Session, Org, LiveCompanionAskRow, str], LLMPool]
ProjectBrainstormPoolFactory = Callable[
    [Session, Org, BrainstormProjectSynthesisRow, str],
    LLMPool,
]


class LiveAskEnqueuer(Protocol):
    def __call__(
        self,
        background: BackgroundTasks,
        session: Session,
        ask_id: int,
        org_id: int,
        kind: Literal["ask", "brainstorm"],
    ) -> None: ...


class ProjectBrainstormEnqueuer(Protocol):
    def __call__(
        self,
        background: BackgroundTasks,
        session: Session,
        synthesis_id: int,
        org_id: int,
    ) -> None: ...
