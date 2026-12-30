"""Which addresses a request may go to, and a connection that can't go anywhere else.

The name is looked up once and the connection is made to the addresses that were checked. Checking
first and letting the HTTP client look the name up again is the usual hole: the second answer can
be a different one.
"""

import asyncio
import contextlib
import socket
from collections.abc import Awaitable, Callable, Iterable, Sequence
from functools import partial
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address
from threading import Thread

import httpcore2

type Address = IPv4Address | IPv6Address
type Network = IPv4Network | IPv6Network
type Lookup = Callable[[str, int], Awaitable[Sequence[str]]]

MAX_TRIED = 3

# IPv6 outside this holds an IPv4 address in some form (::127.0.0.1, 64:ff9b::7f00:1), is local,
# or isn't assigned. Python calls several of those global.
PUBLIC_IPV6 = IPv6Network("2000::/3")
NOT_PUBLIC = (
    IPv4Network("168.63.129.16/32"),  # Azure's own services, seen from inside a machine there
    IPv4Network("192.0.0.0/24"),  # protocol use, and Oracle Cloud's metadata at .192
    IPv4Network("192.88.99.0/24"),  # old relays into IPv6
    IPv6Network("2001::/23"),  # protocol use, and Teredo, which holds an IPv4 address
    IPv6Network("2002::/16"),  # 6to4, which holds an IPv4 address
)


class NotPublic(Exception):
    pass


def is_public(address: Address) -> bool:
    if isinstance(address, IPv6Address) and address not in PUBLIC_IPV6:
        return False
    return (
        address.is_global
        and not address.is_multicast
        and not any(address in network for network in NOT_PUBLIC)
    )


def may_reach(address: Address, allowed: Iterable[Network]) -> bool:
    return is_public(address) or any(address in network for network in allowed)


async def look_up(host: str, port: int) -> list[str]:
    """getaddrinfo in a thread nobody waits for. asyncio's own version makes the program wait for
    a slow name server even after the time limit has passed."""
    loop = asyncio.get_running_loop()
    answer: asyncio.Future[list[str]] = loop.create_future()

    def settle(result: list[str] | None) -> None:
        if answer.done():
            return
        if result is None:
            answer.set_exception(NotPublic())
        else:
            answer.set_result(result)

    def ask() -> None:
        result = None
        # UnicodeError: a label that is empty or too long.
        with contextlib.suppress(OSError, UnicodeError):
            found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            result = [str(sockaddr[0]) for *_, sockaddr in found]
        with contextlib.suppress(RuntimeError):  # the loop has closed: the try is over
            loop.call_soon_threadsafe(partial(settle, result))

    Thread(target=ask, daemon=True).start()
    return await answer


class CheckedConnections(httpcore2.AsyncNetworkBackend):
    """TLS still checks the certificate against the name: httpcore2 does that after this."""

    def __init__(
        self,
        allowed: Sequence[Network] = (),
        look_up: Lookup = look_up,
        connect: httpcore2.AsyncNetworkBackend | None = None,
    ) -> None:
        self._allowed = allowed
        self._look_up = look_up
        self._connect = connect or httpcore2.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        addresses = [ip_address(a) for a in dict.fromkeys(await self._look_up(host, port))]
        # One bad answer refuses them all. A real receiver has no reason to mix them.
        if not addresses or not all(may_reach(a, self._allowed) for a in addresses):
            raise NotPublic
        addresses = addresses[:MAX_TRIED]
        # Shared out, so one dead address doesn't use up the time of the next.
        each = timeout / len(addresses) if timeout else None
        for address in addresses[:-1]:
            with contextlib.suppress(httpcore2.ConnectError, httpcore2.ConnectTimeout):
                return await self._connect.connect_tcp(
                    str(address), port, each, local_address, socket_options
                )
        return await self._connect.connect_tcp(
            str(addresses[-1]), port, each, local_address, socket_options
        )
