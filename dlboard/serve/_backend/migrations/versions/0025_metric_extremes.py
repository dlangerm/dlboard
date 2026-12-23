"""
The lowest and highest of the samples a metric's value is the mean of, for the database to reduce a series by.

They are in the row's `summary` too, but packed, where SQL cannot compare them. Two nullable columns on
`UnderlyingMetricTableEntry`, so neither database rewrites a row to add them: expand-only, per the policy in
`docs/compatibility.md`. An older server writes neither, and a row without them is its own lowest and highest.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op  # pyrefly: ignore [implicit-reexport]

# revision identifiers, used by Alembic.
revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the columns."""
    op.add_column("UnderlyingMetricTableEntry", sa.Column("lowest", sa.Double(), nullable=True))
    op.add_column("UnderlyingMetricTableEntry", sa.Column("highest", sa.Double(), nullable=True))


def downgrade() -> None:
    """Drop them again."""
    with op.batch_alter_table("UnderlyingMetricTableEntry") as metrics:
        metrics.drop_column("highest")
        metrics.drop_column("lowest")
