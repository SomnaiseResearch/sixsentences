"""The command group the sample extension mounts under ``six-community``."""

import typer
from sqlalchemy import func, select

from sixsentences_server.extension_api import db_session, get_settings, purge_unused_workspace

from .models import notes
from .privacy import UNUSED_WORKSPACE, erase_contact

sample = typer.Typer(no_args_is_help=True, help="Commands of the sample extension.")


@sample.command("greet")
def greet(name: str = typer.Option("operator", "--name", help="who to greet")) -> None:
    """Print a greeting."""
    typer.echo(f"hello {name}, from the sample extension")


@sample.command("count-notes")
def count_notes() -> None:
    """Print how many notes the extension's table holds."""
    with db_session() as session:
        typer.echo(str(session.scalar(select(func.count()).select_from(notes))))


@sample.command("erase-contact")
def erase_contact_command(email: str = typer.Option(..., "--email", help="the address")) -> None:
    """Erase a contact entry; the erasure journal keeps it erased after a restore."""
    with db_session() as session:
        erased = erase_contact(session, get_settings(), email)
    typer.echo("erased" if erased else "no such contact")


@sample.command("purge-unused")
def purge_unused_command(org_id: int = typer.Option(..., "--org-id", help="the workspace")) -> None:
    """Erase a workspace nobody ever used, journaled as the sample's own reason."""
    erased = purge_unused_workspace(org_id, reason=UNUSED_WORKSPACE)
    typer.echo("erased" if erased else "nothing erased: the workspace is gone or was used")


def command_groups() -> dict[str, typer.Typer]:
    """The groups to mount, by name."""
    return {"sample": sample}
