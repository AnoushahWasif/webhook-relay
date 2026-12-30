"""a signing secret for each endpoint"""

import sqlalchemy as sa
from alembic import op

from relay.settings import Settings
from relay.signing import lock, new_secret

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("endpoints", sa.Column("secret", sa.LargeBinary()))
    # Nobody has seen these. The owner asks for a new one to be able to check signatures.
    endpoints = sa.table("endpoints", sa.column("id", sa.Uuid()), sa.column("secret"))
    connection = op.get_bind()
    for id in connection.scalars(sa.select(endpoints.c.id)).all():
        secret = lock(new_secret(), Settings().secret_key)
        connection.execute(sa.update(endpoints).where(endpoints.c.id == id).values(secret=secret))
    op.alter_column("endpoints", "secret", nullable=False)


def downgrade() -> None:
    op.drop_column("endpoints", "secret")
