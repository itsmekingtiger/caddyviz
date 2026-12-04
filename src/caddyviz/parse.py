"""Flatten a Caddy JSON config into servers and request flows.

Only the parts that decide where a request ends up are read: the ``http`` app
(routes, matchers, ``reverse_proxy`` and the handlers that answer a request
themselves) and caddy-l4, both as the ``layer4`` app and as a ``layer4``
listener wrapper of an HTTP server.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, TypeVar

from .model import Cond, Flow, Server, Upstream, parse_address

if TYPE_CHECKING:
    from collections.abc import Iterable

_T = TypeVar("_T")

MAX_DEPTH = 50

# HTTP handlers that do not change where a request goes.
_HTTP_IGNORED = {
    "encode", "headers", "vars", "templates", "request_body", "log_append",
    "tracing", "push", "map", "copy_response", "copy_response_headers",
    "intercept",
}  # fmt: skip

# Layer4 matchers that identify a protocol rather than a property of the connection.
_L4_PROTOCOLS = {
    "ssh", "postgres", "rdp", "dns", "quic", "wireguard", "openvpn", "socks4",
    "socks5", "xmpp", "winbox", "proxy_protocol",
}  # fmt: skip


def code(text: object) -> str:
    """Markdown code span."""
    text = str(text)
    if "`" not in text:
        return f"`{text}`"
    return f"`` {text} ``"


_Object = dict[str, object]  # a JSON object


def _dict(value: object) -> _Object:
    return {str(k): v for k, v in value.items()} if isinstance(value, dict) else {}


def _dicts(value: object) -> list[_Object]:
    return [_dict(v) for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _strs(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return [str(value)]


def _compact(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _unique(items: Iterable[_T]) -> list[_T]:
    return list(dict.fromkeys(items))


# --- matchers ---------------------------------------------------------------

_MatcherSet = tuple[list[str], list[Cond], list[str]]  # hosts, conditions, protocols


def _set_plain(hosts: list[str], conds: list[Cond]) -> str:
    parts = [Cond("host", tuple(hosts))] if hosts else []
    return " and ".join(c.plain() for c in parts + conds)


def _combine(sets: list[_MatcherSet]) -> _MatcherSet:
    """Merge matcher sets, which Caddy ORs together, into one description."""
    if not sets:
        return [], [], []
    if len(sets) == 1:
        return sets[0]
    protos = ["/".join(_unique([p for _, _, ps in sets for p in ps]))]
    protos = [p for p in protos if p]
    if all(not conds for _, conds, _ in sets):
        if any(not hosts for hosts, _, _ in sets):
            return [], [], protos  # one alternative matches everything
        return _unique([h for hosts, _, _ in sets for h in hosts]), [], protos
    if len({tuple(hosts) for hosts, _, _ in sets}) == 1:
        hosts = sets[0][0]
        alternatives = [conds for _, conds, _ in sets]
    else:
        hosts = []
        alternatives = [([Cond("host", tuple(h))] if h else []) + conds for h, conds, _ in sets]
    if any(not alt for alt in alternatives):
        return hosts, [], protos
    texts = _unique([" and ".join(c.plain() for c in alt) for alt in alternatives])
    if len(texts) == 1:
        return hosts, alternatives[0], protos
    return hosts, [Cond("any of", tuple(texts))], protos


def _http_cond(name: str, value: object) -> Cond:
    if name in ("path", "method"):
        return Cond(name, tuple(_strs(value)))
    if name == "path_regexp":
        return Cond("path ~", tuple(_strs(_dict(value).get("pattern"))))
    if name in ("remote_ip", "client_ip", "local_ip"):
        return Cond(name, tuple(_strs(_dict(value).get("ranges"))))
    if name == "header":
        items = [
            f"{key}: {v}" if v else key
            for key, values in _dict(value).items()
            for v in (_strs(values) or [""])
        ]
        return Cond("header", tuple(items))
    if name == "header_regexp":
        items = [f"{k}: {_dict(v).get('pattern', '')}" for k, v in _dict(value).items()]
        return Cond("header ~", tuple(items))
    if name == "query":
        items = [f"{k}={v}" for k, vs in _dict(value).items() for v in (_strs(vs) or ["*"])]
        return Cond("query", tuple(items))
    if name == "protocol":
        return Cond("protocol", tuple(_strs(value)))
    if name == "expression":
        expr = _dict(value).get("expr") if isinstance(value, dict) else value
        return Cond("expression", tuple(_strs(expr)))
    if name == "file":
        return Cond("file exists", tuple(_strs(_dict(value).get("try_files"))))
    if name == "not":
        inner = [_http_matcher_set(s) for s in _dicts(value)]
        return Cond("not", tuple(_set_plain(h, c) for h, c, _ in inner))
    return _generic_cond(name, value)


def _generic_cond(name: str, value: object) -> Cond:
    if value in ({}, [], None, ""):
        return Cond(name)
    return Cond(name, (value if isinstance(value, str) else _compact(value),))


def _http_matcher_set(matchers: _Object) -> _MatcherSet:
    hosts: list[str] = []
    conds: list[Cond] = []
    for name, value in matchers.items():
        if name == "host":
            hosts = _strs(value)
        else:
            conds.append(_http_cond(name, value))
    return hosts, conds, []


def _l4_matcher_set(matchers: _Object) -> _MatcherSet:
    hosts: list[str] = []
    conds: list[Cond] = []
    protos: list[str] = []
    for name, value in matchers.items():
        if name == "tls":
            protos.append("tls")
            for key, sub in _dict(value).items():
                if key == "sni":
                    hosts += _strs(sub)
                elif key == "alpn":
                    conds.append(Cond("alpn", tuple(_strs(sub))))
                else:
                    conds.append(_generic_cond(f"tls {key}", sub))
        elif name == "http":
            protos.append("http")
            h, c, _ = _combine([_http_matcher_set(s) for s in _dicts(value)])
            hosts += h
            conds += c
        elif name in ("remote_ip", "local_ip"):
            conds.append(Cond(name, tuple(_strs(_dict(value).get("ranges")))))
        elif name == "regexp":
            conds.append(Cond("regexp", tuple(_strs(_dict(value).get("pattern")))))
        elif name == "not":
            inner = [_l4_matcher_set(s) for s in _dicts(value)]
            texts = [
                " and ".join(filter(None, ["/".join(p), _set_plain(h, c)])) for h, c, p in inner
            ]
            conds.append(Cond("not", tuple(texts)))
        elif name in _L4_PROTOCOLS:
            protos.append(name)
            if value not in ({}, [], None, ""):
                conds.append(_generic_cond(name, value))
        else:
            conds.append(_generic_cond(name, value))
    return hosts, conds, protos


# --- route walking ----------------------------------------------------------


@dataclass(frozen=True)
class _Ctx:
    """What is known about a request on the way down the route tree."""

    hosts: tuple[str, ...] = ()
    conds: tuple[Cond, ...] = ()
    protos: tuple[str, ...] = ()
    badges: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    root: str = ""
    tls_terminated: bool = False
    depth: int = 0


class _Walker(ABC):
    """Walks a route tree and collects one ``Flow`` per place a request can end up."""

    layer4 = False

    def __init__(self, base_type: str) -> None:
        self.base_type = base_type
        self.flows: list[Flow] = []

    @abstractmethod
    def match(self, sets: list[_Object]) -> _MatcherSet:
        """Describe a route's matcher sets."""

    @abstractmethod
    def handlers(self, handlers: list[_Object], ctx: _Ctx) -> tuple[list[str], list[str]]:
        """Process one handler chain; returns the badges and notes it introduced."""

    def routes(self, routes: list[_Object], ctx: _Ctx) -> None:
        if ctx.depth > MAX_DEPTH:
            return
        # Handlers of earlier routes that do not answer the request (auth,
        # rewrites, ...) also apply to the routes after them.
        carried_badges: list[str] = []
        carried_notes: list[str] = []
        groups: set[str] = set()
        for route in routes:
            hosts, conds, protos = self.match(_dicts(route.get("match")))
            group = str(route.get("group") or "")
            if group:
                # Routes of one group are mutually exclusive: the first match wins.
                if group in groups and not (hosts or conds or protos):
                    conds = [Cond("otherwise")]
                groups.add(group)
            if hosts and ctx.hosts and tuple(hosts) != ctx.hosts:
                conds = [Cond("host", tuple(hosts)), *conds]
                hosts = []
            route_ctx = replace(
                ctx,
                hosts=ctx.hosts or tuple(hosts),
                conds=ctx.conds + tuple(conds),
                protos=ctx.protos + tuple(protos),
                badges=ctx.badges + tuple(carried_badges),
                notes=ctx.notes + tuple(carried_notes),
                depth=ctx.depth + 1,
            )
            before = len(self.flows)
            badges, notes = self.handlers(_dicts(route.get("handle")), route_ctx)
            if len(self.flows) == before:
                when = _set_plain(hosts, [c for c in conds if c.key != "otherwise"])
                carried_badges += [f"{b} (when {when})" if when else b for b in badges]
                carried_notes += [f"{n} (when {code(when)})" if when else n for n in notes]

    def emit(
        self,
        ctx: _Ctx,
        action: str,
        *,
        detail: str = "",
        upstreams: list[Upstream] | None = None,
        badges: list[str] | None = None,
        notes: list[str] | None = None,
    ) -> None:
        self.flows.append(
            Flow(
                type="+".join(_unique(list(ctx.protos))) or self.base_type,
                layer4=self.layer4,
                hosts=list(ctx.hosts),
                conds=list(ctx.conds),
                action=action,
                detail=detail,
                upstreams=upstreams or [],
                badges=_unique([*ctx.badges, *(badges or [])]),
                notes=_unique([*ctx.notes, *(notes or [])]),
            )
        )


