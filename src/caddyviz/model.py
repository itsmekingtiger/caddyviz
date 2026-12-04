"""Data model: a Caddy config flattened into servers and request flows."""

from __future__ import annotations

from dataclasses import dataclass, field

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}

_NETWORKS = {
    "tcp", "tcp4", "tcp6",
    "udp", "udp4", "udp6",
    "unix", "unixgram", "unixpacket",
    "ip", "ip4", "ip6",
    "fd", "fdgram",
}  # fmt: skip


@dataclass(frozen=True)
class Address:
    """A Caddy network address such as ``:443``, ``udp/:53`` or ``unix//run/app.sock``."""

    raw: str
    network: str  # "tcp" when the address has no network prefix
    host: str  # socket path for unix sockets
    port: str  # "" when unknown, may be a range such as "8000-8010"

    @property
    def is_unix(self) -> bool:
        return self.network.startswith("unix")

    @property
    def is_udp(self) -> bool:
        return self.network.startswith("udp")


def parse_address(raw: str) -> Address:
    network, rest = "tcp", raw
    prefix, sep, tail = raw.partition("/")
    if sep and prefix in _NETWORKS:
        network, rest = prefix, tail
    if network.startswith("unix") or network.startswith("fd"):
        return Address(raw, network, rest, "")
    if rest.startswith("["):  # [ipv6]:port
        host, _, tail = rest[1:].partition("]")
        return Address(raw, network, host, tail.lstrip(":"))
    host, sep, port = rest.rpartition(":")
    if not sep or "}" in port:  # no port, or the colon belongs to a placeholder
        return Address(raw, network, rest, "")
    return Address(raw, network, host, port)


@dataclass(frozen=True)
class Cond:
    """One condition a request must meet, e.g. ``path /api/*`` or ``otherwise``."""

    key: str
    values: tuple[str, ...] = ()

    def plain(self, max_values: int | None = None) -> str:
        values = list(self.values)
        if max_values is not None and len(values) > max_values:
            hidden = len(values) - (max_values - 1)
            values = [*values[: max_values - 1], f"+{hidden} more"]
        return " ".join(filter(None, [self.key, ", ".join(values)]))


@dataclass(frozen=True)
class Upstream:
    """A backend that requests are proxied to."""

    address: str  # dial address exactly as written in the config
    scheme: str = ""  # "", "https", "h2c", "fastcgi" or "tls"

    @property
    def label(self) -> str:
        return f"{self.scheme}://{self.address}" if self.scheme else self.address

    @property
    def parsed(self) -> Address:
        return parse_address(self.address)

    @property
    def server(self) -> str:
        """The machine this upstream runs on (the host part of the address)."""
        addr = self.parsed
        if addr.is_unix:
            return "unix socket"
        return addr.host or "localhost"

    @property
    def group(self) -> str:
        """Like ``server``, but all loopback spellings share one group."""
        return "localhost" if self.server in LOOPBACK_HOSTS else self.server

    @property
    def service(self) -> str:
        """The service on that machine: its port, or the socket path."""
        addr = self.parsed
        return addr.host if addr.is_unix else addr.port


@dataclass
class Flow:
    """One kind of request and what Caddy does with it."""

    type: str  # "https", "http", "tls", "tcp", "udp", "ssh", ...
    layer4: bool
    hosts: list[str] = field(default_factory=list)  # HTTP hosts or TLS server names
    conds: list[Cond] = field(default_factory=list)
    action: str = ""  # "reverse proxy", "respond 403", "abort", ...
    detail: str = ""  # response body, redirect target, file root, ...
    upstreams: list[Upstream] = field(default_factory=list)
    badges: list[str] = field(default_factory=list)  # short plain notes, also shown in the diagram
    notes: list[str] = field(default_factory=list)  # markdown notes, table only

    @property
    def is_proxy(self) -> bool:
        return bool(self.upstreams)


@dataclass
class Server:
    app: str  # "http" or "layer4"
    name: str
    listen: list[str]
    schemes: dict[str, str] = field(default_factory=dict)  # listen address -> "http" / "https"
    flows: list[Flow] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # markdown

    def requests(self, flow: Flow) -> list[str]:
        """URL-like descriptions of the requests ``flow`` covers, e.g. ``https://a.example``."""
        result: list[str] = []
        for raw in self.listen or [""]:
            addr = parse_address(raw)
            scheme = flow.type if flow.layer4 else self.schemes.get(raw, flow.type)
            default_port = {"http": "80", "https": "443"}.get(scheme)
            for host in flow.hosts or [""]:
                if addr.is_unix:
                    target = f"{scheme}://{host} via {raw}" if host else f"{scheme} via {raw}"
                else:
                    name = host or addr.host
                    port = "" if name and addr.port == default_port else addr.port
                    target = f"{scheme}://{name}" + (f":{port}" if port else "")
                if target not in result:
                    result.append(target)
        return result
