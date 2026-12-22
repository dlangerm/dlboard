"""
How many of a run's writes landed behind what it had already logged: what a live page tells a rewritten series by.

One counter on `Run`, zero for every existing row: expand-only, per the policy in `docs/compatibility.md`. An
older server neither writes nor reads it, so a step rewritten through one is drawn by a live page once the
series is next logged to.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op  # pyrefly: ignore [implicit-reexport]

# revision identifiers, used by Alembic.
revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

_INT = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    """Add the column."""
    with op.batch_alter_table("Run") as run:
        run.add_column(sa.Column("rewrites", _INT, server_default=sa.text("0"), nullable=False))


def downgrade() -> None:
    """Drop it again."""
    with op.batch_alter_table("Run") as run:
        run.drop_column("rewrites")