class _HTTPWalker(_Walker):
    def __init__(self, base_type: str, named_routes: _Object) -> None:
        super().__init__(base_type)
        self.named_routes = named_routes

    def match(self, sets: list[_Object]) -> _MatcherSet:
        return _combine([_http_matcher_set(s) for s in sets])

    def handlers(self, handlers: list[_Object], ctx: _Ctx) -> tuple[list[str], list[str]]:
        badges: list[str] = []
        notes: list[str] = []
        unknown: str | None = None
        root = ctx.root
        before = len(self.flows)

        def here() -> _Ctx:
            return replace(
                ctx,
                badges=ctx.badges + tuple(badges),
                notes=ctx.notes + tuple(notes),
                root=root,
            )

        for handler in handlers:
            name = str(handler.get("handler", ""))
            if name == "subroute":
                self.routes(_dicts(handler.get("routes")), here())
            elif name == "invoke":
                route = self.named_routes.get(str(handler.get("name")))
                if isinstance(route, dict):
                    self.routes([_dict(route)], here())
            elif name == "reverse_proxy":
                if _is_forward_auth(handler):
                    badges.append("forward auth")
                    targets = ", ".join(code(u.label) for u in _http_upstreams(handler))
                    notes.append(f"forward auth via {targets}" if targets else "forward auth")
                else:
                    self.emit(
                        here(),
                        "reverse proxy",
                        upstreams=_http_upstreams(handler),
                        notes=_reverse_proxy_notes(handler),
                    )
            elif name == "static_response":
                action, detail = _static_response(handler)
                self.emit(here(), action, detail=detail)
            elif name == "file_server":
                self.emit(
                    here(),
                    "file server",
                    detail=str(handler.get("root") or root),
                )
            elif name == "error":
                status = handler.get("status_code", "")
                self.emit(
                    here(),
                    f"error {status}".strip(),
                    detail=str(handler.get("error") or ""),
                )
            elif name == "authentication":
                badges += _auth_badges(handler)
            elif name == "rewrite":
                notes += _rewrite_notes(handler)
            elif name == "vars":
                root = str(handler.get("root") or root)
            elif name not in _HTTP_IGNORED:
                unknown = name
                notes.append(f"handler {code(name)}")
        if unknown and len(self.flows) == before:
            # Nothing known answers the request, so the unknown handler probably does.
            notes.remove(f"handler {code(unknown)}")
            self.emit(here(), f"handler {unknown}")
        return badges, notes


