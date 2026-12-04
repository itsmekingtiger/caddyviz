import itertools
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from caddyviz.model import Cond, Flow, Server, Upstream
from caddyviz.parse import parse_config
from caddyviz.svg import SERIES, svg

EXAMPLE = json.loads((Path(__file__).parent / "data" / "example.json").read_text())
NS = {"s": "http://www.w3.org/2000/svg"}


def parse(document):
    return ET.fromstring(document)


def texts(root):
    return [t.text for t in root.findall("s:text", NS)]


def links(root):
    """Start and end point of every curve."""
    points = []
    for path in root.findall("s:path", NS):
        numbers = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", path.get("d"))]
        points.append((numbers[0], numbers[1], numbers[-2], numbers[-1]))
    return points


def test_example_is_well_formed_and_complete():
    root = parse(svg(parse_config(EXAMPLE), title="Edge <proxy>"))
    assert root.find("s:title", NS).text == "Edge <proxy>"
    shown = texts(root)
    for expected in [
        "Upstreams",
        "srv0 · https :443",
        "mixed · layer4 :8443",
        "legacy.example.com",
        "path /api/*",
        "remote_ip 192.168.0.0/16, 10.0.0.0/8; [basic auth]",
        "respond 403: Forbidden",
        "abort",
        "https://10.0.0.20:8443",
        "unix//run/app.sock",
    ]:
        assert expected in shown
    # app.example.com and admin.example.com have two rows each but are named once
    assert shown.count("app.example.com") == 1
    assert shown.count("otherwise") == 2
    assert "Caddy" not in shown  # the server cards carry no column heading
    assert "not-a-real-hash" not in svg(parse_config(EXAMPLE))


def test_one_curve_per_proxied_request_and_upstream():
    servers = parse_config(EXAMPLE)
    expected = sum(len(flow.upstreams) for server in servers for flow in server.flows)
    assert len(links(parse(svg(servers)))) == expected == 10


def test_upstreams_are_right_of_caddy_and_inside_the_canvas():
    root = parse(svg(parse_config(EXAMPLE)))
    width, height = float(root.get("width")), float(root.get("height"))
    cards = [r for r in root.findall("s:rect", NS) if r.get("class") == "card"]
    columns = sorted({c.get("x") for c in cards}, key=float)
    assert len(columns) == 2  # one column of server cards, one column of upstream cards
    edges = [float(x) for x in columns]
    left_cards = [c for c in cards if c.get("x") == columns[0]]
    caddy_right = edges[0] + float(left_cards[0].get("width"))
    assert edges[1] > caddy_right
    for x1, y1, x2, y2 in links(root):
        assert x1 == pytest.approx(caddy_right, abs=0.11)  # coordinates are rounded to 0.1
        assert x2 == pytest.approx(edges[1], abs=0.11)
        assert 0 < y1 < height
        assert 0 < y2 < height
    for card in cards:
        assert float(card.get("x")) + float(card.get("width")) < width
        assert float(card.get("y")) + float(card.get("height")) < height


def test_cards_in_a_column_do_not_overlap():
    root = parse(svg(parse_config(EXAMPLE)))
    columns = {}
    for rect in root.findall("s:rect", NS):
        if rect.get("class") == "card":
            span = (float(rect.get("y")), float(rect.get("y")) + float(rect.get("height")))
            columns.setdefault(rect.get("x"), []).append(span)
    for spans in columns.values():
        spans.sort()
        assert all(a[1] < b[0] for a, b in itertools.pairwise(spans))


def test_upstream_order_follows_the_requests():
    # The first request goes to b, the second to a: b is placed above a, so the curves do not cross.
    flows = [
        Flow("https", False, hosts=["one.example.com"], upstreams=[Upstream("b:1")]),
        Flow("https", False, hosts=["two.example.com"], upstreams=[Upstream("a:1")]),
    ]
    root = parse(svg([Server("http", "srv0", [":443"], flows=flows)]))
    shown = texts(root)
    assert shown.index("b:1") < shown.index("a:1")
    (first, second) = links(root)
    assert first[1] < second[1]
    assert first[3] < second[3]


def test_upstreams_on_one_machine_share_a_card_and_a_color():
    flow = Flow("https", False, upstreams=[Upstream("127.0.0.1:2000"), Upstream("localhost:9012")])
    other = Flow("https", False, hosts=["x"], upstreams=[Upstream("10.0.0.1:80")])
    root = parse(svg([Server("http", "srv0", [":443"], flows=[flow, other])]))
    assert "localhost" in texts(root)  # the machine card has a title
    assert "10.0.0.1" not in texts(root)  # a lone upstream needs none
    colors = [path.get("stroke") for path in root.findall("s:path", NS)]
    assert colors == [SERIES[0][0], SERIES[0][0], SERIES[1][0]]


def test_machines_beyond_the_palette_are_neutral_not_recolored():
    flows = [
        Flow("https", False, hosts=[f"h{i}"], upstreams=[Upstream(f"10.0.0.{i}:80")])
        for i in range(10)
    ]
    root = parse(svg([Server("http", "srv0", [":443"], flows=flows)]))
    colors = [path.get("stroke") for path in root.findall("s:path", NS)]
    assert colors[:8] == [light for light, _ in SERIES]
    assert colors[8] == colors[9]
    assert colors[8] not in colors[:8]


def test_text_is_escaped_and_shortened():
    flow = Flow(
        "https",
        False,
        hosts=['a"<b>&.example.com'],
        conds=[Cond("expression", ("x" * 200,))],
        action="respond 200",
        detail="<script>alert(1)</script>\x00",
    )
    document = svg([Server("http", "srv <0>", [":443"], flows=[flow])])
    root = parse(document)  # raises if the markup is broken
    shown = texts(root)
    assert 'a"<b>&.example.com' in shown
    assert "respond 200: <script>alert(1)</script>" in shown
    assert "<script>" not in document
    assert max(len(t) for t in shown) <= 70


def test_dark_mode_colors_are_in_a_media_query():
    document = svg(parse_config(EXAMPLE))
    assert "@media (prefers-color-scheme: dark){" in document
    assert ".surface{fill:#191919}" in document
    assert f".link.s1{{stroke:{SERIES[0][1]}}}" in document


def test_no_routes():
    root = parse(svg(parse_config({})))
    assert texts(root) == ["No reverse proxy or layer4 routes found in this configuration."]


def test_only_responses_has_no_upstream_column():
    flow = Flow("https", False, hosts=["a.example.com"], action="abort")
    root = parse(svg([Server("http", "srv0", [":443"], flows=[flow])]))
    assert "Upstreams" not in texts(root)
    assert links(root) == []
