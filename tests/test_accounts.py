import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from relay.accounts import main
from tests.conftest import Caller


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer relay_wrong"},
        {"Authorization": "Bearer "},
        {"Authorization": "Basic cmVsYXk6eA=="},
    ],
)
def test_no_valid_key_no_entry(client: TestClient, headers: dict[str, str]) -> None:
    for method, path in [
        ("GET", "/v1/endpoints"),
        ("POST", "/v1/endpoints"),
        ("POST", "/v1/events"),
    ]:
        response = client.request(method, path, headers=headers)
        assert response.status_code == 401, path
        assert response.headers["WWW-Authenticate"] == "Bearer"


def test_every_v1_route_asks_for_a_key(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    open_routes = {
        path for path, methods in paths.items() for m in methods.values() if not m.get("security")
    }
    assert open_routes == {"/health"}


def test_only_a_hash_of_the_key_is_stored(shop: Caller, engine: Engine) -> None:
    key = shop.headers["Authorization"].removeprefix("Bearer ")
    with engine.connect() as connection:
        row = connection.execute(text("SELECT accounts::text, api_key_hash FROM accounts")).one()
    assert key not in row[0]
    assert len(row[1]) == 32


def test_making_an_account_from_the_command_line(
    client: TestClient,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("RELAY_DATABASE_URL", database_url)
    assert main(["demo"]) == 0
    key = capsys.readouterr().out.split("key     ")[1].split("\n")[0]
    headers = {"Authorization": f"Bearer {key}"}
    assert client.get("/v1/endpoints", headers=headers).json() == []


@pytest.mark.parametrize("argv", [[], [" "], ["two", "names"]])
def test_the_command_needs_one_name(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert main(argv) == 2
    assert "usage" in capsys.readouterr().err
