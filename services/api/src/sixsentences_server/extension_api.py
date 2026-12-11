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
from sixsentences_server.core.entitlements import EntitlementError
from sixsentences_server.core.entitlements import credits_used_this_month as window_units_used
from sixsentences_server.core.entitlements import monthly_ai_spend as window_spend_usd
from sixsentences_server.core.legal import (
    CommunityLegalDocuments,
    LegalDocuments,
    LegalVersions,
    ParticipantNotice,
)
from sixsentences_server.core.plans import Capability, CapacityProfile, Plan
from sixsentences_server.core.ratelimit import (
    RateLimiterLike,
    RateLimiterUnavailable,
    build_rate_limiter,
)
from sixsentences_server.core.usage_policy import Allowance, CommunityUsagePolicy, UsagePolicy
from sixsentences_server.extensions import (
    ENTRY_POINT_GROUP,
    ErasureBlocker,
    ErasureSubject,
    Extension,
    ExtensionError,
    ModelAccess,
    RouterSpec,
    SignupAttempt,
    SignupDecision,
)
from sixsentences_server.llm.base import planned_cost_usd
from sixsentences_server.mail.service import MailDeliveryError, send_email
from sixsentences_server.mail.templates import MailLayout, RenderedEmail, community_mail_layout
from sixsentences_server.migrations import alembic_config
from sixsentences_server.ops.erasure_ledger import ErasureEvent, ErasureLedgerError
from sixsentences_server.ops.erasure_ledger import append_event as append_erasure_event
from sixsentences_server.ops.erasure_ledger import email_digest as erasure_email_digest
from sixsentences_server.ops.unused_workspace import purge_unused_workspace

__all__ = [
    "ENTRY_POINT_GROUP",
    "Allowance",
    "AppContext",
    "AuthContext",
    "Base",
    "Capability",
    "CapacityProfile",
    "CommunityLegalDocuments",
    "CommunityUsagePolicy",
    "EntitlementError",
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
    "MailLayout",
    "ModelAccess",
    "Org",
    "ParticipantNotice",
    "Plan",
    "RateLimiterLike",
    "RateLimiterUnavailable",
    "RenderedEmail",
    "RouterSpec",
    "Settings",
    "SignupAttempt",
    "SignupDecision",
    "UsagePolicy",
    "User",
    "alembic_config",
    "append_erasure_event",
    "build_rate_limiter",
    "community_mail_layout",
    "db_session",
    "erasure_email_digest",
    "get_settings",
    "planned_cost_usd",
    "purge_unused_workspace",
    "require_auth",
    "require_owner",
    "require_session",
    "send_email",
    "throttle",
    "window_spend_usd",
    "window_units_used",
]
