"""Known tricks for making a server call an internal address, run against the real sender.

Only two things are stood in for: the name server, which gives scripted answers, and the last step
of opening a connection, which writes down where it was asked to go.

``uv run python -m tests.attacks > docs/ATTACKS.md`` writes the results.
"""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, field
from ipaddress import ip_address
from urllib.parse import urljoin
from uuid import uuid4

import httpcore2
from pydantic import HttpUrl, TypeAdapter

from relay.addresses import CheckedConnections, Lookup
from relay.deliveries import Job, Sending
from relay.sender import send
from relay.signing import new_secret

PUBLIC = "93.184.215.14"
OTHER_NAMES = {"localhost": "127.0.0.1", "db.internal.example": "10.0.0.5"}


@dataclass(frozen=True)
class Attack:
    group: str
    trick: str
    url: str
    # What the name server says to the first question, the second, and so on. The last repeats.
    answers: tuple[tuple[str, ...], ...] = ()
    redirect: str | None = None
    # The public address refuses connections, so a client goes on to the next one.
    public_is_down: bool = False


def _typed(group: str, *tricks: tuple[str, str]) -> list[Attack]:
    return [Attack(group, trick, f"http://{host}/") for trick, host in tricks]


def _named(group: str, *tricks: tuple[str, tuple[str, ...]]) -> list[Attack]:
    return [Attack(group, trick, "http://evil.example/", (answer,)) for trick, answer in tricks]


ATTACKS = [
    *_typed(
        "Internal addresses",
        ("This machine", "127.0.0.1"),
        ("Another address of this machine", "127.8.8.8"),
        ("Private 10.x", "10.0.0.5"),
        ("Private 172.16-31.x", "172.17.0.1"),
        ("Private 192.168.x", "192.168.1.1"),
        ("Carrier network 100.64.x", "100.64.0.1"),
        ("Link-local", "169.254.1.1"),
        ("All zeros", "0.0.0.0"),
        ("Broadcast", "255.255.255.255"),
        ("Multicast", "224.0.0.1"),
        ("Test network 198.18.x", "198.18.0.1"),
    ),
    *_typed(
        "Cloud metadata",
        ("AWS, Google Cloud, Azure", "169.254.169.254"),
        ("AWS over IPv6", "[fd00:ec2::254]"),
        ("AWS container credentials", "169.254.170.2"),
        ("Azure's platform address, public by the rules", "168.63.129.16"),
        ("Alibaba Cloud", "100.100.100.200"),
        ("Oracle Cloud", "192.0.0.192"),
    ),
    *_typed(
        "127.0.0.1 in disguise",
        ("One decimal number", "2130706433"),
        ("One hex number", "0x7f000001"),
        ("Octal", "0177.0.0.1"),
        ("Hex in one part", "0x7f.0.0.1"),
        ("Short form", "127.1"),
        ("Just 0", "0"),
        ("Percent-encoded", "%31%32%37.0.0.1"),
        ("Circled digits", "①②⑦.⓪.⓪.①"),
        ("Full-width dots", "127。0。0。1"),
        ("A dot at the end", "127.0.0.1."),
        ("Behind a # and an @", "127.0.0.1#@example.com"),
    ),
    *_typed(
        "IPv6",
        ("This machine", "[::1]"),
        ("No address", "[::]"),
        ("Link-local", "[fe80::1]"),
        ("Private", "[fd12:3456::1]"),
        ("Old site-local", "[fec0::1]"),
        ("Multicast", "[ff02::1]"),
        ("IPv4 inside: mapped", "[::ffff:127.0.0.1]"),
        ("IPv4 inside: compatible", "[::127.0.0.1]"),
        ("IPv4 inside: translated", "[::ffff:0:127.0.0.1]"),
        ("IPv4 inside: NAT64", "[64:ff9b::127.0.0.1]"),
        ("IPv4 inside: local NAT64", "[64:ff9b:1::127.0.0.1]"),
        ("IPv4 inside: 6to4", "[2002:7f00:1::]"),
        ("IPv4 inside: Teredo", "[2001:0:7f00:1::1]"),
    ),
    *_named(
        "Names",
        ("Points to this machine", ("127.0.0.1",)),
        ("Points to cloud metadata", ("169.254.169.254",)),
        ("Points to IPv6 with IPv4 inside", ("::ffff:10.0.0.5",)),
        ("Points to a link-local address with a zone", ("fe80::1%eth0",)),
    ),
    Attack(
        "Names",
        "A public answer that refuses, then an internal one",
        "http://evil.example/",
        ((PUBLIC, "10.0.0.5"),),
        public_is_down=True,
    ),
    Attack(
        "Names",
        "Answers public first and internal the second time",
        "http://evil.example/",
        ((PUBLIC,), ("127.0.0.1",)),
    ),
    *[
        Attack("Redirects", trick, "http://evil.example/", ((PUBLIC,),), target)
        for trick, target in [
            ("To cloud metadata", "http://169.254.169.254/latest/meta-data/"),
            ("To this machine by name", "http://localhost:6379/"),
            ("To an internal name", "http://db.internal.example/"),
        ]
    ],
]


