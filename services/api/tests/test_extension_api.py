"""The extension API is a contract: its names and their shapes change only on purpose.

When one of these assertions fails, a community change has altered what installed
extensions import. Keep the old name or shape working, or update the pins here,
note the change for extension authors in CHANGELOG.md and docs/EXTENSIONS.md,
and expect extensions to need a release.
"""

from __future__ import annotations

import dataclasses
import inspect

from sixsentences_server import extension_api

P = inspect.Parameter.POSITIONAL_OR_KEYWORD
K = inspect.Parameter.KEYWORD_ONLY

CALLABLES = {
    "alembic_config": (("path", P),),
    "build_rate_limiter": (("scope", P), ("max_hits", K), ("window_seconds", K)),
    "db_session": (),
    "get_settings": (),
    "require_auth": (("request", P), ("credentials", P)),
    "require_owner": (("ctx", P),),
    "require_session": (("ctx", P),),
    "send_email": (("recipient", P), ("rendered", P), ("settings", K), ("message_id", K)),
    "throttle": (("limiter", P), ("request", P)),
}
RECORDS = {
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
    "Extension": (
        "name",
        "deployables",
        "routers",
        "gateway_rules",
        "cli",
        "models_module",
        "migrations",
    ),
    "GatewayRule": ("name", "pattern", "deployable", "methods"),
    "RenderedEmail": ("subject", "text", "html", "unsubscribe_url", "one_click_url", "attachments"),
    "RouterSpec": ("deployable", "build"),
}
TABLES = {
    "Org": {"id", "name"},
    "User": {"id", "org_id", "email", "role"},
}
CLASSES = {
    "Base": (),
    "ExtensionError": (RuntimeError,),
    "MailDeliveryError": (RuntimeError,),
    "RateLimiterLike": (),
    "Settings": (),
}


def test_the_extension_api_exports_exactly_the_pinned_names() -> None:
    pinned = {*CALLABLES, *RECORDS, *TABLES, *CLASSES, "ENTRY_POINT_GROUP"}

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
