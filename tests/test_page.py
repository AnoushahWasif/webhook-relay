from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from relay import api
from relay.settings import Settings


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    (tmp_path / "index.html").write_text("<title>webhook-relay</title>", encoding="utf-8")
    monkeypatch.setattr(api, "FOLDER", tmp_path)
    settings = Settings(_env_file=None, database_url="postgresql://x@127.0.0.1:1/x")
    return TestClient(api.create_app(settings))


def test_the_page_may_only_load_its_own_files(client: TestClient) -> None:
    home = client.get("/")
    assert "webhook-relay" in home.text
    rules = home.headers["content-security-policy"]
    assert "default-src 'none'; script-src 'self';" in rules
    assert "unsafe" not in rules
    assert "frame-ancestors 'none'" in rules
    assert home.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("path", ["/../settings.py", "/%2e%2e/settings.py", "/nothing.js"])
def test_nothing_else_is_served(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


def test_the_page_does_not_hide_the_api(client: TestClient) -> None:
    answer = client.get("/v1/deliveries")
    assert answer.status_code == 401
    assert answer.headers["cache-control"] == "no-store"


def test_the_api_works_without_a_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "FOLDER", tmp_path / "missing")
    settings = Settings(_env_file=None, database_url="postgresql://x@127.0.0.1:1/x")
    client = TestClient(api.create_app(settings))
    assert client.get("/").status_code == 404
    assert client.get("/v1/deliveries").status_code == 401
