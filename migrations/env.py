from alembic import context

from relay.db import make_engine
from relay.settings import Settings
from relay.tables import Base

engine = make_engine(Settings().database_url.get_secret_value())
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
