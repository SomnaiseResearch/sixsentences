"""A small extension for the community tests that uses every contribution point."""

from pathlib import Path

from sixsentences_server.extension_api import Extension, GatewayRule, RouterSpec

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
    )
