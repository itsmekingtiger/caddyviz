import json
from pathlib import Path

import pytest

from caddyviz.model import Cond, Upstream, parse_address
from caddyviz.parse import parse_config

EXAMPLE = json.loads((Path(__file__).parent / "data" / "example.json").read_text())


def http_config(routes, **server):
    return {
        "apps": {"http": {"servers": {"srv0": {"listen": [":443"], "routes": routes, **server}}}}
    }


def l4_config(routes, listen=(":5000",)):
    return {"apps": {"layer4": {"servers": {"l4": {"listen": list(listen), "routes": routes}}}}}


def proxy(*dials, **extra):
    return {
        "handler": "reverse_proxy",
        "upstreams": [{"dial": d} for d in dials],
        **extra,
    }


def flows(config):
    return [flow for server in parse_config(config) for flow in server.flows]


@pytest.mark.parametrize(
    ("raw", "network", "host", "port"),
    [
        (":443", "tcp", "", "443"),
        ("127.0.0.1:8080", "tcp", "127.0.0.1", "8080"),
        ("udp/:53", "udp", "", "53"),
        ("[::1]:2019", "tcp", "::1", "2019"),
        ("unix//run/app.sock", "unix", "/run/app.sock", ""),
        (
            "{http.reverse_proxy.upstream.hostport}",
            "tcp",
            "{http.reverse_proxy.upstream.hostport}",
            "",
        ),
        ("backend", "tcp", "backend", ""),
    ],
)
def test_parse_address(raw, network, host, port):
    addr = parse_address(raw)
    assert (addr.network, addr.host, addr.port) == (network, host, port)


def test_empty_configs_do_not_crash():
    assert parse_config(None) == []
    assert parse_config({}) == []
    assert parse_config({"apps": {"http": {"servers": {"srv0": None}}}})[0].flows == []


def test_accepts_the_apps_object_itself():
    servers = parse_config(EXAMPLE["apps"])
    assert [s.name for s in servers] == ["srv0", "srv1", "mixed", "dns"]


def test_host_route_with_nested_subroute():
    config = http_config(
        [
            {
                "match": [{"host": ["a.example.com"]}],
                "handle": [
                    {
                        "handler": "subroute",
                        "routes": [{"handle": [proxy("localhost:9000")]}],
                    }
                ],
                "terminal": True,
            }
        ]
    )
    (flow,) = flows(config)
    assert flow.type == "https"
    assert flow.hosts == ["a.example.com"]
    assert flow.conds == []
    assert flow.action == "reverse proxy"
    assert flow.upstreams == [Upstream("localhost:9000")]


def test_grouped_routes_get_an_otherwise_fallback():
    server = parse_config(EXAMPLE)[0]
    admin = [f for f in server.flows if f.hosts == ["admin.example.com"]]
    assert [f.conds for f in admin] == [
        [Cond("remote_ip", ("192.168.0.0/16", "10.0.0.0/8"))],
        [Cond("otherwise")],
    ]
    assert admin[0].upstreams == [Upstream("10.0.0.20:8443", "https")]
    assert admin[0].badges == ["basic auth"]
    assert (admin[1].action, admin[1].detail) == ("respond 403", "Forbidden")
    assert not admin[1].is_proxy


def test_secrets_never_reach_the_output_model():
    assert "not-a-real-hash" not in repr(parse_config(EXAMPLE))


def test_rewrite_and_load_balancing_notes():
    server = parse_config(EXAMPLE)[0]
    api = next(f for f in server.flows if f.conds == [Cond("path", ("/api/*",))])
    assert [u.address for u in api.upstreams] == [
        "10.0.0.11:8080",
        "10.0.0.12:8080",
    ]
    assert api.notes == ["strip prefix `/api`", "load balancing `least_conn`"]


def test_static_responses():
    server = parse_config(EXAMPLE)[0]
    by_host = {f.hosts[0]: f for f in server.flows if not f.is_proxy and not f.conds}
    assert by_host["old.example.com"].action == "redirect 308"
    assert by_host["old.example.com"].detail == "https://app.example.com{http.request.uri}"
    assert by_host["*.example.com"].action == "abort"


def test_middleware_of_an_earlier_route_applies_to_later_routes():
    auth = {"handler": "authentication", "providers": {"http_basic": {}}}
    config = http_config(
        [
            {"match": [{"path": ["/admin/*"]}], "handle": [auth]},
            {"handle": [proxy("localhost:9000")]},
        ]
    )
    (flow,) = flows(config)
    assert flow.badges == ["basic auth (when path /admin/*)"]


