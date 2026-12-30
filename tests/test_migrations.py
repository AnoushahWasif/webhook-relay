from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, inspect


def test_the_migrations_match_the_tables_in_the_code(
    engine: Engine, alembic_config: Config
) -> None:
    command.check(alembic_config)


def test_going_back_and_forth(engine: Engine, alembic_config: Config) -> None:
    command.downgrade(alembic_config, "base")
    assert inspect(engine).get_table_names() == ["alembic_version"]
    command.upgrade(alembic_config, "head")
    assert "deliveries" in inspect(engine).get_table_names()
