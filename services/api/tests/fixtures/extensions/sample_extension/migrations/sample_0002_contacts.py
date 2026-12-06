"""Create the contact list of the sample extension.

Revision ID: sample_0002
Revises: sample_0001
"""

import sqlalchemy as sa

from alembic import op

revision = "sample_0002"
down_revision = "sample_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the contact list; an entry may belong to a community account.

    The foreign key has no ON DELETE rule: the extension's erasure participant
    removes an account's entries before the community deletes the account.
    """
    if "sample_contacts" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "sample_contacts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
    )
    op.create_index("ix_sample_contacts_user_id", "sample_contacts", ["user_id"])


def downgrade() -> None:
    """Remove the contact list."""
    op.drop_index("ix_sample_contacts_user_id", table_name="sample_contacts")
    op.drop_table("sample_contacts")