def test_forward_auth_is_not_a_destination():
    forward_auth = proxy(
        "authelia:9091",
        headers={"request": {"set": {"X-Forwarded-Uri": ["{http.request.uri}"]}}},
        handle_response=[{"match": {"status_code": [2]}, "routes": []}],
        rewrite={"method": "GET", "uri": "/api/verify"},
    )
    config = http_config([{"handle": [forward_auth, proxy("localhost:9000")]}])
    (flow,) = flows(config)
    assert flow.upstreams == [Upstream("localhost:9000")]
    assert flow.badges == ["forward auth"]
    assert flow.notes == ["forward auth via `authelia:9091`"]


def test_or_matcher_sets():
    host_only = http_config(
        [
            {
                "match": [
                    {"host": ["a.example.com"]},
                    {"host": ["b.example.com"]},
                ],
                "handle": [proxy("x:1")],
            }
        ]
    )
    assert flows(host_only)[0].hosts == ["a.example.com", "b.example.com"]

    mixed = http_config(
        [
            {
                "match": [
                    {"path": ["/a"]},
                    {"method": ["POST"], "path": ["/b"]},
                ],
                "handle": [proxy("x:1")],
            }
        ]
    )
    assert flows(mixed)[0].conds == [Cond("any of", ("path /a", "method POST and path /b"))]


def test_not_matcher_and_unknown_matcher():
    config = http_config(
        [
            {
                "match": [{"not": [{"path": ["/health"]}], "custom": {"a": 1}}],
                "handle": [proxy("x:1")],
            }
        ]
    )
    assert flows(config)[0].conds == [
        Cond("not", ("path /health",)),
        Cond("custom", ('{"a":1}',)),
    ]


def test_named_route_is_followed():
    config = http_config(
        [{"handle": [{"handler": "invoke", "name": "backend"}]}],
        named_routes={"backend": {"handle": [proxy("localhost:9000")]}},
    )
    assert flows(config)[0].upstreams == [Upstream("localhost:9000")]


def test_unknown_handler_that_answers_the_request():
    config = http_config([{"handle": [{"handler": "webdav"}]}])
    (flow,) = flows(config)
    assert flow.action == "handler webdav"
    assert flow.notes == []


def test_upstream_schemes_and_dynamic_upstreams():
    config = http_config(
        [
            {"handle": [proxy("php:9000", transport={"protocol": "fastcgi"})]},
            {
                "handle": [
                    proxy(
                        "grpc:50051",
                        transport={"protocol": "http", "versions": ["h2c"]},
                    )
                ]
            },
            {
                "handle": [
                    {
                        "handler": "reverse_proxy",
                        "dynamic_upstreams": {
                            "source": "a",
                            "name": "app.internal",
                            "port": "8080",
                        },
                    }
                ]
            },
        ]
    )
    labels = [u.label for f in flows(config) for u in f.upstreams]
    assert labels == [
        "fastcgi://php:9000",
        "h2c://grpc:50051",
        "app.internal:8080",
    ]


@pytest.mark.parametrize(
    ("server", "expected"),
    [
        ({"listen": [":443"]}, {":443": "https"}),
        ({"listen": [":80"]}, {":80": "http"}),
        # Not only the HTTPS port and no host to get a certificate for: Caddy stays on HTTP.
        ({"listen": [":80", ":443"]}, {":80": "http", ":443": "http"}),
        (
            {"listen": [":8080"]},
            {":8080": "http"},
        ),  # no host matcher: nothing to get a certificate for
        (
            {"listen": [":8080"], "tls_connection_policies": [{}]},
            {":8080": "https"},
        ),
        (
            {"listen": [":443"], "automatic_https": {"disable": True}},
            {":443": "http"},
        ),
    ],
)
def test_http_scheme_without_hosts(server, expected):
    config = {
        "apps": {"http": {"servers": {"srv0": {**server, "routes": [{"handle": [proxy("x:1")]}]}}}}
    }
    assert parse_config(config)[0].schemes == expected


def test_http_scheme_follows_automatic_https_skip():
    servers = {s.name: s for s in parse_config(EXAMPLE)}
    assert servers["srv1"].schemes == {":8080": "http"}  # its only host is skipped
    route = {"match": [{"host": ["a.example.com"]}], "handle": [proxy("x:1")]}
    both = {"listen": [":80", ":443"], "routes": [route]}
    config = {"apps": {"http": {"servers": {"srv0": both}}}}
    assert parse_config(config)[0].schemes == {":80": "http", ":443": "https"}
    config = {"apps": {"http": {"servers": {"srv0": {"listen": [":8080"], "routes": [route]}}}}}
    assert parse_config(config)[0].schemes == {":8080": "https"}


