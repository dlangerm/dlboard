"""
The artifacts the thumbnail backfill has still to look at: those whose `has_thumbnail` is `NULL` (#783).

Partial: the blob writer says of every upload whether it has a thumbnail, so an artifact logged from now on is never in it,
and once the backfill is done it holds nothing. Built over every artifact logged before, on an upgrade. Expand-only.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op  # pyrefly: ignore [implicit-reexport]

# revision identifiers, used by Alembic.
revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

_PENDING = sa.text("has_thumbnail IS NULL")


def upgrade() -> None:
    """Add the index."""
    op.create_index(
        "idx_Artifact_thumbnail_pending",
        "Artifact",
        ["id"],
        unique=False,
        sqlite_where=_PENDING,
        postgresql_where=_PENDING,
    )


def downgrade() -> None:
    """Drop it again."""
    op.drop_index("idx_Artifact_thumbnail_pending", table_name="Artifact")
