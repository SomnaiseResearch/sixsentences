"""Create the notes table of the sample extension.

Revision ID: sample_0001
Revises:
"""

import sqlalchemy as sa

from alembic import op

revision = "sample_0001"
down_revision = None
branch_labels = ("sample",)
depends_on = "20260912_0001"


def upgrade() -> None:
    """Add the extension's table; it refers to community workspaces.

    ``init_db`` creates missing tables when the application starts, so the table
    exists already if the API ran with the extension before this revision did.
    """
    if "sample_notes" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "sample_notes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("org_id", sa.Integer(), nullable=False),
        sa.Column("body", sa.String(length=200), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sample_notes_org_id", "sample_notes", ["org_id"])


def downgrade() -> None:
    """Remove the extension's table."""
    op.drop_index("ix_sample_notes_org_id", table_name="sample_notes")
    op.drop_table("sample_notes")
