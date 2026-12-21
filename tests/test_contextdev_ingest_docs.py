"""Run the URL ingest reference's optional reader against offline HTTP fixtures."""

from __future__ import annotations

import http.client
import io
import json
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest

from obsidian_wiki.cli import build_parser


REFERENCE = Path(__file__).resolve().parents[1] / "skills/wiki-ingest/references/url-sources.md"
REFERENCE_TEXT = REFERENCE.read_text(encoding="utf-8")
ROUTE = "## Optional route: read with Context.dev\n"
PREFLIGHT = "## Step U0.5: Clean Extraction Preflight\n"
SECTION = REFERENCE_TEXT.split(ROUTE, 1)[1].split(PREFLIGHT, 1)[0]
COMMAND = SECTION.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
PUBLIC_URL = "https://example.com/"
URL = PUBLIC_URL + "#section?local-note"
MARKDOWN = "# Example Domain\n\nFixture content with Unicode: café.\n"


def run_sources(*args):
    parsed = build_parser().parse_args(["sources", *args])
    return parsed.func(parsed)


def test_explicit_route_precedes_default_and_cleans_up_on_exit():
    assert REFERENCE_TEXT.index(ROUTE) < REFERENCE_TEXT.index(PREFLIGHT)
    assert "skip Steps U0.5 and U1" in SECTION
    assert "ask before using the normal fetch path" in SECTION
    assert "duplicate detection" in SECTION and "canceled or abandoned ingest" in SECTION
    assert "After the `contextdev` save attempt, delete its temporary Markdown file." in REFERENCE_TEXT
    assert "Delete the `contextdev` temporary file when the comparison finishes" in REFERENCE_TEXT


@pytest.fixture
def run_recipe(monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    conn = Mock()
    connect = Mock(return_value=conn)
    monkeypatch.setattr(http.client, "HTTPSConnection", connect)

    def run(status=200, payload=None, url=URL):
        conn.getresponse.return_value = Mock(status=status, read=io.BytesIO(payload or b"").read)
        monkeypatch.setattr(sys, "argv", ["-", url])
        exec(compile(COMMAND, str(REFERENCE), "exec"), {})

    return run, connect, conn


def test_explicit_read_saves_markdown_and_records_its_provider(run_recipe, tmp_path, capsys):
    run, connect, conn = run_recipe
    run(payload=json.dumps({"markdown": {"success": True, "data": MARKDOWN}}).encode())
    connect.assert_called_once_with("api.context.dev", timeout=30)
    method, path, body, headers = conn.request.call_args.args
    assert (method, path) == ("POST", "/v1/web/scrape")
    assert json.loads(body) == {"url": PUBLIC_URL, "formats": {"markdown": True}}
    assert headers == {"Content-Type": "application/json"}
    conn.close.assert_called_once()
    fetched = Path(capsys.readouterr().out.strip())
    assert fetched.read_bytes() == MARKDOWN.encode()

    page = tmp_path / "misc/example.md"
    page.parent.mkdir()
    page.write_text("---\ntitle: Example\nsources: []\n---\n\nExample summary.\n", encoding="utf-8")
    assert run_sources("save", URL, str(fetched), "--pages", "misc/example.md", "--with",
                       "contextdev", "--vault", str(tmp_path), "--json") == 0
    saved = json.loads(capsys.readouterr().out)
    assert saved["url"] == URL
    assert (tmp_path / saved["snapshot"]).read_text(encoding="utf-8").endswith(MARKDOWN)
    assert "snapshots:" in page.read_text(encoding="utf-8")
    assert run_sources("urls", "--vault", str(tmp_path), "--json") == 0
    [entry] = json.loads(capsys.readouterr().out)
    assert entry["fetched_with"] == "contextdev" and entry["url"] == URL


def test_failed_temp_write_removes_incomplete_file(run_recipe, tmp_path, monkeypatch):
    run, _, _ = run_recipe
    create_temp = tempfile.NamedTemporaryFile

    @contextmanager
    def unwritable_temp(*args, **kwargs):
        with create_temp(*args, **kwargs) as output:
            output.write = Mock(side_effect=OSError("fixture disk failure"))
            yield output

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", unwritable_temp)
    with pytest.raises(SystemExit, match="Could not save"):
        run(payload=json.dumps({"markdown": {"success": True, "data": MARKDOWN}}).encode())
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("status,payload", [
    (302, b""), (429, b""), (200, b"not JSON"), (200, b"{}"),
    (200, b'{"markdown":{"success":false,"data":"do not save"}}'),
    (200, b'{"markdown":{"success":true,"data":"  "}}'),
])
def test_failed_or_unusable_response_writes_no_file(run_recipe, tmp_path, status, payload):
    run, _, conn = run_recipe
    with pytest.raises(SystemExit):
        run(status=status, payload=payload)
    conn.request.assert_called_once()
    conn.close.assert_called_once()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("url", [
    "file:///notes.md", "https://user:password@example.com/", "http://127.0.0.1/",
    "https://wiki.internal/", "https://localhost/",
    "https://example.com/?signature=fixture#section", "https://example.com/?",
])
def test_nonpublic_credentialed_or_query_url_does_not_connect(run_recipe, url):
    run, connect, _ = run_recipe
    with pytest.raises(SystemExit):
        run(url=url)
    connect.assert_not_called()
