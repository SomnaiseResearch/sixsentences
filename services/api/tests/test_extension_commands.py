"""Extension command groups are mounted under six-community, never over its commands."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
import typer
from extension_site import SAMPLE, VARIANTS, ExtensionSite
from typer.main import get_command

from sixsentences_server import cli
from sixsentences_server.extensions import ExtensionError

SERVICE = Path(__file__).resolve().parents[1]
CONSOLE_SCRIPT = "import sys; from sixsentences_server.cli import app; sys.exit(app())"
COMMUNITY_COMMANDS = {
    "api",
    "auth",
    "chat",
    "corpus",
    "db",
    "doctor",
    "eval",
    "export",
    "methods",
    "providers",
    "quality",
    "retractions",
    "run",
    "runs",
    "usage",
}


ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _commands(root: typer.Typer) -> dict[str, object]:
    return dict(getattr(get_command(root), "commands", {}))


def _six(site: ExtensionSite, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run six-community the way its console script does, in a fresh process."""
    return subprocess.run(
        [sys.executable, "-c", CONSOLE_SCRIPT, *arguments],
        cwd=SERVICE,
        env=site.environment("sample", COLUMNS="200"),
        check=False,
        capture_output=True,
        text=True,
    )


def test_without_extensions_the_cli_has_the_community_commands_only() -> None:
    commands = _commands(cli.app)

    assert set(commands) == COMMUNITY_COMMANDS
    assert set(getattr(commands["db"], "commands", {})) == {"init", "upgrade"}


def test_extension_groups_are_mounted_under_the_community_cli(
    extension_site: ExtensionSite,
) -> None:
    extension_site.install("sample-extension", SAMPLE)

    greeting = _six(extension_site, "sample", "greet", "--name", "tester")
    listing = _six(extension_site, "--help")
    module = subprocess.run(
        [sys.executable, "-m", "sixsentences_server.cli", "sample", "greet"],
        cwd=SERVICE,
        env=extension_site.environment("sample"),
        check=False,
        capture_output=True,
        text=True,
    )

    assert greeting.returncode == 0, greeting.stderr
    assert greeting.stdout == "hello tester, from the sample extension\n"
    assert listing.returncode == 0, listing.stderr
    help_text = ANSI_ESCAPE.sub("", listing.stdout)
    for command in (*COMMUNITY_COMMANDS, "sample"):
        assert f" {command} " in help_text, command
    assert module.stdout == "hello operator, from the sample extension\n", module.stderr


def test_starting_the_cli_reads_no_setting_but_the_extension_list(
    extension_site: ExtensionSite,
) -> None:
    result = subprocess.run(
        [sys.executable, "-c", CONSOLE_SCRIPT, "--version"],
        cwd=SERVICE,
        env=extension_site.environment(SIX_OPENROUTER_BASE_URL="http://insecure.example"),
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("six-community ")


def test_a_group_cannot_take_the_name_of_a_community_command(
    extension_site: ExtensionSite,
) -> None:
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable("sample", "command_clash")
    before = _commands(cli.app)

    with pytest.raises(ExtensionError, match="group 'db', which six-community already provides"):
        cli._mount_extension_commands(cli.app)

    assert _commands(cli.app).keys() == before.keys()


@pytest.mark.parametrize(
    ("variant", "message"),
    [
        ("failing_commands", "groups of extension 'failing_commands' could not be created"),
        ("listed_commands", "'listed_commands' returned .* instead of command groups by name"),
    ],
)
def test_a_command_factory_that_fails_stops_the_cli(
    extension_site: ExtensionSite, variant: str, message: str
) -> None:
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable(variant)

    with pytest.raises(ExtensionError, match=message):
        cli._mount_extension_commands(typer.Typer())


def test_a_group_cannot_take_the_name_of_another_extension_group(
    extension_site: ExtensionSite,
) -> None:
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable("sample", "echo_commands")
    root = typer.Typer()
    root.command("status")(lambda: None)

    with pytest.raises(
        ExtensionError, match="group 'sample', which extension 'sample' already provides"
    ):
        cli._mount_extension_commands(root)


def test_a_listed_extension_that_is_not_installed_stops_the_cli(
    extension_site: ExtensionSite,
) -> None:
    result = subprocess.run(
        [sys.executable, "-c", CONSOLE_SCRIPT, "--version"],
        cwd=SERVICE,
        env=extension_site.environment("absent"),
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert "ExtensionError: SIX_EXTENSIONS lists 'absent'" in result.stderr
