"""Keep the extra capacity of sample workspaces.

Revision ID: sample_0003
Revises: sample_0002
"""

import sqlalchemy as sa

from alembic import op

revision = "sample_0003"
down_revision = "sample_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the extra units and spend a workspace holds beyond its usage window."""
    if "sample_allowances" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "sample_allowances",
        sa.Column("org_id", sa.Integer(), nullable=False),
        sa.Column("extra_units", sa.Integer(), nullable=False),
        sa.Column("extra_spend_usd", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("org_id"),
    )


def downgrade() -> None:
    """Remove the extra capacity."""
    op.drop_table("sample_allowances")
