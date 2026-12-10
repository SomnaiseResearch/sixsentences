"""Keep where each account came from and when its access ends.

Revision ID: sample_0004
Revises: sample_0003
"""

import sqlalchemy as sa

from alembic import op

revision = "sample_0004"
down_revision = "sample_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add one row per community account, written when the account is created."""
    if "sample_accounts" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "sample_accounts",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )


def downgrade() -> None:
    """Remove the account rows."""
    op.drop_table("sample_accounts")
