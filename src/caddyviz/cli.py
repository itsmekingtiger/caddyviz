"""Command line interface: Caddy JSON config in, markdown out."""

from __future__ import annotations

import argparse
import json
import os
import sys

from .parse import parse_config
from .render import render
from .svg import svg


def _version() -> str:
    from . import __version__

    return __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="caddyviz",
        description=(
            "Visualize Caddy's reverse proxy and caddy-l4 configuration "
            "as markdown tables and a mermaid diagram."
        ),
        epilog="example: curl -s localhost:2019/config/ | caddyviz > out.md",
    )
    parser.add_argument(
        "config",
        nargs="?",
        default="-",
        help="Caddy JSON config file, or - for stdin (default)",
    )
    parser.add_argument("-o", "--output", help="write to this file instead of stdout")
    parser.add_argument("--title", default="Caddy routing", help="document title")
    parser.add_argument(
        "--svg",
        metavar="FILE",
        help=(
            "also draw the diagram as an SVG file and link it from the markdown "
            "in place of the mermaid diagram; with - print only the SVG to stdout"
        ),
    )
    parser.add_argument(
        "--proxy-only",
        action="store_true",
        help="show only proxied requests, not responses Caddy sends itself",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {_version()}")
    return parser


def _fail(message: str) -> int:
    print(f"caddyviz: {message}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.config == "-":
        if sys.stdin.isatty():
            return _fail(
                "no input. Pipe a config in or pass a file, e.g. "
                "`curl -s localhost:2019/config/ | caddyviz`"
            )
        text = sys.stdin.read()
    else:
        try:
            with open(args.config, encoding="utf-8") as file:
                text = file.read()
        except OSError as error:
            return _fail(f"cannot read {args.config}: {error.strerror}")

    if not text.strip():
        return _fail("the input is empty. Is the Caddy admin API reachable?")
    try:
        config = json.loads(text)
    except json.JSONDecodeError as error:
        return _fail(
            f"the input is not JSON ({error}). "
            "A Caddyfile must be converted first: `caddy adapt --config Caddyfile | caddyviz`"
        )
    if config is not None and not isinstance(config, dict):
        return _fail("the input is JSON but not a Caddy config object")

    servers = parse_config(config)
    if args.proxy_only:
        for server in servers:
            server.flows = [flow for flow in server.flows if flow.is_proxy]
    image = None
    if args.svg == "-":
        sys.stdout.write(svg(servers, title=args.title))
        return 0
    if args.svg:
        try:
            with open(args.svg, "w", encoding="utf-8") as file:
                file.write(svg(servers, title=args.title))
        except OSError as error:
            return _fail(f"cannot write {args.svg}: {error.strerror}")
        # The link must work from where the markdown file is.
        base = os.path.dirname(os.path.abspath(args.output)) if args.output else os.getcwd()
        image = os.path.relpath(os.path.abspath(args.svg), base).replace(os.sep, "/")
    document = render(servers, title=args.title, image=image)

    if args.output:
        try:
            with open(args.output, "w", encoding="utf-8") as file:
                file.write(document)
        except OSError as error:
            return _fail(f"cannot write {args.output}: {error.strerror}")
    else:
        sys.stdout.write(document)
    return 0
