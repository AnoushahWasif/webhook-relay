"""The attack list, and the connection to an address that was checked. Needs no database."""

import asyncio
import socket
import ssl
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address, ip_network
from pathlib import Path
from threading import Thread
from uuid import uuid4

import httpcore2
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from relay.addresses import CheckedConnections, NotPublic, is_public, look_up, may_reach
from relay.deliveries import Job, Outcome, Sending
from relay.sender import NO_PUBLIC_ADDRESS, send
from relay.signing import new_secret
from tests import attacks
from tests.attacks import ATTACKS, Attack
from tests.receiver import Receiver, receiving

LOOPBACK = (ip_network("127.0.0.1/32"),)


def label(attack: Attack) -> str:
    return f"{attack.group}: {attack.trick}"


@pytest.mark.parametrize("attack", ATTACKS, ids=label)
def test_an_attack_goes_nowhere(attack: Attack) -> None:
    assert attacks.internal(attacks.with_relay(attack)) == []


@pytest.mark.parametrize("attack", ATTACKS, ids=label)
def test_the_attack_is_a_real_one(attack: Attack) -> None:
    """It gets through somewhere, so stopping it means something."""
    reached = [attacks.with_ordinary_client(attack, check_first=check) for check in (False, True)]
    assert any(attacks.internal(opened) for opened in reached)


def test_the_published_results_are_current() -> None:
    assert Path("docs/ATTACKS.md").read_text(encoding="utf-8") == attacks.report()


@pytest.mark.parametrize(
    "address",
    ["93.184.215.14", "8.8.8.8", "172.32.0.1", "100.128.0.1", "2606:4700::1111", "2a00:1450::1"],
)
def test_public_addresses_are_not_refused(address: str) -> None:
    assert is_public(ip_address(address))


def test_an_allowed_network_opens_only_itself() -> None:
    allowed = [ip_network("10.1.0.0/16"), ip_network("fd00:1::/32")]
    assert may_reach(ip_address("10.1.2.3"), allowed)
    assert may_reach(ip_address("fd00:1::5"), allowed)
    assert may_reach(ip_address("8.8.8.8"), allowed)
    for other in ("10.2.0.1", "127.0.0.1", "::ffff:10.1.2.3", "fd00:2::5"):
        assert not may_reach(ip_address(other), allowed)


# Opening the connection


class Dead(httpcore2.AsyncNetworkBackend):
    def __init__(self) -> None:
        self.tried: list[tuple[str, float | None]] = []

    async def connect_tcp(
        self, host: str, port: int, timeout: float | None = None, *rest: object
    ) -> httpcore2.AsyncNetworkStream:
        self.tried.append((host, timeout))
        raise httpcore2.ConnectTimeout


def test_a_few_addresses_are_tried_and_share_the_time() -> None:
    async def many(host: str, port: int) -> list[str]:
        return ["8.8.8.1", "8.8.8.1", *(f"8.8.8.{n}" for n in range(2, 200))]

    dead = Dead()
    with pytest.raises(httpcore2.ConnectTimeout):
        asyncio.run(CheckedConnections((), many, dead).connect_tcp("x", 80, 15))
    assert dead.tried == [("8.8.8.1", 5), ("8.8.8.2", 5), ("8.8.8.3", 5)]


def test_no_answer_is_refused() -> None:
    async def nothing(host: str, port: int) -> list[str]:
        return []

    with pytest.raises(NotPublic):
        asyncio.run(CheckedConnections((), nothing).connect_tcp("x", 80, 1))


def sending(url: str) -> Sending:
    return Sending(Job(uuid4(), uuid4()), 1, uuid4(), url, b"", "{}")


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    with receiving() as receiver:
        yield receiver


def test_a_local_receiver_is_refused_until_it_is_allowed(receiver: Receiver) -> None:
    refused = send(sending(receiver.url), new_secret(), 5)
    assert (refused.status_code, refused.error) == (None, NO_PUBLIC_ADDRESS)
    assert receiver.requests == []
    assert send(sending(receiver.url), new_secret(), 5, LOOPBACK).ok


@pytest.mark.parametrize("host", ["localhost", "nothing.invalid", "a..b", "a" * 70 + ".example"])
def test_internal_and_missing_names_look_the_same(host: str) -> None:
    assert send(sending(f"http://{host}/"), new_secret(), 20).error == NO_PUBLIC_ADDRESS


def test_a_real_lookup() -> None:
    assert "127.0.0.1" in asyncio.run(look_up("localhost", 80)) + asyncio.run(
        look_up("127.0.0.1", 80)
    )


def test_a_slow_name_server_does_not_hold_the_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(*args: object, **kwargs: object) -> list[object]:
        time.sleep(2)
        return []

    monkeypatch.setattr(socket, "getaddrinfo", slow)
    start = time.monotonic()
    assert send(sending("http://slow.example/"), new_secret(), 0.3).error == "timed out"
    assert time.monotonic() - start < 1.5


# TLS: the connection goes to a number, and the certificate must still be for the name.


def certificate(folder: Path, name: str) -> Path:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    made = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    path = folder / "certificate.pem"
    path.write_bytes(
        made.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return path


def post_over_tls(certificate: Path, name: str) -> Outcome:
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(certificate)

    def answer_one(server: socket.socket) -> None:
        connection, _ = server.accept()
        with connection:
            connection.settimeout(5)
            try:
                with context.wrap_socket(connection, server_side=True) as secure:
                    # All of it: closing with something unread resets the connection.
                    received = b""
                    while not received.endswith(b"{}"):
                        received += secure.recv(65_536)
                    secure.sendall(b"HTTP/1.1 204 No Content\r\n\r\n")
            except OSError:  # the client hung up on a wrong certificate
                pass

    async def here(host: str, port: int) -> list[str]:
        return ["127.0.0.1"]

    with socket.create_server(("127.0.0.1", 0)) as server:
        thread = Thread(target=answer_one, args=(server,))
        thread.start()
        url = f"https://{name}:{server.getsockname()[1]}/"
        connections = CheckedConnections(LOOPBACK, here)
        outcome = send(sending(url), new_secret(), 5, connections=connections)
        thread.join()
    return outcome


def test_the_certificate_is_checked_against_the_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = certificate(tmp_path, "hooks.example")
    monkeypatch.setenv("SSL_CERT_FILE", str(pem))
    assert post_over_tls(pem, "hooks.example").ok
    assert post_over_tls(pem, "other.example").error == "could not connect"


def test_an_unknown_certificate_is_refused(tmp_path: Path) -> None:
    pem = certificate(tmp_path, "hooks.example")
    assert post_over_tls(pem, "hooks.example").error == "could not connect"