class _L4Walker(_Walker):
    layer4 = True

    def match(self, sets: list[_Object]) -> _MatcherSet:
        return _combine([_l4_matcher_set(s) for s in sets])

    def handlers(self, handlers: list[_Object], ctx: _Ctx) -> tuple[list[str], list[str]]:
        badges: list[str] = []
        notes: list[str] = []
        unknown: str | None = None
        terminated = ctx.tls_terminated
        before = len(self.flows)

        def here() -> _Ctx:
            return replace(
                ctx,
                badges=ctx.badges + tuple(badges),
                notes=ctx.notes + tuple(notes),
                tls_terminated=terminated,
            )

        for handler in handlers:
            name = str(handler.get("handler", ""))
            if name == "subroute":
                self.routes(_dicts(handler.get("routes")), here())
            elif name == "tls":
                terminated = True
                notes.append("TLS terminated by Caddy")
            elif name == "proxy":
                extra = []
                if "tls" in ctx.protos and not terminated:
                    extra.append("TLS passthrough")
                if handler.get("proxy_protocol"):
                    extra.append(f"sends PROXY protocol {code(handler['proxy_protocol'])}")
                extra += _load_balancing_notes(handler, "selection")
                self.emit(
                    here(),
                    "proxy",
                    upstreams=_l4_upstreams(handler),
                    notes=extra,
                )
            elif name == "tee":
                branch = replace(here(), notes=(*here().notes, "copy of the stream (tee)"))
                self.handlers(_dicts(handler.get("branch")), branch)
            elif name == "proxy_protocol":
                notes.append("accepts PROXY protocol")
            elif name in ("echo", "close", "socks5"):
                self.emit(here(), name)
            elif name != "throttle":
                unknown = name
                notes.append(f"handler {code(name)}")
        if unknown and len(self.flows) == before:
            notes.remove(f"handler {code(unknown)}")
            self.emit(here(), f"handler {unknown}")
        return badges, notes


