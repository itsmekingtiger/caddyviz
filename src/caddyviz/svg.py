"""Render servers and flows as a standalone SVG wiring diagram.

Requests are rows on the left, one card per Caddy server. Upstreams are rows
on the right, one card per machine. A curve joins each proxied request to its
upstream; a request that Caddy answers itself ends in a chip in its own row.

Every position is computed here, so the layout does not depend on a layout
engine: rows never overlap, and the upstream cards are ordered to keep the
curves from crossing more than they must. Text is set in a monospace font so
that its width can be known without a browser.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import escape
from typing import TYPE_CHECKING

from .text import (
    condition_label,
    display_width,
    natural_key,
    response_label,
    server_title,
    shorten,
)

if TYPE_CHECKING:
    from .model import Flow, Server, Upstream

MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, 'Liberation Mono', monospace"
SANS = "system-ui, -apple-system, 'Segoe UI', sans-serif"

FONT_SIZE = 12
CELL = 7.3  # width of one monospace character at FONT_SIZE, rounded up
ROW = 26
HEAD = 32  # card header
FOOT = 6  # space under the last row of a card
PAD = 12  # card padding left and right
COLUMN_GAP = 18
CARD_GAP = 14
MARGIN = 24
HEADING = 26  # the "Upstreams" heading above the upstream cards
CHIP_PAD = 9
MIN_CHANNEL = 180  # space between the two columns, where the curves run
MAX_CHANNEL = 340

# Colors by role: (light, dark). The light value is written as an attribute, so
# the file is readable everywhere; the dark values live in a media query.
INK = {
    "surface": ("#ffffff", "#191919"),
    "card": ("#f9f9f9", "#0b0b0b"),
    "border": ("#e2e2e2", "#333333"),
    "hair": ("#e7e7e7", "#303030"),
    "ink": ("#191919", "#efefef"),
    "ink2": ("#666666", "#9c9c9c"),
}
# One color per upstream machine, in this fixed order; machines beyond the
# palette share the neutral color instead of repeating a hue.
SERIES = [
    ("#257de0", "#338ced"),
    ("#f47230", "#e76624"),
    ("#00b894", "#00a888"),
    ("#f2a600", "#d28e05"),
    ("#ee7fac", "#e24d8b"),
    ("#008a17", "#0aac23"),
    ("#6a4ce2", "#9887ef"),
    ("#ec4647", "#eb6263"),
]
NEUTRAL = ("#8a8a8a", "#7a7a7a")

_INVALID_XML = re.compile(r"[^\x20-퟿-�\U00010000-\U0010FFFF]")


def _xml(text: str) -> str:
    return escape(_INVALID_XML.sub("", text), quote=True)


def _num(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _text_width(text: str) -> float:
    return display_width(text) * CELL


@dataclass
class _Row:
    """One request: a line of a server card."""

    type: str
    host: str
    any_host: bool
    cond: str
    chip: str  # what Caddy answers with; empty when the request is proxied
    upstreams: list[Upstream]
    starts_group: bool  # first row of its host
    y: float = 0  # vertical center


@dataclass
class _Panel:
    """A card: a Caddy server on the left, a machine on the right."""

    title: str
    rows: list[_Row] = field(default_factory=list)
    upstreams: list[Upstream] = field(default_factory=list)
    color: int = -1  # index into SERIES, -1 for neutral
    y: float = 0

    @property
    def compact(self) -> bool:
        """A machine with a single upstream: its address already names the machine."""
        return not self.rows and len(self.upstreams) == 1

    @property
    def height(self) -> float:
        if self.compact:
            return ROW + FOOT
        return HEAD + (len(self.rows) or len(self.upstreams)) * ROW + FOOT

    def row_y(self, index: int) -> float:
        if self.compact:
            return self.y + self.height / 2
        return self.y + HEAD + index * ROW + ROW / 2


def _row(flow: Flow, previous: Flow | None) -> _Row:
    same_host = (
        previous is not None
        and (previous.layer4, previous.type, previous.hosts)
        == (flow.layer4, flow.type, flow.hosts)
    )  # fmt: skip
    return _Row(
        type="" if same_host else flow.type,
        host=""
        if same_host
        else shorten(", ".join(flow.hosts) or ("any" if flow.layer4 else "any host"), 56),
        any_host=not flow.hosts,
        cond=condition_label(flow, 60),
        chip="" if flow.is_proxy else shorten(response_label(flow), 44),
        upstreams=flow.upstreams,
        starts_group=not same_host,
    )


def _server_panels(servers: list[Server]) -> list[_Panel]:
    panels = []
    for server in servers:
        if not server.flows:
            continue
        panel = _Panel(shorten(server_title(server), 70))
        previous: Flow | None = None
        for flow in server.flows:
            panel.rows.append(_row(flow, previous))
            previous = flow
        panels.append(panel)
    return panels


def _stack(panels: list[_Panel], top: float) -> float:
    """Place cards under each other from ``top``; returns the bottom edge."""
    y = top
    for panel in panels:
        panel.y = y
        for index, row in enumerate(panel.rows):
            row.y = panel.row_y(index)
        y += panel.height + CARD_GAP
    return y - CARD_GAP if panels else top


def _machine_panels(servers: list[_Panel]) -> list[_Panel]:
    """One card per machine, ordered to follow the requests that reach it.

    A card, and each upstream in it, goes to the average height of the rows
    that link to it. This keeps the curves short and mostly untangled.
    """
    sources: dict[Upstream, list[float]] = {}
    for panel in servers:
        for row in panel.rows:
            for upstream in row.upstreams:
                sources.setdefault(upstream, []).append(row.y)
    center = {upstream: sum(ys) / len(ys) for upstream, ys in sources.items()}

    machines: dict[str, list[Upstream]] = {}
    for upstream in sources:
        machines.setdefault(upstream.group, []).append(upstream)

    def machine_center(name: str) -> float:
        ys = [y for upstream in machines[name] for y in sources[upstream]]
        return sum(ys) / len(ys)

    panels = []
    for name in sorted(machines, key=lambda n: (machine_center(n), natural_key(n))):
        upstreams = sorted(machines[name], key=lambda u: (center[u], natural_key(u.label)))
        color = len(panels) if len(panels) < len(SERIES) else -1
        panels.append(_Panel(shorten(name, 48), upstreams=upstreams, color=color))
    return panels


class _Canvas:
    """Collects SVG elements."""

    def __init__(self) -> None:
        self.parts: list[str] = []

    def add(self, markup: str) -> None:
        self.parts.append(markup)

    def text(
        self,
        x: float,
        y: float,
        text: str,
        role: str = "ink",
        *,
        bold: bool = False,
        sans: bool = False,
        anchor: str = "",
    ) -> None:
        attrs = f'x="{_num(x)}" y="{_num(y)}" class="{role}" fill="{INK[role][0]}"'
        if bold:
            attrs += ' font-weight="600"'
        if sans:
            attrs += f' font-family="{SANS}"'
        if anchor:
            attrs += f' text-anchor="{anchor}"'
        self.add(f"<text {attrs}>{_xml(text)}</text>")

    def card(self, x: float, y: float, width: float, height: float) -> None:
        self.add(
            f'<rect x="{_num(x)}" y="{_num(y)}" width="{_num(width)}" height="{_num(height)}" '
            f'rx="8" class="card" fill="{INK["card"][0]}" stroke="{INK["border"][0]}"/>'
        )

    def rule(self, x1: float, x2: float, y: float) -> None:
        self.add(
            f'<line x1="{_num(x1)}" y1="{_num(y)}" x2="{_num(x2)}" y2="{_num(y)}" '
            f'class="hair" stroke="{INK["hair"][0]}"/>'
        )


def _series(color: int) -> tuple[str, str]:
    """Class name and light color of a series."""
    return (f"s{color + 1}", SERIES[color][0]) if color >= 0 else ("s0", NEUTRAL[0])


def _style() -> str:
    dark = [f".{role}{{fill:{colors[1]}}}" for role, colors in INK.items() if role != "border"]
    dark += [
        f".card{{fill:{INK['card'][1]};stroke:{INK['border'][1]}}}",
        f".hair{{stroke:{INK['hair'][1]}}}",
        f".chip{{fill:none;stroke:{INK['ink2'][1]}}}",
        f".ring{{stroke:{INK['surface'][1]}}}",
        f".from{{fill:{INK['ink2'][1]}}}",
    ]
    for index, colors in enumerate([NEUTRAL, *SERIES]):
        dark.append(f".link.s{index}{{stroke:{colors[1]}}}")
        dark.append(f".mark.s{index}{{fill:{colors[1]}}}")
    return (
        "<style>"
        ".link{fill:none;stroke-width:2;stroke-linecap:round}"
        ".link:hover{stroke-width:4}"
        "@media (prefers-color-scheme: dark){" + "".join(dark) + "}"
        "</style>"
    )


def _empty(title: str) -> str:
    message = "No reverse proxy or layer4 routes found in this configuration."
    width = _text_width(message) + 2 * MARGIN
    canvas = _Canvas()
    canvas.text(MARGIN, MARGIN + 16, message, "ink2")
    return _document(title, width, 2 * MARGIN + 20, canvas)


def _document(title: str, width: float, height: float, canvas: _Canvas) -> str:
    size = (
        f'width="{_num(width)}" height="{_num(height)}" viewBox="0 0 {_num(width)} {_num(height)}"'
    )
    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" {size} role="img" '
            f'font-family="{MONO}" font-size="{FONT_SIZE}">',
            f"<title>{_xml(title)}</title>",
            _style(),
            f'<rect width="100%" height="100%" class="surface" fill="{INK["surface"][0]}"/>',
            *canvas.parts,
            "</svg>",
            "",
        ]
    )


def svg(servers: list[Server], title: str = "Caddy routing") -> str:
    """The diagram as an SVG document."""
    left = _server_panels(servers)
    if not left:
        return _empty(title)
    rows = [row for panel in left for row in panel.rows]

    # Column widths are shared by all server cards, so their columns line up.
    type_w = max(_text_width(r.type) for r in rows)
    host_w = max(_text_width(r.host) for r in rows)
    cond_w = max(_text_width(r.cond) for r in rows)
    chip_w = max((_text_width(r.chip) + 2 * CHIP_PAD for r in rows if r.chip), default=0)
    inner = type_w + COLUMN_GAP + host_w
    inner += COLUMN_GAP + cond_w if cond_w else 0
    inner += COLUMN_GAP + chip_w if chip_w else 0
    left_w = max(inner, *(_text_width(p.title) for p in left)) + 2 * PAD

    left_h = _stack(left, 0)
    right = _machine_panels(left)
    right_h = HEADING + _stack(right, 0) if right else 0  # with the heading above the cards

    # Center the shorter column against the taller one.
    tallest = max(left_h, right_h)
    _stack(left, MARGIN + (tallest - left_h) / 2)
    _stack(right, MARGIN + (tallest - right_h) / 2 + HEADING)

    labels = [u.label for p in right for u in p.upstreams]
    right_w = max(
        (*(_text_width(shorten(label, 48)) for label in labels),
         *(_text_width(p.title) + 16 for p in right if not p.compact)),
        default=0,
    ) + 2 * PAD  # fmt: skip
    channel = min(MAX_CHANNEL, max(MIN_CHANNEL, 0.4 * tallest))
    left_x = MARGIN
    left_edge = left_x + left_w
    right_x = left_edge + channel
    width = (right_x + right_w if right else left_edge) + MARGIN
    height = tallest + 2 * MARGIN

    canvas = _Canvas()
    if right:
        heading_y = right[0].y - HEADING + 12
        canvas.text(right_x, heading_y, "Upstreams", "ink2", bold=True, sans=True)

    # Where each upstream sits, and in which color.
    target: dict[Upstream, tuple[float, int]] = {}
    for panel in right:
        for index, upstream in enumerate(panel.upstreams):
            target[upstream] = (panel.row_y(index), panel.color)

    # Curves first, so the cards and dots are drawn over their ends.
    bend = channel / 2
    for panel in left:
        for row in panel.rows:
            for upstream in row.upstreams:
                y2, color = target[upstream]
                name, light = _series(color)
                path = (
                    f"M{_num(left_edge)} {_num(row.y)} "
                    f"C{_num(left_edge + bend)} {_num(row.y)} "
                    f"{_num(right_x - bend)} {_num(y2)} {_num(right_x)} {_num(y2)}"
                )
                canvas.add(f'<path d="{path}" class="link {name}" fill="none" stroke="{light}"/>')

    type_x = left_x + PAD
    host_x = type_x + type_w + COLUMN_GAP
    cond_x = host_x + host_w + COLUMN_GAP
    for panel in left:
        canvas.card(left_x, panel.y, left_w, panel.height)
        canvas.text(type_x, panel.y + 21, panel.title, bold=True, sans=True)
        canvas.rule(left_x, left_edge, panel.y + HEAD)
        for index, row in enumerate(panel.rows):
            baseline = row.y + 4
            if row.starts_group and index:
                canvas.rule(left_x, left_edge, row.y - ROW / 2)
            canvas.text(type_x, baseline, row.type, "ink2")
            canvas.text(host_x, baseline, row.host, "ink2" if row.any_host else "ink")
            canvas.text(cond_x, baseline, row.cond, "ink2")
            if row.chip:
                chip = _text_width(row.chip) + 2 * CHIP_PAD
                x = left_edge - PAD - chip
                canvas.add(
                    f'<rect x="{_num(x)}" y="{_num(row.y - 10)}" width="{_num(chip)}" height="20" '
                    f'rx="10" class="chip" fill="none" stroke="{INK["ink2"][0]}" '
                    'stroke-dasharray="4 3"/>'
                )
                canvas.text(x + chip / 2, baseline, row.chip, "ink2", anchor="middle")
            elif row.upstreams:
                canvas.add(
                    f'<circle cx="{_num(left_edge)}" cy="{_num(row.y)}" r="4" class="from ring" '
                    f'fill="{INK["ink2"][0]}" stroke="{INK["surface"][0]}" stroke-width="2"/>'
                )

    for panel in right:
        name, light = _series(panel.color)
        canvas.card(right_x, panel.y, right_w, panel.height)
        if not panel.compact:
            canvas.add(
                f'<rect x="{_num(right_x + PAD)}" y="{_num(panel.y + 12)}" width="10" height="10" '
                f'rx="2" class="mark {name}" fill="{light}"/>'
            )
            canvas.text(right_x + PAD + 16, panel.y + 21, panel.title, bold=True, sans=True)
            canvas.rule(right_x, right_x + right_w, panel.y + HEAD)
        for index, upstream in enumerate(panel.upstreams):
            y = panel.row_y(index)
            canvas.text(right_x + PAD, y + 4, shorten(upstream.label, 48))
            canvas.add(
                f'<circle cx="{_num(right_x)}" cy="{_num(y)}" r="4" class="mark ring {name}" '
                f'fill="{light}" stroke="{INK["surface"][0]}" stroke-width="2"/>'
            )

    return _document(title, width, height, canvas)
