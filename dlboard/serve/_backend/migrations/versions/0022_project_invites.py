"""
Invites to a project by email, waiting for whoever first signs in with that address, verified (#821).

A new table, so every existing row is untouched: expand-only, per the policy in `docs/compatibility.md`. An older server
never reads it. A deployment whose sign-in can't vouch for an email (`AuthProvider.verifies_email`: password accounts,
a proxy's headers) never makes one, so there it stays empty. Its unique `(project_id, email)` is how a project's invites
are listed and replaced, and `idx_ProjectInvite_email` how a sign-in finds the invites to its address.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op  # pyrefly: ignore [implicit-reexport]

from dlboard.serve import sql

# revision identifiers, used by Alembic.
revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

_INT = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
_WHEN = sql.UTCDateTime(timezone=True)


def upgrade() -> None:
    """Add the invite table."""
    op.create_table(
        "ProjectInvite",
        sa.Column("project_id", _INT, nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("invited_by", _INT, nullable=True),
        sa.Column("created_at", _WHEN, nullable=False),
        sa.Column("expires_at", _WHEN, nullable=False),
        sa.Column("id", _INT, sa.Identity(), nullable=False),
        sa.ForeignKeyConstraint(["invited_by"], ["User.id"], initially="DEFERRED", deferrable=True),
        sa.ForeignKeyConstraint(["project_id"], ["Project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "email"),
        sqlite_autoincrement=True,
    )
    op.create_index("idx_ProjectInvite_email", "ProjectInvite", ["email"], unique=False)


def downgrade() -> None:
    """Drop it again."""
    op.drop_index("idx_ProjectInvite_email", table_name="ProjectInvite")
    op.drop_table("ProjectInvite")
