import io
from pathlib import Path

import pytest

from caddyviz.cli import main

EXAMPLE = Path(__file__).parent / "data" / "example.json"


def test_reads_a_file_and_writes_stdout(capsys):
    assert main([str(EXAMPLE)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# Caddy routing\n")
    assert "```mermaid" in out


def test_reads_stdin(capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(EXAMPLE.read_text()))
    assert main([]) == 0
    assert "## Upstreams" in capsys.readouterr().out


def test_output_file_and_title(tmp_path, capsys):
    target = tmp_path / "out.md"
    assert main([str(EXAMPLE), "-o", str(target), "--title", "Edge proxy"]) == 0
    assert capsys.readouterr().out == ""
    assert target.read_text().startswith("# Edge proxy\n")


def test_proxy_only_hides_responses(capsys):
    main([str(EXAMPLE)])
    assert "respond 403" in capsys.readouterr().out
    main([str(EXAMPLE), "--proxy-only"])
    out = capsys.readouterr().out
    assert "respond 403" not in out
    assert "abort" not in out
    assert "reverse proxy" in out


def test_null_config_from_an_unconfigured_caddy(capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("null\n"))
    assert main([]) == 0
    assert "No reverse proxy or layer4 routes found" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "the input is empty"),
        ("example.com {\n  reverse_proxy localhost:9000\n}\n", "caddy adapt"),
        ("[1, 2]", "not a Caddy config object"),
    ],
)
def test_bad_input(text, message, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    assert main([]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert message in captured.err


def test_missing_file(capsys):
    assert main(["/nonexistent/caddy.json"]) == 1
    assert "cannot read /nonexistent/caddy.json" in capsys.readouterr().err


def test_svg_file_is_linked_from_the_markdown(tmp_path, capsys):
    target = tmp_path / "docs" / "out.md"
    picture = tmp_path / "docs" / "img" / "routing diagram.svg"
    picture.parent.mkdir(parents=True)
    assert main([str(EXAMPLE), "-o", str(target), "--svg", str(picture), "--title", "Edge"]) == 0
    assert capsys.readouterr().out == ""
    assert picture.read_text().startswith('<svg xmlns="http://www.w3.org/2000/svg"')
    assert "<title>Edge</title>" in picture.read_text()
    document = target.read_text()
    assert "![Routing diagram](<img/routing diagram.svg>)" in document
    assert "```mermaid" not in document
    assert "## Routes" in document


def test_svg_path_is_relative_to_the_working_directory_without_output(
    tmp_path, capsys, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert main([str(EXAMPLE), "--svg", "diagram.svg"]) == 0
    assert "![Routing diagram](diagram.svg)" in capsys.readouterr().out
    assert (tmp_path / "diagram.svg").exists()


def test_svg_only_to_stdout(capsys):
    assert main([str(EXAMPLE), "--svg", "-", "--proxy-only"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("<svg ")
    assert out.rstrip().endswith("</svg>")
    assert "respond 403" not in out


def test_svg_file_that_cannot_be_written(capsys):
    assert main([str(EXAMPLE), "--svg", "/nonexistent/dir/out.svg"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "cannot write /nonexistent/dir/out.svg" in captured.err
