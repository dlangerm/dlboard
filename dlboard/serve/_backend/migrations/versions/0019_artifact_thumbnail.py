"""
Whether an artifact's picture has a thumbnail stored beside it (#783).

Nullable, `NULL` for every artifact logged before: not looked at yet, which the thumbnail backfill does. Expand-only, per
the policy in `docs/compatibility.md`: an older server neither writes nor reads it, and serves every picture whole.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op  # pyrefly: ignore [implicit-reexport]

# revision identifiers, used by Alembic.
revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the column."""
    with op.batch_alter_table("Artifact") as artifact:
        artifact.add_column(sa.Column("has_thumbnail", sa.Boolean(), nullable=True))


def downgrade() -> None:
    """Drop it again."""
    with op.batch_alter_table("Artifact") as artifact:
        artifact.drop_column("has_thumbnail")
