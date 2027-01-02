"""list deliveries newest first, and find the failed ones"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_events_newest", "events", ["account_id", "created_at", "id"])
    op.create_index(
        "ix_deliveries_failed",
        "deliveries",
        ["endpoint_id"],
        postgresql_where=sa.text("status = 'failed'"),
    )


def downgrade() -> None:
    op.drop_index("ix_deliveries_failed", "deliveries")
    op.drop_index("ix_events_newest", "events")