def test_layer4_listener_wrapper_before_tls():
    server = parse_config(EXAMPLE)[0]
    flow = server.flows[0]
    assert flow.layer4
    assert flow.type == "tls"
    assert flow.hosts == ["legacy.example.com"]
    assert flow.upstreams == [Upstream("10.0.0.5:443")]
    assert flow.notes == [
        "layer4 listener wrapper, before TLS termination",
        "TLS passthrough",
    ]
    assert server.requests(flow) == ["tls://legacy.example.com:443"]


def test_layer4_listener_wrapper_without_tls_placeholder_runs_after_tls():
    wrapper = {
        "wrapper": "layer4",
        "routes": [
            {
                "match": [{"http": [{"host": ["a.example.com"]}]}],
                "handle": [{"handler": "proxy", "upstreams": [{"dial": ["x:1"]}]}],
            }
        ],
    }
    config = http_config([], listener_wrappers=[wrapper])
    (flow,) = flows(config)
    assert flow.type == "http"
    assert flow.hosts == ["a.example.com"]
    assert flow.notes == ["layer4 listener wrapper, after TLS termination"]


def test_layer4_app():
    servers = {s.name: s for s in parse_config(EXAMPLE)}
    db, ssh = servers["mixed"].flows
    assert (db.type, db.hosts) == ("tls", ["db.example.com"])
    assert db.notes == ["TLS terminated by Caddy", "sends PROXY protocol `v2`"]
    assert (ssh.type, ssh.hosts) == ("ssh", [])
    assert servers["mixed"].requests(ssh) == ["ssh://:8443"]

    (dns,) = servers["dns"].flows
    assert dns.type == "udp"
    assert [u.server for u in dns.upstreams] == ["1.1.1.1", "8.8.8.8"]
    assert [u.service for u in dns.upstreams] == ["53", "53"]


def test_layer4_subroute_combines_protocols_and_conditions():
    config = l4_config(
        [
            {
                "match": [{"tls": {}}],
                "handle": [
                    {"handler": "tls"},
                    {
                        "handler": "subroute",
                        "routes": [
                            {
                                "match": [
                                    {
                                        "http": [{"host": ["a.example.com"]}],
                                        "remote_ip": {"ranges": ["10.0.0.0/8"]},
                                    }
                                ],
                                "handle": [
                                    {
                                        "handler": "proxy",
                                        "upstreams": [{"dial": ["x:80"], "tls": {}}],
                                    }
                                ],
                            }
                        ],
                    },
                ],
            }
        ]
    )
    (flow,) = flows(config)
    assert flow.type == "tls+http"
    assert flow.hosts == ["a.example.com"]
    assert flow.conds == [Cond("remote_ip", ("10.0.0.0/8",))]
    assert flow.upstreams == [Upstream("x:80", "tls")]
    assert flow.notes == ["TLS terminated by Caddy"]


def test_requests_omit_default_ports_only():
    servers = {s.name: s for s in parse_config(EXAMPLE)}
    srv0, srv1 = servers["srv0"], servers["srv1"]
    assert srv0.requests(srv0.flows[1]) == ["https://app.example.com"]
    assert srv1.requests(srv1.flows[0]) == ["http://internal.example.com:8080"]


def test_requests_on_a_unix_socket_listener():
    route = {"match": [{"host": ["a.example.com"]}], "handle": [proxy("x:1")]}
    server = {
        "listen": ["unix//run/caddy.sock"],
        "routes": [route, {"handle": [proxy("y:1")]}],
    }
    (parsed,) = parse_config({"apps": {"http": {"servers": {"srv0": server}}}})
    assert parsed.requests(parsed.flows[0]) == ["https://a.example.com via unix//run/caddy.sock"]
    assert parsed.requests(parsed.flows[1]) == ["https via unix//run/caddy.sock"]


def test_upstream_grouping():
    assert Upstream("127.0.0.1:2000").group == Upstream("localhost:9012").group == "localhost"
    assert Upstream("unix//run/app.sock").server == "unix socket"
    assert Upstream("unix//run/app.sock").service == "/run/app.sock"
    assert Upstream(":8080").server == "localhost"