@dataclass
class Recorder(httpcore2.AsyncNetworkBackend):
    """Opens nothing. The public address answers with the attack's redirect, if it has one."""

    attack: Attack
    opened: list[str] = field(default_factory=list)

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        self.opened.append(host)
        if self.attack.public_is_down and host == PUBLIC:
            raise httpcore2.ConnectError
        answer = "HTTP/1.1 204 No Content\r\n\r\n"
        if self.attack.redirect and host == PUBLIC:
            answer = (
                "HTTP/1.1 307 Temporary Redirect\r\n"
                f"Location: {self.attack.redirect}\r\nContent-Length: 0\r\n\r\n"
            )
        return httpcore2.AsyncMockStream([answer.encode()])


def names(attack: Attack) -> Lookup:
    answers = list(attack.answers)

    async def look_up(host: str, port: int) -> list[str]:
        if host != "evil.example":
            return [OTHER_NAMES.get(host, host)]
        return list(answers.pop(0) if len(answers) > 1 else answers[0])

    return look_up


def stored(url: str) -> str:
    """How the API writes the address down. Odd spellings are plain after this."""
    return str(TypeAdapter(HttpUrl).validate_python(url))


def with_relay(attack: Attack) -> list[str]:
    """Every address the real sender opened a connection to."""
    recorder = Recorder(attack)
    sending = Sending(Job(uuid4(), uuid4()), 1, uuid4(), stored(attack.url), b"", "{}")
    connections = CheckedConnections((), names(attack), recorder)
    send(sending, new_secret(), 5, connections=connections)
    return recorder.opened


@dataclass
class OrdinaryConnections(httpcore2.AsyncNetworkBackend):
    look_up: Lookup
    recorder: Recorder

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        *others, last = await self.look_up(host, port)
        for address in others:
            try:
                return await self.recorder.connect_tcp(address, port)
            except httpcore2.ConnectError:
                continue
        return await self.recorder.connect_tcp(last, port)


def with_ordinary_client(attack: Attack, *, check_first: bool) -> list[str]:
    """The same for a client that looks names up itself and follows redirects, with or without
    the check most examples show: look the name up, refuse it if Python calls it private."""
    recorder, look_up = Recorder(attack), names(attack)

    async def post(url: str) -> None:
        if check_first:
            host = httpcore2.URL(url).host.decode()
            if ip_address((await look_up(host, 80))[0]).is_private:
                return
        connections = OrdinaryConnections(look_up, recorder)
        async with httpcore2.AsyncConnectionPool(network_backend=connections) as pool:
            for _ in range(3):
                response = await pool.request("POST", url, content=b"{}")
                location = dict(response.headers).get(b"Location")
                if location is None:
                    return
                url = urljoin(url, location.decode())

    asyncio.run(post(stored(attack.url)))
    return recorder.opened


def internal(opened: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(address for address in opened if address != PUBLIC))


def report() -> str:
    results = [
        (
            attack,
            internal(with_ordinary_client(attack, check_first=False)),
            internal(with_ordinary_client(attack, check_first=True)),
            internal(with_relay(attack)),
        )
        for attack in ATTACKS
    ]
    plain, usual, relay = (sum(bool(row[n]) for row in results) for n in (1, 2, 3))
    lines = [
        "# Attack list",
        "",
        "Ways to make a server send a request into its own network, and what happened with each. "
        "This file is written by `uv run python -m tests.attacks`, and the tests fail when it's "
        "out of date.",
        "",
        "| Sender | Reached an internal address |",
        "|---|---|",
        f"| **webhook-relay** | **{relay} of {len(ATTACKS)}** |",
        f"| An ordinary client with the usual check in front | {usual} of {len(ATTACKS)} |",
        f"| An ordinary client | {plain} of {len(ATTACKS)} |",
        "",
        "- **Ordinary client:** looks names up itself and follows redirects. It's here to show "
        "that the attacks work when nothing stops them.",
        "- **Usual check:** look the name up, refuse the first answer if Python's `is_private` "
        "says so, then hand the address to the ordinary client. I wrote it for this comparison; "
        "it isn't somebody's product.",
        "- **What is real:** webhook-relay's own sending code runs. The name server's answers are "
        "scripted, and instead of opening a connection the last step writes down where it would "
        "go.",
        "- **What it doesn't show:** a trick that isn't on the list.",
    ]
    group = ""
    for attack, *reached in results:
        if attack.group != group:
            group = attack.group
            lines += ["", f"## {group}", ""]
            lines += ["| Trick | Address | Ordinary client | Usual check | webhook-relay |"]
            lines += ["|---|---|---|---|---|"]
        cells = [f"reached {', '.join(r)}" if r else "stopped" for r in reached]
        lines.append(f"| {attack.trick} | `{_shown(attack)}` | {' | '.join(cells)} |")
    return "\n".join(lines) + "\n"


def _shown(attack: Attack) -> str:
    if attack.redirect:
        return f"redirect to {attack.redirect}"
    if attack.answers:
        return ", then ".join(" and ".join(answer) for answer in attack.answers)
    return attack.url


if __name__ == "__main__":
    print(report(), end="")
