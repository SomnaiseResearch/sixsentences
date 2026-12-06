"""The community internals an extension may import, under names that stay put.

Extensions import from this module only. ``tests/test_extension_api.py`` pins
every name and signature here, so a community change that moves, renames or
reshapes one fails in community CI and becomes a deliberate, documented change
instead of a surprise in a deployment that runs an extension.
"""

from sixsentences_server.api.context import AppContext
from sixsentences_server.api.gateway import GatewayRule
from sixsentences_server.api.shared.auth import require_auth, require_owner, require_session
from sixsentences_server.api.shared.http import _throttle as throttle
from sixsentences_server.config import Settings, get_settings
from sixsentences_server.core.auth import AuthContext
from sixsentences_server.core.db import Base, Org, User, db_session
from sixsentences_server.core.legal import CommunityLegalDocuments, LegalDocuments, LegalVersions
from sixsentences_server.core.ratelimit import RateLimiterLike, build_rate_limiter
from sixsentences_server.extensions import (
    ENTRY_POINT_GROUP,
    ErasureBlocker,
    ErasureSubject,
    Extension,
    ExtensionError,
    RouterSpec,
    SignupAttempt,
    SignupDecision,
)
from sixsentences_server.mail.service import MailDeliveryError, send_email
from sixsentences_server.mail.templates import RenderedEmail
from sixsentences_server.migrations import alembic_config
from sixsentences_server.ops.erasure_ledger import ErasureEvent, ErasureLedgerError
from sixsentences_server.ops.erasure_ledger import append_event as append_erasure_event
from sixsentences_server.ops.erasure_ledger import email_digest as erasure_email_digest

__all__ = [
    "ENTRY_POINT_GROUP",
    "AppContext",
    "AuthContext",
    "Base",
    "CommunityLegalDocuments",
    "ErasureBlocker",
    "ErasureEvent",
    "ErasureLedgerError",
    "ErasureSubject",
    "Extension",
    "ExtensionError",
    "GatewayRule",
    "LegalDocuments",
    "LegalVersions",
    "MailDeliveryError",
    "Org",
    "RateLimiterLike",
    "RenderedEmail",
    "RouterSpec",
    "Settings",
    "SignupAttempt",
    "SignupDecision",
    "User",
    "alembic_config",
    "append_erasure_event",
    "build_rate_limiter",
    "db_session",
    "erasure_email_digest",
    "get_settings",
    "require_auth",
    "require_owner",
    "require_session",
    "send_email",
    "throttle",
]
