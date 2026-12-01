"""
The refresh tokens an OIDC provider gives, and whether a user was disabled by the provider (#822).

A new table, and a column that defaults to false (a user disabled before this was disabled by an admin), so every existing
row is untouched: expand-only, per the policy in `docs/compatibility.md`. An older server neither writes nor reads them.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op  # pyrefly: ignore [implicit-reexport]

from dlboard.serve import sql

# revision identifiers, used by Alembic.
revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

_INT = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    """Add the table and the column."""
    op.create_table(
        "RefreshCredential",
        sa.Column("id", _INT, sa.Identity(), nullable=False),
        sa.Column("user_id", _INT, nullable=False),
        sa.Column("encrypted_token", sa.Text(), nullable=False),
        sa.Column("checked_at", sql.UTCDateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["User.id"], initially="DEFERRED", deferrable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id"),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("User") as user:
        user.add_column(
            sa.Column("disabled_by_provider", sa.Boolean(), server_default=sa.false(), nullable=False)
        )


def downgrade() -> None:
    """Drop them again."""
    with op.batch_alter_table("User") as user:
        user.drop_column("disabled_by_provider")
    op.drop_table("RefreshCredential")
