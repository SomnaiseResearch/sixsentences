"""A small extension for the community tests that uses every contribution point and hook."""

from pathlib import Path

from sixsentences_server.extension_api import Extension, GatewayRule, RouterSpec

from . import identity, privacy
from .commands import command_groups
from .routes import build_greeting_router, build_notes_router

MIGRATIONS = Path(__file__).resolve().parent / "migrations"


def create_extension() -> Extension:
    """Describe the extension registered as ``sample``."""
    return Extension(
        name="sample",
        deployables=("sample",),
        routers=(
            RouterSpec("sample", build_notes_router),
            RouterSpec("identity", build_greeting_router),
        ),
        gateway_rules=(GatewayRule("sample", r"^/sample(/|$)", "sample"),),
        cli=command_groups,
        models_module="sample_extension.models",
        migrations=MIGRATIONS,
        signup_open=identity.signup_open,
        signup_gate=identity.signup_gate,
        account_fields=identity.account_fields,
        legal_gate_exempt=frozenset({("GET", "/sample/notes")}),
        legal_documents=identity.SampleLegalDocuments(),
        erasure_blockers=privacy.erasure_blockers,
        before_erasure=privacy.before_erasure,
        export_tables=privacy.export_tables,
        erasure_subjects=(privacy.CONTACT_SUBJECT,),
        erasure_reasons=frozenset({privacy.CONTACT_REQUEST}),
    )
