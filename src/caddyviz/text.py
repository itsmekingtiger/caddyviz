"""Plain-text helpers shared by the diagram renderers."""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .model import Flow, Server

MAX_VALUES = 3
MAX_TEXT = 60
MAX_LABEL = 100

Natural = list[tuple[int, int | str]]


def display_width(text: str) -> int:
    """Width in monospace cells; East Asian wide characters take two."""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def natural_key(text: str) -> Natural:
    """Sort key that orders embedded numbers by value: 10.0.0.5 before 10.0.0.40."""
    return [(0, int(p)) if p.isdigit() else (1, p) for p in re.split(r"(\d+)", text) if p]


def shorten(text: str, limit: int = MAX_TEXT) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def condition_label(flow: Flow, limit: int = MAX_LABEL) -> str:
    """A flow's conditions and badges on one short line, for use in a diagram."""
    parts = [shorten(c.plain(MAX_VALUES)) for c in flow.conds]
    parts += [f"[{shorten(badge)}]" for badge in flow.badges]
    return shorten("; ".join(parts), limit)


def response_label(flow: Flow) -> str:
    """What Caddy answers with when it does not proxy, e.g. ``respond 403: Forbidden``."""
    return flow.action + (f": {shorten(flow.detail, 40)}" if flow.detail else "")


def server_title(server: Server) -> str:
    """A server's name, protocol and listen addresses, e.g. ``srv0 · https :443``."""
    types = "/".join(dict.fromkeys(f.type for f in server.flows if not f.layer4))
    return " ".join(filter(None, [server.name, "·", types or "layer4", *server.listen]))
