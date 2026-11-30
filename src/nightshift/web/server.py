"""`nightshift serve`: a read-only local viewer for campaign reports.

Standard library only. It lists every report.json under the runs directory (including
paired-evaluation runs) plus the bundled synthetic samples, and serves the static
viewer beside them. Run IDs are looked up in an index built from disk, never joined
onto a path, so a URL cannot reach files outside the runs directory. Report contents
are untrusted text; the viewer renders them without HTML and the CSP forbids inline code.
"""

from __future__ import annotations

import json
import mimetypes
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

WEB_ROOT = Path(__file__).resolve().parent
SAMPLES = WEB_ROOT / "samples"
MAX_REPORTS = 500
SKIP_DIRS = {"_src", "_tasks", "harnesses", "findings", "investigations", "__pycache__"}
STATIC_SUFFIXES = {".html", ".js", ".css", ".svg", ".woff2", ".json", ".txt", ".png", ".ico"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("text/javascript", ".js")


def summarize(report: dict, *, run_id: str, mtime: float, source: str) -> dict:
    """The run-list row the viewer needs, shared with the static sample index."""
    library = report.get("library") or {}
    stats = report.get("stats") or {}
    return {
        "id": run_id,
        "run_id": report.get("run_id", run_id),
        "source": source,
        "library": {"name": library.get("name"), "version": library.get("version")},
        "mode": report.get("mode"),
        "synthetic": bool(report.get("synthetic")),
        "status_counts": report.get("status_counts") or {},
        "findings": len(report.get("findings") or []),
        "cost_usd": stats.get("cost_usd"),
        "stopped_reason": report.get("stopped_reason"),
        "mtime": mtime,
    }


def _report_paths(runs_dir: Path) -> list[Path]:
    if not runs_dir.is_dir():
        return []
    found = []
    stack = [(runs_dir, 0)]
    while stack and len(found) < MAX_REPORTS:
        directory, depth = stack.pop()
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir() and depth < 4 and entry.name not in SKIP_DIRS:
                stack.append((entry, depth + 1))
            elif entry.name == "report.json" and entry.is_file():
                found.append(entry)
    return found


class RunIndex:
    def __init__(self, runs_dir: Path, include_samples: bool = True):
        self.runs_dir = runs_dir.resolve()
        self.include_samples = include_samples
        self._paths: dict[str, Path] = {}
        self._lock = threading.Lock()

    def scan(self) -> list[dict]:
        rows, paths = [], {}
        for path in _report_paths(self.runs_dir):
            run_id = path.parent.relative_to(self.runs_dir).as_posix()
            row = self._row(path, run_id, "run")
            if row:
                rows.append(row)
                paths[run_id] = path
        rows.sort(key=lambda r: r["mtime"], reverse=True)
        if self.include_samples:
            samples = []
            for path in sorted(SAMPLES.glob("*.json")):
                if path.name == "index.json":
                    continue
                run_id = f"sample/{path.stem}"
                row = self._row(path, run_id, "sample")
                if row:
                    samples.append(row)
                    paths[run_id] = path
            rows.extend(samples)
        with self._lock:
            self._paths = paths
        return rows

    @staticmethod
    def _row(path: Path, run_id: str, source: str) -> dict | None:
        try:
            report = json.loads(path.read_text())
            if not isinstance(report, dict):
                return None
            return summarize(report, run_id=run_id, mtime=path.stat().st_mtime, source=source)
        except (OSError, ValueError):
            return None

    def path_for(self, run_id: str) -> Path | None:
        with self._lock:
            path = self._paths.get(run_id)
        if path is None:
            self.scan()
            with self._lock:
                path = self._paths.get(run_id)
        return path


def make_handler(index: RunIndex, allowed_hosts: set[str]):
    class Handler(BaseHTTPRequestHandler):
        server_version = "nightshift-viewer"
        sys_version = ""

        def log_message(self, format, *args):  # noqa: A002 - signature fixed by the base class
            pass

        def _send(self, status: HTTPStatus, body: bytes, content_type: str, *, cache: bool = False):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, payload, status: HTTPStatus = HTTPStatus.OK):
            self._send(status, json.dumps(payload).encode(), "application/json; charset=utf-8")

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            host = (self.headers.get("Host") or "").lower()
            if host not in allowed_hosts:
                self._json({"error": "unexpected Host header"}, HTTPStatus.FORBIDDEN)
                return
            path = unquote(urlsplit(self.path).path)
            if path == "/api/runs":
                self._json({"runs": index.scan(), "live": True})
                return
            if path.startswith("/api/runs/"):
                report_path = index.path_for(path[len("/api/runs/"):])
                if report_path is None:
                    self._json({"error": "no such run"}, HTTPStatus.NOT_FOUND)
                    return
                try:
                    body = report_path.read_bytes()
                    json.loads(body)
                except (OSError, ValueError):
                    self._json({"error": "report is missing or not valid JSON yet"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                self._send(HTTPStatus.OK, body, "application/json; charset=utf-8")
                return
            self._static(path)

        def _static(self, path: str):
            relative = "index.html" if path in ("", "/") else path.lstrip("/")
            target = (WEB_ROOT / relative).resolve()
            if (not target.is_relative_to(WEB_ROOT) or target.suffix not in STATIC_SUFFIXES
                    or "__pycache__" in target.parts or not target.is_file()):
                self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain; charset=utf-8")
                return
            content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if content_type.startswith("text/") or content_type in ("application/json", "image/svg+xml"):
                content_type += "; charset=utf-8"
            self._send(HTTPStatus.OK, target.read_bytes(), content_type, cache=target.suffix == ".woff2")

    return Handler


def build_server(runs_dir: Path, host: str = "127.0.0.1", port: int = 8765,
                 include_samples: bool = True) -> ThreadingHTTPServer:
    index = RunIndex(runs_dir, include_samples)
    server = ThreadingHTTPServer((host, port), None)  # handler set below once the port is known
    actual_port = server.server_address[1]
    names = {host, "localhost", "127.0.0.1", "[::1]"} if host in ("127.0.0.1", "localhost", "::1") else {host}
    allowed = {f"{name}:{actual_port}" for name in names}
    server.RequestHandlerClass = make_handler(index, allowed)
    return server


def serve(runs_dir: Path, *, host: str = "127.0.0.1", port: int = 8765, include_samples: bool = True,
          open_browser: bool = True) -> None:
    server = build_server(runs_dir, host, port, include_samples)
    url = f"http://{host}:{server.server_address[1]}/"
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("warning: the viewer is reachable from other machines; reports may contain source code and logs.")
    print(f"Nightshift viewer: {url}  (runs from {runs_dir.resolve()}; Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.3, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
