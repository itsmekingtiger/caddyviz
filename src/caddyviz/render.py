"""Render servers and flows as markdown tables and a mermaid diagram."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .parse import code
from .text import (
    Natural,
    condition_label,
    display_width,
    natural_key,
    response_label,
    server_title,
)

if TYPE_CHECKING:
    from .model import Cond, Flow, Server, Upstream


# --- markdown ---------------------------------------------------------------


def _cell(text: str) -> str:
    """Make text safe for a table cell: one line, no unescaped pipes."""
    text = " ".join(text.split())
    return re.sub(r"(?<!\\)\|", r"\\|", text)


def _escape(text: str) -> str:
    """Escape markdown markup in plain text."""
    text = re.sub(r"([\\`*\[\]<>])", r"\\\1", text)
    # An underscore inside a word (remote_ip) is not emphasis and stays readable.
    return re.sub(r"(?<![A-Za-z0-9])_|_(?![A-Za-z0-9])", r"\\_", text)


def table(headers: list[str], rows: list[list[str]]) -> list[str]:
    """An aligned markdown table."""
    cells = [headers] + [[_cell(c) for c in row] for row in rows]
    widths = [max(3, *(display_width(row[i]) for row in cells)) for i in range(len(headers))]

    def line(row: list[str]) -> str:
        padded = (c + " " * (w - display_width(c)) for c, w in zip(row, widths, strict=True))
        return "| " + " | ".join(padded) + " |"

    return [
        line(cells[0]),
        line(["-" * w for w in widths]),
        *map(line, cells[1:]),
    ]


def _codes(values: list[str] | tuple[str, ...]) -> str:
    return ", ".join(code(v) for v in values)


def _cond_md(cond: Cond) -> str:
    if not cond.values:
        return f"*{_escape(cond.key)}*"
    return f"{_escape(cond.key)} {_codes(cond.values)}"


def _conds_md(flow: Flow) -> str:
    return "; ".join(_cond_md(c) for c in flow.conds)


def _action_md(flow: Flow) -> str:
    return _escape(flow.action) + (f" {code(flow.detail)}" if flow.detail else "")


def _notes_md(flow: Flow) -> str:
    return "; ".join([*map(_escape, flow.badges), *flow.notes])


def _server_section(server: Server) -> list[str]:
    kind = "HTTP" if server.app == "http" else "Layer4"
    intro = f"{kind} server listening on {_codes(server.listen) or 'no address'}"
    if server.notes:
        intro += f" ({'; '.join(server.notes)})"
    lines = [f"### {_escape(server.name)}", "", intro + ".", ""]
    if not server.flows:
        return [*lines, "No routes to show.", ""]
    rows = [
        [
            code(flow.type),
            _codes(flow.hosts) or "*any*",
            _conds_md(flow),
            _action_md(flow),
            _codes([u.label for u in flow.upstreams]),
            _notes_md(flow),
        ]
        for flow in server.flows
    ]
    headers = ["Type", "Host", "Condition", "Action", "Upstream", "Notes"]
    return [*lines, *table(headers, rows), ""]


def _upstream_section(servers: list[Server]) -> list[str]:
    """The reverse view: for every upstream, the requests that reach it."""
    entries: list[tuple[Upstream, str, str]] = [
        (upstream, request, _conds_md(flow))
        for server in servers
        for flow in server.flows
        for upstream in flow.upstreams
        for request in server.requests(flow)
    ]

    def key(
        entry: tuple[Upstream, str, str],
    ) -> tuple[Natural, Natural, Natural, str]:
        upstream = entry[0]
        return (
            natural_key(upstream.group),
            natural_key(upstream.server),
            natural_key(upstream.service),
            upstream.label,
        )

    rows: dict[tuple[str, str, str, str], None] = {}
    for upstream, request, conds in sorted(entries, key=key):  # stable: keeps config order
        rows[code(upstream.server), code(upstream.label), code(request), conds] = None
    if not rows:
        return []
    headers = ["Server", "Upstream", "Request", "Condition"]
    return ["## Upstreams", "", *table(headers, [list(r) for r in rows]), ""]


# --- mermaid ----------------------------------------------------------------


def _mermaid_text(text: str) -> str:
    """Quote text for use as a mermaid label."""
    text = " ".join(text.split())
    replacements = {
        "#": "#35;", "&": "#amp;", '"': "#quot;", "<": "#lt;", ">": "#gt;",
        "|": "#124;", "`": "'",
    }  # fmt: skip
    return '"' + "".join(replacements.get(ch, ch) for ch in text) + '"'


def _entry_label(flow: Flow, server: Server) -> str:
    if not flow.layer4:
        return "<br/>".join(flow.hosts) if flow.hosts else "any host"
    names = [f"{flow.type} {host}" for host in flow.hosts] or [flow.type]
    # Inside an HTTP server, tell the layer4 listener wrapper apart from HTTP hosts.
    return "<br/>".join(names) + (" (layer4)" if server.app == "http" else "")


def _label_with_breaks(label: str) -> str:
    """Quote a label but keep the ``<br/>`` separators that were put in on purpose."""
    return '"' + "<br/>".join(_mermaid_text(p)[1:-1] for p in label.split("<br/>")) + '"'


# Node kinds: legend text, shape brackets and style. Each kind differs in shape
# as well as in color, so the diagram still reads without color vision. Fills
# are light tints with dark text, which stays legible on light and dark pages.
_KINDS: dict[str, tuple[str, str, str, str]] = {
    "host": (
        "HTTP host",
        "[",
        "]",
        "fill:#cce3fd,stroke:#257de0,stroke-width:2px,color:#191919",
    ),
    "layer4": (
        "layer4 match",
        "{{",
        "}}",
        "fill:#fcdccb,stroke:#f47230,stroke-width:2px,color:#191919",
    ),
    "upstream": (
        "upstream",
        "[[",
        "]]",
        "fill:#bfede4,stroke:#00b894,stroke-width:2px,color:#191919",
    ),
    "response": (
        "answered by Caddy",
        "([",
        "])",
        "fill:#efefef,stroke:#666666,stroke-width:1px,color:#191919,stroke-dasharray:4 3",
    ),
}


def _node(node_id: str, label: str, kind: str) -> str:
    """A node definition; ``label`` must already be quoted."""
    _, opening, closing, _ = _KINDS[kind]
    return f"{node_id}{opening}{label}{closing}:::{kind}"


def _legend(kinds: set[str]) -> list[str]:
    """A legend box and the style definitions for the node kinds in use."""
    used = [kind for kind in _KINDS if kind in kinds]
    out = ['    subgraph legend["Legend"]']
    out += [
        f"        {_node(f'k{i}', _mermaid_text(_KINDS[kind][0]), kind)}"
        for i, kind in enumerate(used, 1)
    ]
    out.append("    end")
    return [*out, *(f"    classDef {kind} {_KINDS[kind][3]}" for kind in used)]


def diagram(servers: list[Server]) -> list[str]:
    """A mermaid flowchart: listeners and hosts on the left, upstreams on the right."""
    servers = [s for s in servers if s.flows]
    if not servers:
        return []
    out = ["flowchart LR", '    subgraph caddy["Caddy"]']
    edges: dict[str, None] = {}
    upstream_ids: dict[Upstream, str] = {}
    kinds: set[str] = set()

    for index, server in enumerate(servers, 1):
        out.append(f"        subgraph s{index}[{_mermaid_text(server_title(server))}]")
        entry_ids: dict[tuple[bool, str, tuple[str, ...]], str] = {}
        response_ids: dict[str, str] = {}
        for flow in server.flows:
            key = (
                flow.layer4,
                flow.type if flow.layer4 else "",
                tuple(flow.hosts),
            )
            if key not in entry_ids:
                entry_ids[key] = f"s{index}e{len(entry_ids) + 1}"
                label = _label_with_breaks(_entry_label(flow, server))
                kind = "layer4" if flow.layer4 else "host"
                kinds.add(kind)
                out.append(f"            {_node(entry_ids[key], label, kind)}")
            source = entry_ids[key]
            label = condition_label(flow)
            link = f"|{_mermaid_text(label)}|" if label else ""
            if flow.is_proxy:
                for upstream in flow.upstreams:
                    target = upstream_ids.setdefault(upstream, f"u{len(upstream_ids) + 1}")
                    edges[f"    {source} -->{link} {target}"] = None
            else:
                text = response_label(flow)
                if text not in response_ids:
                    response_ids[text] = f"s{index}r{len(response_ids) + 1}"
                    kinds.add("response")
                    node = _node(response_ids[text], _mermaid_text(text), "response")
                    out.append(f"            {node}")
                edges[f"    {source} -.->{link} {response_ids[text]}"] = None
        out.append("        end")
    out.append("    end")

    if upstream_ids:
        kinds.add("upstream")
    groups: dict[str, list[Upstream]] = {}
    for upstream in upstream_ids:
        groups.setdefault(upstream.group, []).append(upstream)
    for index, group in enumerate(sorted(groups, key=natural_key), 1):
        upstreams = sorted(groups[group], key=lambda u: (natural_key(u.service), u.label))
        nodes = [_node(upstream_ids[u], _mermaid_text(u.label), "upstream") for u in upstreams]
        if len(nodes) == 1:  # a box around a single upstream adds nothing
            out.append(f"    {nodes[0]}")
            continue
        out.append(f"    subgraph h{index}[{_mermaid_text(group)}]")
        out += [f"        {node}" for node in nodes]
        out.append("    end")
    return [*out, *edges, *_legend(kinds)]


# --- document ---------------------------------------------------------------


def _image_link(path: str) -> str:
    destination = f"<{path}>" if re.search(r"[\s()]", path) else path
    return f"![Routing diagram]({destination})"


def render(servers: list[Server], title: str = "Caddy routing", image: str | None = None) -> str:
    """The whole markdown document.

    With ``image``, the overview links to that picture (the SVG diagram)
    instead of embedding the mermaid diagram.
    """
    lines = [f"# {title}", ""]
    if not any(server.flows for server in servers):
        lines += [
            "No reverse proxy or layer4 routes found in this configuration.",
            "",
        ]
    chart = diagram(servers)
    if chart and image:
        lines += ["## Overview", "", _image_link(image), ""]
    elif chart:
        lines += ["## Overview", "", "```mermaid", *chart, "```", ""]
    if servers:
        lines += ["## Routes", ""]
        for server in servers:
            lines += _server_section(server)
    lines += _upstream_section(servers)
    return "\n".join(lines).rstrip("\n") + "\n"