# --- handlers ---------------------------------------------------------------


def _is_forward_auth(handler: _Object) -> bool:
    """``forward_auth`` is a reverse_proxy that asks an auth service, then continues."""
    request_headers = _dict(_dict(_dict(handler.get("headers")).get("request")).get("set"))
    return bool(handler.get("handle_response")) and "X-Forwarded-Uri" in request_headers


def _http_upstreams(handler: _Object) -> list[Upstream]:
    transport = _dict(handler.get("transport"))
    scheme = ""
    if transport.get("protocol") == "fastcgi":
        scheme = "fastcgi"
    elif transport.get("tls") is not None:
        scheme = "https"
    elif transport.get("versions") == ["h2c"]:
        scheme = "h2c"
    upstreams = [
        Upstream(str(u["dial"]), scheme) for u in _dicts(handler.get("upstreams")) if u.get("dial")
    ]
    dynamic = _dict(handler.get("dynamic_upstreams"))
    sources = _dicts(dynamic.get("sources")) if dynamic.get("source") == "multi" else [dynamic]
    for source in sources:
        name = source.get("name")
        if name:
            port = source.get("port")
            upstreams.append(Upstream(f"{name}:{port}" if port else str(name), scheme))
    return _unique(upstreams)


def _l4_upstreams(handler: _Object) -> list[Upstream]:
    upstreams: list[Upstream] = []
    for upstream in _dicts(handler.get("upstreams")):
        scheme = "tls" if upstream.get("tls") is not None else ""
        upstreams += [Upstream(addr, scheme) for addr in _strs(upstream.get("dial"))]
    return _unique(upstreams)


def _load_balancing_notes(handler: _Object, policy_key: str) -> list[str]:
    selection = _dict(_dict(handler.get("load_balancing")).get(policy_key))
    policy = selection.get("policy")
    return [f"load balancing {code(policy)}"] if policy else []


def _reverse_proxy_notes(handler: _Object) -> list[str]:
    notes = []
    dynamic = _dict(handler.get("dynamic_upstreams")).get("source")
    if dynamic:
        notes.append(f"dynamic upstreams ({code(dynamic)})")
    notes += _load_balancing_notes(handler, "selection_policy")
    notes += _rewrite_notes(_dict(handler.get("rewrite")))
    return notes


def _rewrite_notes(handler: _Object) -> list[str]:
    labels = {
        "uri": "rewrite to",
        "strip_path_prefix": "strip prefix",
        "strip_path_suffix": "strip suffix",
        "method": "method",
    }
    notes = [f"{label} {code(handler[key])}" for key, label in labels.items() if handler.get(key)]
    if handler.get("uri_substring") or handler.get("path_regexp") or handler.get("query"):
        notes.append("rewrites the URI")
    return notes


def _auth_badges(handler: _Object) -> list[str]:
    providers = _dict(handler.get("providers"))
    badges = ["basic auth" if name == "http_basic" else f"auth ({name})" for name in providers]
    return badges or ["auth"]


