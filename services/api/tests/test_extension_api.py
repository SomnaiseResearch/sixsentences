"""The extension API is a contract: its names and their shapes change only on purpose.

When one of these assertions fails, a community change has altered what installed
extensions import. Keep the old name or shape working, or update the pins here,
note the change for extension authors in CHANGELOG.md and docs/EXTENSIONS.md,
and expect extensions to need a release.
"""

from __future__ import annotations

import dataclasses
import inspect
from enum import StrEnum
from importlib import resources

from sixsentences_server import extension_api

P = inspect.Parameter.POSITIONAL_OR_KEYWORD
K = inspect.Parameter.KEYWORD_ONLY

CALLABLES = {
    "alembic_config": (("path", P),),
    "append_erasure_event": (
        ("settings", P),
        ("subject", K),
        ("reason", K),
        ("email", K),
        ("org_id", K),
        ("user_id", K),
    ),
    "build_rate_limiter": (("scope", P), ("max_hits", K), ("window_seconds", K)),
    "community_mail_layout": (("layout", P),),
    "db_session": (),
    "erasure_email_digest": (("email", P), ("settings", P)),
    "get_settings": (),
    "planned_cost_usd": (("amount_usd", P), ("provider", K)),
    "purge_unused_workspace": (("org_id", P), ("reason", K)),
    "require_auth": (("request", P), ("credentials", P)),
    "require_owner": (("ctx", P),),
    "require_session": (("ctx", P),),
    "send_email": (("recipient", P), ("rendered", P), ("settings", K), ("message_id", K)),
    "throttle": (("limiter", P), ("request", P)),
    "window_spend_usd": (("session", P), ("org_id", P)),
    "window_units_used": (("session", P), ("org_id", P)),
    "EntitlementError": (("message", P), ("code", K), ("details", K)),
}
RECORDS = {
    "Allowance": ("included_units", "included_spend_usd", "extra_units", "extra_spend_usd"),
    "AppContext": (
        "app",
        "login_limiter",
        "signup_limiter",
        "auth_token_limiter",
        "auth_mail_limiter",
        "public_read_limiter",
        "legal_action_limiter",
        "survey_response_limiter",
        "talk_limiter",
    ),
    "AuthContext": (
        "user_id",
        "org_id",
        "token_id",
        "role",
        "email",
        "token_kind",
        "api_scopes",
        "first_name",
        "language",
        "assistant_preferences",
        "onboarded",
        "two_factor_enabled",
    ),
    "ErasureBlocker": ("status", "code"),
    "ErasureEvent": (
        "event_id",
        "recorded_at",
        "subject",
        "reason",
        "org_id",
        "user_id",
        "email_digest",
        "previous_signature",
        "signature",
    ),
    "ErasureSubject": ("name", "replay"),
    "Extension": (
        "name",
        "deployables",
        "routers",
        "gateway_rules",
        "cli",
        "models_module",
        "migrations",
        "signup_open",
        "signup_gate",
        "account_fields",
        "legal_gate_exempt",
        "legal_documents",
        "erasure_blockers",
        "before_erasure",
        "export_tables",
        "erasure_subjects",
        "erasure_reasons",
        "usage_policy",
        "api_key_scopes",
        "model_access",
        "login_allowed",
        "account_created",
        "mail_layout",
        "account_confirmed",
        "before_list",
    ),
    "GatewayRule": ("name", "pattern", "deployable", "methods"),
    "ModelAccess": ("unlocked", "scope"),
    "MailLayout": ("kind", "title", "intro", "action_label", "action_url"),
    "ParticipantNotice": ("privacy_url", "hosting"),
    "LegalVersions": (
        "terms",
        "privacy",
        "agreement",
        "agreement_document_id",
        "age",
        "marketing",
    ),
    "RenderedEmail": ("subject", "text", "html", "unsubscribe_url", "one_click_url", "attachments"),
    "RouterSpec": ("deployable", "build", "internal"),
    "SignupAttempt": ("method", "email", "headers", "payload"),
}
PROTOCOLS = {
    "CommunityLegalDocuments": (
        "acceptance",
        "age_declaration",
        "marketing_declaration",
        "participant_notice",
        "privacy_notice",
        "versions",
    ),
    "LegalDocuments": (
        "acceptance",
        "age_declaration",
        "marketing_declaration",
        "participant_notice",
        "privacy_notice",
        "versions",
    ),
    "CommunityUsagePolicy": (
        "allowance",
        "limit_response",
        "profile",
        "record",
        "weights",
        "window",
    ),
    "UsagePolicy": ("allowance", "limit_response", "profile", "record", "weights", "window"),
}
METHODS = {
    "acceptance": (("self", P), ("user", P), ("kind", P)),
    "age_declaration": (("self", P), ("user", P)),
    "marketing_declaration": (("self", P), ("user", P)),
    "participant_notice": (("self", P), ("language", P), ("study_privacy_url", P)),
    "privacy_notice": (("self", P), ("user", P)),
    "versions": (("self", P),),
    "profile": (("self", P), ("org", P)),
    "weights": (("self", P), ("profile", P)),
    "window": (("self", P), ("org", P), ("now", P)),
    "allowance": (("self", P), ("session", P), ("org", P), ("profile", P)),
    "record": (("self", P), ("session", P), ("org_id", P), ("units", K), ("spend_usd", K)),
    "limit_response": (("self", P), ("error", P), ("status", P), ("detail", P)),
}
SIGNUP_DECISIONS = {"ALLOW": "allow", "DENY": "deny", "DEFER": "defer"}
TABLES = {
    "Org": {"id", "name"},
    "User": {"id", "org_id", "email", "role"},
}
CLASSES = {
    "Base": (),
    "Capability": (StrEnum,),
    "CapacityProfile": (),
    "EntitlementError": (RuntimeError,),
    "Plan": (),
    "ErasureLedgerError": (RuntimeError,),
    "ExtensionError": (RuntimeError,),
    "MailDeliveryError": (RuntimeError,),
    "RateLimiterLike": (),
    "RateLimiterUnavailable": (RuntimeError,),
    "Settings": (),
    "SignupDecision": (StrEnum,),
}


