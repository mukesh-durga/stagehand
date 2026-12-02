"""Destination policy for connector traffic (Phase 27).

``check_egress`` validates a connection's *hostname* against
``INTEGRATION_ALLOWED_HOSTS`` when the worker starts. A hostname check alone
does not stop DNS rebinding: an allowed name can later resolve to
``127.0.0.1``, a private network or the cloud metadata service.

So every request also:

1. resolves the hostname once, at request time;
2. validates **every** resolved address with :func:`check_address`;
3. connects to the validated address itself (the client never resolves the
   name a second time), while TLS still verifies the certificate against the
   hostname.

Address rules:

* **Always refused:** cloud metadata endpoints, link-local, unspecified,
  multicast, broadcast and reserved ranges. No setting allows them.
* **Loopback:** only when the configured hostname is itself a loopback name
  or literal (``localhost``, ``127.0.0.1``, ``::1``), so local mock systems
  keep working and a public name that rebinds to loopback does not.
* **Private and shared ranges** (RFC 1918, ``fc00::/7``, ``100.64.0.0/10``):
  only inside ``INTEGRATION_ALLOWED_PRIVATE_CIDRS`` (empty by default).
* Everything else (public addresses) is allowed. Which hostnames may be
  called is still governed by ``INTEGRATION_ALLOWED_HOSTS``.

Redirects are never followed (``http.client`` does not follow them, and a 3xx
response is reported as a refused request).
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from worker.integrations.errors import IntegrationEgressError

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

# Instance metadata services. Most sit in link-local space (refused anyway);
# the others are listed explicitly so no CIDR setting can open them.
METADATA_ADDRESSES = frozenset(ipaddress.ip_address(a) for a in (
    "169.254.169.254",  # AWS, GCP, Azure, OpenStack, DigitalOcean, Oracle
    "169.254.170.2",    # AWS ECS task metadata
    "fd00:ec2::254",    # AWS IMDS over IPv6
    "100.100.100.200",  # Alibaba Cloud
))

_SHARED = ipaddress.ip_network("100.64.0.0/10")  # carrier-grade NAT
# A CIDR opt-in may not overlap these (metadata addresses are refused anyway).
_NEVER = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "169.254.0.0/16", "224.0.0.0/4", "240.0.0.0/4", "::/128", "fe80::/10", "ff00::/8",
))
_LOOPBACK_NAMES = frozenset({"localhost", "localhost.", "ip6-localhost"})

Resolver = Callable[[str, int], list[str]]


def is_loopback_name(host: str) -> bool:
    host = host.lower().strip("[]")
    if host in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def parse_cidrs(raw: str) -> tuple[IPNetwork, ...]:
    nets = []
    for part in (p.strip() for p in (raw or "").split(",")):
        if not part:
            continue
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError as exc:
            raise ValueError(f"INTEGRATION_ALLOWED_PRIVATE_CIDRS: {part!r} is not a network") from exc
        if any(net.version == n.version and net.overlaps(n) for n in _NEVER):  # type: ignore[arg-type]
            raise ValueError(f"INTEGRATION_ALLOWED_PRIVATE_CIDRS: {part!r} covers addresses that are never allowed")
        nets.append(net)
    return tuple(nets)


@dataclass(frozen=True)
class DestinationPolicy:
    private_cidrs: tuple[IPNetwork, ...] = field(default_factory=tuple)

    @classmethod
    def from_env(cls, env: dict[str, str]) -> DestinationPolicy:
        return cls(parse_cidrs(env.get("INTEGRATION_ALLOWED_PRIVATE_CIDRS", "")))


def _unmapped(addr: IPAddress) -> IPAddress:
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return addr.ipv4_mapped
        if addr.sixtofour is not None:
            return addr.sixtofour
    return addr


def check_address(hostname: str, address: str, policy: DestinationPolicy) -> IPAddress:
    """Validate one resolved address for ``hostname``; return it or raise."""
    try:
        addr = _unmapped(ipaddress.ip_address(address.split("%", 1)[0]))
    except ValueError as exc:
        raise IntegrationEgressError(f"{hostname}: unparseable address {address!r}") from exc

    def refuse(why: str) -> IntegrationEgressError:
        return IntegrationEgressError(f"{hostname} resolved to {addr} ({why}); refused")

    if addr in METADATA_ADDRESSES:
        raise refuse("cloud metadata endpoint")
    if addr.is_loopback:  # before is_reserved: ::1 sits in the reserved ::/8
        if is_loopback_name(hostname):
            return addr
        raise refuse("loopback address for a non-loopback hostname")
    if addr.is_unspecified or addr.is_multicast or addr.is_link_local or addr.is_reserved:
        raise refuse("non-routable or link-local address")
    if isinstance(addr, ipaddress.IPv4Address) and addr == ipaddress.IPv4Address("255.255.255.255"):
        raise refuse("broadcast address")
    if addr.is_private or addr in _SHARED:
        if any(addr in net for net in policy.private_cidrs):
            return addr
        raise refuse("private address outside INTEGRATION_ALLOWED_PRIVATE_CIDRS")
    return addr


def system_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


def resolve_checked(hostname: str, port: int, policy: DestinationPolicy,
                    resolver: Resolver = system_resolver) -> list[IPAddress]:
    """Resolve once and validate every address.

    All addresses must pass: a name that resolves to one public and one
    private address is refused rather than letting connection order decide.
    """
    try:
        raw: Iterable[str] = resolver(hostname, port)
    except OSError as exc:
        raise IntegrationEgressError(f"{hostname}: cannot resolve ({type(exc).__name__})") from exc
    addrs = [check_address(hostname, a, policy) for a in dict.fromkeys(raw)]
    if not addrs:
        raise IntegrationEgressError(f"{hostname}: no addresses")
    return addrs
