import pytest
from sqlalchemy import Engine, text

from tests.conftest import Caller


def test_endpoints_are_listed_for_their_owner_only(shop: Caller, rival: Caller) -> None:
    first, second = (
        shop.add_endpoint("https://a.example/x"),
        shop.add_endpoint("https://b.example/"),
    )
    listed = shop.client.get("/v1/endpoints", headers=shop.headers).json()
    assert [(e["id"], e["url"], e["active"]) for e in listed] == [
        (first, "https://a.example/x", True),
        (second, "https://b.example/", True),
    ]
    assert rival.client.get("/v1/endpoints", headers=rival.headers).json() == []


@pytest.mark.parametrize(
    "url",
    [
        "",
        "example.com",
        "ftp://example.com/",
        "file:///etc/passwd",
        "https://",
        "https://user:secret@example.com/",
        "https://secret@example.com/",
        "https://example.com/" + "a" * 3_000,
    ],
)
def test_an_address_that_cannot_be_used(shop: Caller, url: str) -> None:
    response = shop.client.post("/v1/endpoints", json={"url": url}, headers=shop.headers)
    assert response.status_code == 422
    assert "secret" not in response.text
    assert shop.client.get("/v1/endpoints", headers=shop.headers).json() == []


@pytest.mark.parametrize(
    "host", ["10.0.0.5", "169.254.169.254", "2852039166", "[::1]", "[::ffff:127.0.0.1]", "0"]
)
def test_an_internal_address_is_refused_when_added(shop: Caller, host: str) -> None:
    response = shop.client.post(
        "/v1/endpoints", json={"url": f"http://{host}/"}, headers=shop.headers
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["problem"] == "must be a public address"
    assert shop.client.get("/v1/endpoints", headers=shop.headers).json() == []


def test_the_secret_is_shown_once_and_stored_encrypted(shop: Caller, engine: Engine) -> None:
    endpoint, secret = shop.add_signed_endpoint("https://a.example/")
    assert secret.startswith("whsec_")
    assert "secret" not in shop.client.get("/v1/endpoints", headers=shop.headers).json()[0]
    changed = shop.client.patch(
        f"/v1/endpoints/{endpoint}", json={"active": False}, headers=shop.headers
    )
    assert "secret" not in changed.json()
    with engine.connect() as connection:
        stored = bytes(connection.execute(text("SELECT secret FROM endpoints")).scalar_one())
    assert secret.encode() not in stored
    assert secret.removeprefix("whsec_").encode() not in stored
