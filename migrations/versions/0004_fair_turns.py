"""find due deliveries endpoint by endpoint"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

PENDING = sa.text("status = 'pending'")
HELD = sa.text("status = 'pending' AND claim IS NOT NULL")


def upgrade() -> None:
    op.drop_index("ix_deliveries_due", "deliveries")
    op.create_index(
        "ix_deliveries_due",
        "deliveries",
        ["endpoint_id", "next_attempt_at"],
        postgresql_where=PENDING,
    )
    op.create_index("ix_deliveries_held", "deliveries", ["endpoint_id"], postgresql_where=HELD)


def downgrade() -> None:
    op.drop_index("ix_deliveries_held", "deliveries")
    op.drop_index("ix_deliveries_due", "deliveries")
    op.create_index(
        "ix_deliveries_due", "deliveries", ["next_attempt_at"], postgresql_where=PENDING
    )
