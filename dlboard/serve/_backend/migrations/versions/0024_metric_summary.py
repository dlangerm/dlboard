"""
The distribution of the samples a metric's value stands for: a system metric's, over the window it was sampled in.

One nullable column on `UnderlyingMetricTableEntry`, so neither database rewrites a row to add it:
expand-only, per the policy in `docs/compatibility.md`. An older server ignores the `summaries` a newer client
adds to a metrics batch, and stores and draws the means beside them.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op  # pyrefly: ignore [implicit-reexport]

from dlboard.serve import sql

# revision identifiers, used by Alembic.
revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the column."""
    op.add_column("UnderlyingMetricTableEntry", sa.Column("summary", sql.PackedSummary(), nullable=True))


def downgrade() -> None:
    """Drop it again."""
    with op.batch_alter_table("UnderlyingMetricTableEntry") as metrics:
        metrics.drop_column("summary")