def _static_response(handler: _Object) -> tuple[str, str]:
    if handler.get("abort"):
        return "abort", ""
    status = str(handler.get("status_code") or "")
    location = _strs(_dict(handler.get("headers")).get("Location"))
    if location:
        return f"redirect {status}".strip(), location[0]
    return f"respond {status or '200'}", str(handler.get("body") or "")


# --- servers ----------------------------------------------------------------


def _top_level_hosts(server: _Object) -> list[str]:
    return [
        host
        for route in _dicts(server.get("routes"))
        for matchers in _dicts(route.get("match"))
        for host in _strs(matchers.get("host"))
    ]


def _http_schemes(server: _Object, http_port: str, https_port: str) -> dict[str, str]:
    """Decide per listen address whether Caddy serves HTTP or HTTPS there.

    This follows Caddy's automatic HTTPS: a server uses TLS when it has
    connection policies, listens only on the HTTPS port, or has a host
    matcher that is not skipped. The HTTP port always stays plain HTTP.
    """
    listen = _strs(server.get("listen"))
    ports = {addr: parse_address(addr).port for addr in listen}
    auto = _dict(server.get("automatic_https"))
    tls = bool(server.get("tls_connection_policies"))
    if not tls and not auto.get("disable") and any(p != http_port for p in ports.values()):
        if all(p == https_port for p in ports.values()):
            tls = True
        else:
            skip = set(_strs(auto.get("skip")))
            tls = any(host not in skip for host in _top_level_hosts(server))
    return {addr: "https" if tls and port != http_port else "http" for addr, port in ports.items()}


def _network(listen: list[str]) -> str:
    kinds = _unique(["udp" if parse_address(a).is_udp else "tcp" for a in listen])
    return "/".join(kinds) or "tcp"


def _http_server(name: str, config: _Object, http_port: str, https_port: str) -> Server:
    listen = _strs(config.get("listen"))
    schemes = _http_schemes(config, http_port, https_port)
    server = Server("http", name, listen, schemes)

    wrappers = [str(w.get("wrapper", "")) for w in _dicts(config.get("listener_wrappers"))]
    if wrappers:
        server.notes.append("listener wrappers: " + ", ".join(code(w) for w in wrappers))
    if "proxy_protocol" in wrappers:
        server.notes.append("accepts PROXY protocol")

    # Without a `tls` placeholder, Caddy runs listener wrappers after the TLS handshake.
    tls_at = wrappers.index("tls") if "tls" in wrappers else -1
    for index, wrapper in enumerate(_dicts(config.get("listener_wrappers"))):
        if wrapper.get("wrapper") != "layer4":
            continue
        before_tls = index < tls_at
        walker = _L4Walker(_network(listen))
        note = "layer4 listener wrapper"
        if "https" in schemes.values():
            note += f", {'before' if before_tls else 'after'} TLS termination"
        ctx = _Ctx(notes=(note,), tls_terminated=not before_tls)
        walker.routes(_dicts(wrapper.get("routes")), ctx)
        server.flows += walker.flows

    http_type = "/".join(_unique(list(schemes.values()))) or "http"
    walker = _HTTPWalker(http_type, _dict(config.get("named_routes")))
    walker.routes(_dicts(config.get("routes")), _Ctx())
    server.flows += walker.flows
    return server


def _l4_server(name: str, config: _Object) -> Server:
    listen = _strs(config.get("listen"))
    walker = _L4Walker(_network(listen))
    walker.routes(_dicts(config.get("routes")), _Ctx())
    return Server("layer4", name, listen, flows=walker.flows)


def parse_config(config: object) -> list[Server]:
    """Turn a Caddy JSON config (as served by ``/config/``) into servers with flows."""
    config = _dict(config)
    apps = _dict(config.get("apps"))
    if not apps and ("http" in config or "layer4" in config):
        apps = config  # the `apps` object itself, e.g. from /config/apps
    http = _dict(apps.get("http"))
    http_port = str(http.get("http_port") or 80)
    https_port = str(http.get("https_port") or 443)
    servers = [
        _http_server(name, _dict(server), http_port, https_port)
        for name, server in _dict(http.get("servers")).items()
    ]
    servers += [
        _l4_server(name, _dict(server))
        for name, server in _dict(_dict(apps.get("layer4")).get("servers")).items()
    ]
    return servers
