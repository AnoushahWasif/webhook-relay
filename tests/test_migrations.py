from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, inspect, text

from relay.settings import Settings
from relay.signing import unlock


def test_the_migrations_match_the_tables_in_the_code(
    engine: Engine, alembic_config: Config
) -> None:
    command.check(alembic_config)


def test_going_back_and_forth(engine: Engine, alembic_config: Config) -> None:
    command.downgrade(alembic_config, "base")
    assert inspect(engine).get_table_names() == ["alembic_version"]
    command.upgrade(alembic_config, "head")
    assert "deliveries" in inspect(engine).get_table_names()


def test_endpoints_from_before_signing_get_a_secret(engine: Engine, alembic_config: Config) -> None:
    command.downgrade(alembic_config, "0002")
    with engine.begin() as connection:
        connection.execute(
            text(
                "WITH a AS (INSERT INTO accounts (id, name, api_key_hash)"
                " VALUES (gen_random_uuid(), 'old', 'x') RETURNING id)"
                " INSERT INTO endpoints (id, account_id, url)"
                " SELECT gen_random_uuid(), id, u FROM a, unnest(ARRAY['http://a', 'http://b']) u"
            )
        )
    command.upgrade(alembic_config, "head")
    with engine.connect() as connection:
        stored = connection.execute(text("SELECT secret FROM endpoints")).scalars().all()
    key = Settings().secret_key
    assert len({unlock(bytes(secret), key) for secret in stored}) == 2
