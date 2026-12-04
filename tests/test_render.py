import json
from pathlib import Path

from caddyviz.model import Cond, Flow, Server, Upstream
from caddyviz.parse import parse_config
from caddyviz.render import diagram, render, table

EXAMPLE = json.loads((Path(__file__).parent / "data" / "example.json").read_text())


def test_table_is_aligned_and_escapes_pipes():
    lines = table(["A", "Name"], [["`a|b`", "x"], ["한글", "longer value"]])
    assert lines == [
        "| A      | Name         |",
        "| ------ | ------------ |",
        "| `a\\|b` | x            |",
        "| 한글   | longer value |",
    ]


def test_document_structure():
    document = render(parse_config(EXAMPLE), title="My proxy")
    headings = [line for line in document.splitlines() if line.startswith("#")]
    assert headings == [
        "# My proxy",
        "## Overview",
        "## Routes",
        "### srv0",
        "### srv1",
        "### mixed",
        "### dns",
        "## Upstreams",
    ]
    assert document.endswith("|\n")
    assert "not-a-real-hash" not in document


def test_route_table_rows():
    document = render(parse_config(EXAMPLE))
    rows = [
        [c.strip() for c in line.strip("|").split(" | ")]
        for line in document.splitlines()
        if line.startswith("|")
    ]
    assert [
        "`https`",
        "`admin.example.com`",
        "*otherwise*",
        "respond 403 `Forbidden`",
        "",
        "",
    ] in rows
    assert [
        "`https`",
        "`app.example.com`",
        "path `/api/*`",
        "reverse proxy",
        "`10.0.0.11:8080`, `10.0.0.12:8080`",
        "strip prefix `/api`; load balancing `least_conn`",
    ] in rows
    assert ["`ssh`", "*any*", "", "proxy", "`10.0.0.40:22`", ""] in rows


def test_upstream_table_lists_requests_per_upstream_in_natural_order():
    document = render(parse_config(EXAMPLE))
    section = document.split("## Upstreams")[1]
    servers = [
        line.split("|")[1].strip() for line in section.splitlines() if line.startswith("| `")
    ]
    assert servers == [
        "`1.1.1.1`",
        "`8.8.8.8`",
        "`10.0.0.5`",
        "`10.0.0.11`",
        "`10.0.0.12`",
        "`10.0.0.20`",
        "`10.0.0.30`",
        "`10.0.0.40`",
        "`localhost`",
        "`unix socket`",
    ]
    assert (
        "| `10.0.0.5`    | `10.0.0.5:443`           | `tls://legacy.example.com:443`     |"
        in section
    )


def test_diagram_edges():
    lines = diagram(parse_config(EXAMPLE))
    assert lines[0] == "flowchart LR"
    text = "\n".join(lines)
    assert '{{"tls legacy.example.com (layer4)"}}:::layer4' in text  # wrapper in an HTTP server
    assert 's3e1{{"tls db.example.com"}}:::layer4' in text  # layer4 app server
    assert 's1e2["app.example.com"]:::host' in text
    assert 's1r1(["respond 403: Forbidden"]):::response' in text
    assert 'u1[["10.0.0.5:443"]]:::upstream' in text
    assert '-->|"remote_ip 192.168.0.0/16, 10.0.0.0/8; [basic auth]"|' in text
    assert '-.->|"otherwise"|' in text  # responses use dotted edges
    # Caddy, four servers and the legend; no box per lone upstream
    assert text.count("subgraph") == 6


def test_diagram_groups_upstreams_on_the_same_server():
    flow = Flow(
        "https",
        False,
        upstreams=[Upstream("127.0.0.1:2000"), Upstream("localhost:9012")],
    )
    lines = diagram([Server("http", "srv0", [":443"], flows=[flow])])
    start = lines.index('    subgraph h1["localhost"]')
    assert lines[start + 1 : start + 4] == [
        '        u1[["127.0.0.1:2000"]]:::upstream',
        '        u2[["localhost:9012"]]:::upstream',
        "    end",
    ]


def test_diagram_legend_and_styles_cover_only_the_kinds_in_use():
    flow = Flow("https", False, upstreams=[Upstream("x:1")])
    lines = diagram([Server("http", "srv0", [":443"], flows=[flow])])
    start = lines.index('    subgraph legend["Legend"]')
    assert lines[start:] == [
        '    subgraph legend["Legend"]',
        '        k1["HTTP host"]:::host',
        '        k2[["upstream"]]:::upstream',
        "    end",
        "    classDef host fill:#cce3fd,stroke:#257de0,stroke-width:2px,color:#191919",
        "    classDef upstream fill:#bfede4,stroke:#00b894,stroke-width:2px,color:#191919",
    ]

    kinds = {line.split()[1] for line in diagram(parse_config(EXAMPLE)) if "classDef" in line}
    assert kinds == {"host", "layer4", "upstream", "response"}


def test_diagram_escapes_labels_and_shortens_long_lists():
    flow = Flow(
        "https",
        False,
        hosts=['a"b.example.com'],
        conds=[
            Cond("path ~", ("^/(a|b)$",)),
            Cond("remote_ip", ("1.1.1.1", "2.2.2.2", "3.3.3.3", "4.4.4.4")),
        ],
        upstreams=[Upstream("x:1")],
    )
    text = "\n".join(diagram([Server("http", 'srv "0"', [":443"], flows=[flow])]))
    assert '["a#quot;b.example.com"]' in text
    assert 'subgraph s1["srv #quot;0#quot; · https :443"]' in text
    assert '-->|"path ~ ^/(a#124;b)$; remote_ip 1.1.1.1, 2.2.2.2, +2 more"|' in text


def test_markdown_cells_escape_markup():
    flow = Flow(
        "https",
        False,
        conds=[Cond("a|b", ("x|y", "has `tick`"))],
        action="handler *x*",
        upstreams=[],
    )
    document = render([Server("http", "_srv_", [":443"], flows=[flow])])
    assert "### \\_srv\\_" in document
    assert "a\\|b `x\\|y`, `` has `tick` ``" in document
    assert "handler \\*x\\*" in document


def test_no_routes():
    document = render(parse_config({}))
    assert (
        document
        == "# Caddy routing\n\nNo reverse proxy or layer4 routes found in this configuration.\n"
    )