def test_the_extension_api_exports_exactly_the_pinned_names() -> None:
    pinned = {*CALLABLES, *RECORDS, *TABLES, *CLASSES, *PROTOCOLS, "ENTRY_POINT_GROUP"}

    assert set(extension_api.__all__) == pinned
    assert len(extension_api.__all__) == len(pinned)
    assert extension_api.ENTRY_POINT_GROUP == "sixsentences.extensions"


def test_every_exported_name_is_a_community_object() -> None:
    for name in extension_api.__all__:
        value = getattr(extension_api, name)
        if not isinstance(value, str):
            assert value.__module__.startswith("sixsentences_server."), name


def test_exported_functions_keep_their_parameters() -> None:
    for name, parameters in CALLABLES.items():
        signature = inspect.signature(getattr(extension_api, name))
        found = tuple((item.name, item.kind) for item in signature.parameters.values())
        assert found == parameters, name


def test_exported_records_keep_their_fields() -> None:
    for name, fields in RECORDS.items():
        record = getattr(extension_api, name)
        assert tuple(field.name for field in dataclasses.fields(record)) == fields, name


def test_exported_tables_keep_the_columns_extensions_refer_to() -> None:
    for name, columns in TABLES.items():
        table = getattr(extension_api, name).__table__
        assert columns <= set(table.columns.keys()), name


def test_exported_classes_keep_their_kind() -> None:
    for name, bases in CLASSES.items():
        value = getattr(extension_api, name)
        assert isinstance(value, type), name
        assert all(issubclass(value, base) for base in bases), name


def test_the_providers_keep_their_methods() -> None:
    for name, methods in PROTOCOLS.items():
        provider = getattr(extension_api, name)
        found = sorted(
            member
            for member, value in vars(provider).items()
            if inspect.isfunction(value) and not member.startswith("_")
        )
        assert found == list(methods), name
        for method in methods:
            signature = inspect.signature(getattr(provider, method))
            found_parameters = tuple(
                (item.name, item.kind) for item in signature.parameters.values()
            )
            assert found_parameters == METHODS[method], (name, method)
    assert isinstance(extension_api.CommunityLegalDocuments(), extension_api.LegalDocuments)
    assert isinstance(extension_api.CommunityUsagePolicy(), extension_api.UsagePolicy)


def test_signup_decisions_keep_their_values() -> None:
    assert {member.name: member.value for member in extension_api.SignupDecision} == (
        SIGNUP_DECISIONS
    )


def test_the_package_ships_its_type_information() -> None:
    assert (resources.files("sixsentences_server") / "py.typed").is_file()
