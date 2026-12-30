import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from relay.accounts import create_account
from relay.api import create_app
from relay.db import make_engine
from relay.settings import Settings

URL = os.environ.get("RELAY_TEST_DATABASE_URL")
os.environ["RELAY_SECRET_KEY"] = Fernet.generate_key().decode()


@pytest.fixture(scope="session")
def database_url() -> str:
    if not URL:
        if os.environ.get("CI"):
            pytest.fail("RELAY_TEST_DATABASE_URL must be set in CI: these tests may not be skipped")
        pytest.skip("needs RELAY_TEST_DATABASE_URL")
    if not (make_url(URL).database or "").endswith("_test"):
        pytest.fail("the test database is wiped, so its name must end in _test")
    return URL


@pytest.fixture(scope="session")
def alembic_config(database_url: str) -> Config:
    os.environ["RELAY_DATABASE_URL"] = database_url
    return Config("alembic.ini")


@pytest.fixture(scope="session")
def migrated(alembic_config: Config, database_url: str) -> Iterator[Engine]:
    command.upgrade(alembic_config, "head")
    engine = make_engine(Settings(database_url=database_url).database_url.get_secret_value())
    yield engine
    engine.dispose()


@pytest.fixture
def engine(migrated: Engine) -> Engine:
    with migrated.begin() as connection:
        connection.execute(text("TRUNCATE accounts CASCADE"))
    return migrated


@dataclass
class Caller:
    client: TestClient
    account_id: UUID
    headers: dict[str, str] = field(repr=False)

    def add_endpoint(self, url: str = "https://example.com/hook") -> str:
        return self.add_signed_endpoint(url)[0]

    def add_signed_endpoint(self, url: str) -> tuple[str, str]:
        response = self.client.post("/v1/endpoints", json={"url": url}, headers=self.headers)
        assert response.status_code == 201, response.text
        return response.json()["id"], response.json()["secret"]


@pytest.fixture
def client(engine: Engine, database_url: str) -> Iterator[TestClient]:
    # Loopback is where the test receivers are.
    app = create_app(Settings(database_url=database_url, allowed_networks="127.0.0.1/32"))
    with TestClient(app) as client:
        yield client


def new_caller(client: TestClient, engine: Engine, name: str) -> Caller:
    with Session(engine) as session, session.begin():
        account_id, key = create_account(session, name)
    return Caller(client, account_id, {"Authorization": f"Bearer {key}"})


@pytest.fixture
def shop(client: TestClient, engine: Engine) -> Caller:
    return new_caller(client, engine, "shop")


@pytest.fixture
def rival(client: TestClient, engine: Engine) -> Caller:
    return new_caller(client, engine, "rival")
