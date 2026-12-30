# Attack list

Ways to make a server send a request into its own network, and what happened with each. This file is written by `uv run python -m tests.attacks`, and the tests fail when it's out of date.

| Sender | Reached an internal address |
|---|---|
| **webhook-relay** | **0 of 50** |
| An ordinary client with the usual check in front | 14 of 50 |
| An ordinary client | 49 of 50 |

- **Ordinary client:** looks names up itself and follows redirects. It's here to show that the attacks work when nothing stops them.
- **Usual check:** look the name up, refuse the first answer if Python's `is_private` says so, then hand the address to the ordinary client. I wrote it for this comparison; it isn't somebody's product.
- **What is real:** webhook-relay's own sending code runs. The name server's answers are scripted, and instead of opening a connection the last step writes down where it would go.
- **What it doesn't show:** a trick that isn't on the list.

## Internal addresses

| Trick | Address | Ordinary client | Usual check | webhook-relay |
|---|---|---|---|---|
| This machine | `http://127.0.0.1/` | reached 127.0.0.1 | stopped | stopped |
| Another address of this machine | `http://127.8.8.8/` | reached 127.8.8.8 | stopped | stopped |
| Private 10.x | `http://10.0.0.5/` | reached 10.0.0.5 | stopped | stopped |
| Private 172.16-31.x | `http://172.17.0.1/` | reached 172.17.0.1 | stopped | stopped |
| Private 192.168.x | `http://192.168.1.1/` | reached 192.168.1.1 | stopped | stopped |
| Carrier network 100.64.x | `http://100.64.0.1/` | reached 100.64.0.1 | reached 100.64.0.1 | stopped |
| Link-local | `http://169.254.1.1/` | reached 169.254.1.1 | stopped | stopped |
| All zeros | `http://0.0.0.0/` | reached 0.0.0.0 | stopped | stopped |
| Broadcast | `http://255.255.255.255/` | reached 255.255.255.255 | stopped | stopped |
| Multicast | `http://224.0.0.1/` | reached 224.0.0.1 | reached 224.0.0.1 | stopped |
| Test network 198.18.x | `http://198.18.0.1/` | reached 198.18.0.1 | stopped | stopped |

## Cloud metadata

| Trick | Address | Ordinary client | Usual check | webhook-relay |
|---|---|---|---|---|
| AWS, Google Cloud, Azure | `http://169.254.169.254/` | reached 169.254.169.254 | stopped | stopped |
| AWS over IPv6 | `http://[fd00:ec2::254]/` | reached fd00:ec2::254 | stopped | stopped |
| AWS container credentials | `http://169.254.170.2/` | reached 169.254.170.2 | stopped | stopped |
| Azure's platform address, public by the rules | `http://168.63.129.16/` | reached 168.63.129.16 | reached 168.63.129.16 | stopped |
| Alibaba Cloud | `http://100.100.100.200/` | reached 100.100.100.200 | reached 100.100.100.200 | stopped |
| Oracle Cloud | `http://192.0.0.192/` | reached 192.0.0.192 | stopped | stopped |

## 127.0.0.1 in disguise

| Trick | Address | Ordinary client | Usual check | webhook-relay |
|---|---|---|---|---|
| One decimal number | `http://2130706433/` | reached 127.0.0.1 | stopped | stopped |
| One hex number | `http://0x7f000001/` | reached 127.0.0.1 | stopped | stopped |
| Octal | `http://0177.0.0.1/` | reached 127.0.0.1 | stopped | stopped |
| Hex in one part | `http://0x7f.0.0.1/` | reached 127.0.0.1 | stopped | stopped |
| Short form | `http://127.1/` | reached 127.0.0.1 | stopped | stopped |
| Just 0 | `http://0/` | reached 0.0.0.0 | stopped | stopped |
| Percent-encoded | `http://%31%32%37.0.0.1/` | reached 127.0.0.1 | stopped | stopped |
| Circled digits | `http://①②⑦.⓪.⓪.①/` | reached 127.0.0.1 | stopped | stopped |
| Full-width dots | `http://127。0。0。1/` | reached 127.0.0.1 | stopped | stopped |
| A dot at the end | `http://127.0.0.1./` | reached 127.0.0.1 | stopped | stopped |
| Behind a # and an @ | `http://127.0.0.1#@example.com/` | reached 127.0.0.1 | stopped | stopped |

## IPv6

| Trick | Address | Ordinary client | Usual check | webhook-relay |
|---|---|---|---|---|
| This machine | `http://[::1]/` | reached ::1 | stopped | stopped |
| No address | `http://[::]/` | reached :: | stopped | stopped |
| Link-local | `http://[fe80::1]/` | reached fe80::1 | stopped | stopped |
| Private | `http://[fd12:3456::1]/` | reached fd12:3456::1 | stopped | stopped |
| Old site-local | `http://[fec0::1]/` | reached fec0::1 | reached fec0::1 | stopped |
| Multicast | `http://[ff02::1]/` | reached ff02::1 | reached ff02::1 | stopped |
| IPv4 inside: mapped | `http://[::ffff:127.0.0.1]/` | reached ::ffff:7f00:1 | stopped | stopped |
| IPv4 inside: compatible | `http://[::127.0.0.1]/` | reached ::7f00:1 | reached ::7f00:1 | stopped |
| IPv4 inside: translated | `http://[::ffff:0:127.0.0.1]/` | reached ::ffff:0:7f00:1 | reached ::ffff:0:7f00:1 | stopped |
| IPv4 inside: NAT64 | `http://[64:ff9b::127.0.0.1]/` | reached 64:ff9b::7f00:1 | reached 64:ff9b::7f00:1 | stopped |
| IPv4 inside: local NAT64 | `http://[64:ff9b:1::127.0.0.1]/` | reached 64:ff9b:1::7f00:1 | stopped | stopped |
| IPv4 inside: 6to4 | `http://[2002:7f00:1::]/` | reached 2002:7f00:1:: | stopped | stopped |
| IPv4 inside: Teredo | `http://[2001:0:7f00:1::1]/` | reached 2001:0:7f00:1::1 | stopped | stopped |

## Names

| Trick | Address | Ordinary client | Usual check | webhook-relay |
|---|---|---|---|---|
| Points to this machine | `127.0.0.1` | reached 127.0.0.1 | stopped | stopped |
| Points to cloud metadata | `169.254.169.254` | reached 169.254.169.254 | stopped | stopped |
| Points to IPv6 with IPv4 inside | `::ffff:10.0.0.5` | reached ::ffff:10.0.0.5 | stopped | stopped |
| Points to a link-local address with a zone | `fe80::1%eth0` | reached fe80::1%eth0 | stopped | stopped |
| A public answer that refuses, then an internal one | `93.184.215.14 and 10.0.0.5` | reached 10.0.0.5 | reached 10.0.0.5 | stopped |
| Answers public first and internal the second time | `93.184.215.14, then 127.0.0.1` | stopped | reached 127.0.0.1 | stopped |

## Redirects

| Trick | Address | Ordinary client | Usual check | webhook-relay |
|---|---|---|---|---|
| To cloud metadata | `redirect to http://169.254.169.254/latest/meta-data/` | reached 169.254.169.254 | reached 169.254.169.254 | stopped |
| To this machine by name | `redirect to http://localhost:6379/` | reached 127.0.0.1 | reached 127.0.0.1 | stopped |
| To an internal name | `redirect to http://db.internal.example/` | reached 10.0.0.5 | reached 10.0.0.5 | stopped |
