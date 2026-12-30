import pytest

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
