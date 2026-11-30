"""The local report viewer server: listing, isolation and headers."""

import http.client
import json
import threading
from pathlib import Path

import pytest

from nightshift.report import Report
from nightshift.web.server import build_server

SAMPLE = Path(__file__).parents[1] / "samples" / "report.json"


@pytest.fixture
def served(tmp_path):
    runs = tmp_path / "runs"
    report = json.loads(SAMPLE.read_text())
    for relative in ("2026-11-30-000000-abc-core-lib", "evaluation/2026/core/2026-11-30-000001-def-core-lib"):
        (runs / relative).mkdir(parents=True)
        (runs / relative / "report.json").write_text(json.dumps({**report, "run_id": relative.rsplit("/", 1)[-1]}))
    (runs / "_src" / "cached").mkdir(parents=True)
    (runs / "_src" / "cached" / "report.json").write_text(json.dumps(report))
    (runs / "broken").mkdir()
    (runs / "broken" / "report.json").write_text("{not json")
    servers = []

    def start(include_samples=True):
        server = build_server(runs, port=0, include_samples=include_samples)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server.server_address[1]

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def get(port, path, host=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request("GET", path, headers={"Host": host or f"127.0.0.1:{port}"})
    response = connection.getresponse()
    return response.status, dict(response.getheaders()), response.read()


def test_lists_runs_including_nested_evaluations_but_not_caches_or_broken_files(served):
    port = served()
    status, headers, body = get(port, "/api/runs")
    assert status == 200 and "default-src 'none'" in headers["Content-Security-Policy"]
    ids = [r["id"] for r in json.loads(body)["runs"]]
    assert "2026-11-30-000000-abc-core-lib" in ids
    assert "evaluation/2026/core/2026-11-30-000001-def-core-lib" in ids
    assert not any(i.startswith("_src") or i == "broken" for i in ids)
    assert any(i.startswith("sample/") for i in ids)


def test_serves_a_report_by_index_id_and_it_round_trips(served):
    port = served()
    status, _, body = get(port, "/api/runs/evaluation/2026/core/2026-11-30-000001-def-core-lib")
    assert status == 200
    assert Report.from_dict(json.loads(body)).run_id == "2026-11-30-000001-def-core-lib"


def test_cannot_escape_the_runs_or_web_directories(served):
    port = served()
    for path in ("/api/runs/../../etc/passwd", "/api/runs/%2e%2e/%2e%2e/etc/passwd", "/../../pyproject.toml",
                 "/server.py", "/__init__.py", "/samples/../server.py"):
        status, _, _ = get(port, path)
        assert status == 404, path


def test_rejects_unexpected_host_headers(served):
    port = served()
    status, _, _ = get(port, "/api/runs", host=f"attacker.example:{port}")
    assert status == 403


def test_static_viewer_and_samples_toggle(served):
    port = served(include_samples=False)
    status, headers, body = get(port, "/")
    assert status == 200 and b'id="app"' in body and headers["Content-Type"].startswith("text/html")
    status, headers, _ = get(port, "/render.js")
    assert status == 200 and headers["Content-Type"].startswith("text/javascript")
    ids = [r["id"] for r in json.loads(get(port, "/api/runs")[2])["runs"]]
    assert not any(i.startswith("sample/") for i in ids)
