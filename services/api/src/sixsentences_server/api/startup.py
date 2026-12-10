"""Warnings a serving process logs once when it starts; none of them stops it.

They name configurations that keep working today but surprise an operator
later: erasure journal records that a replay after a restore cannot apply yet,
and account notice versions that ask most accounts to accept again.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy import func, select

from sixsentences_server.config import Settings
from sixsentences_server.core.db import User, db_session
from sixsentences_server.core.legal import legal_versions
from sixsentences_server.ops.erasure_ledger import read_events, undeclared_vocabulary

logger = logging.getLogger(__name__)

_NOTICES = (
    (
        "terms",
        User.terms_version,
        "SIX_TERMS_VERSION",
        "every account that holds it is asked to accept the current version (HTTP 428) "
        "before it can use the product again",
    ),
    (
        "privacy",
        User.privacy_version,
        "SIX_PRIVACY_VERSION",
        "every account that holds it is shown the privacy notice again; access is not blocked",
    ),
    (
        "dpa",
        User.dpa_version,
        "SIX_DPA_VERSION",
        "the members of every workspace whose owner holds it are blocked (HTTP 428) until its "
        "owner accepts the current version",
    ),
)


def warn_about_configuration(settings: Settings) -> None:
    """Log each startup warning; a check that cannot run is logged and skipped."""
    checks: tuple[Callable[[Settings], None], ...] = (
        _undeclared_journal_records,
        _changed_notice_versions,
    )
    for check in checks:
        try:
            check(settings)
        except Exception as exc:
            logger.warning(
                "startup check %s could not run (%s)", check.__name__, type(exc).__name__
            )


def _undeclared_journal_records(settings: Settings) -> None:
    """Warn when the erasure journal holds records no enabled extension declares."""
    subjects, reasons = undeclared_vocabulary(read_events(settings))
    if subjects or reasons:
        logger.warning(
            "the erasure journal records subjects %s and reasons %s that no enabled extension "
            "declares; erasures and journal verification keep working, but a replay after a "
            "restore refuses until the extension that wrote them is enabled in SIX_EXTENSIONS",
            subjects,
            reasons,
        )


def _changed_notice_versions(settings: Settings) -> None:
    """Warn when the notice versions in use differ from what most accounts accepted."""
    if not settings.enforce_legal_acceptance:
        return
    versions = legal_versions()
    current = {"terms": versions.terms, "privacy": versions.privacy, "dpa": versions.agreement}
    with db_session() as session:
        for document, column, variable, consequence in _NOTICES:
            held = session.execute(
                select(column, func.count())
                .where(column.is_not(None))
                .group_by(column)
                .order_by(func.count().desc(), column)
                .limit(1)
            ).first()
            if held is not None and held[0] != current[document]:
                logger.warning(
                    "the %s version is %r, but most accounts hold %r: %s. If that is not "
                    "intended, set %s (or fix the extension that provides the legal "
                    "documents) to the version they hold",
                    document,
                    current[document],
                    held[0],
                    consequence,
                    variable,
                )
