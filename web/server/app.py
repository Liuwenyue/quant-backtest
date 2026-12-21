"""Local HTTP adapter. Binds to loopback and only calls web.server.service."""

from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import service

DIST = Path(__file__).resolve().parents[1] / "dist"
HOST = "127.0.0.1"
PORT = int(os.environ.get("WEB_PORT", "8787"))
ALLOWED_ORIGINS = {
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:4173",
    "http://localhost:4173",
    f"http://127.0.0.1:{PORT}",
    f"http://localhost:{PORT}",
}
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json",
    ".woff2": "font/woff2",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _cors(self) -> None:
        origin = self.headers.get("Origin")
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send(self, status: int, body: bytes, content_type: str, filename: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self._cors()
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _read_json(self) -> dict:
        raw_length = self.headers.get("Content-Length", "0") or "0"
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length < 0:
            raise ValueError("invalid Content-Length")
        if length > 20_000:
            raise ValueError("body too large")
        raw = self.rfile.read(length) if length else b"{}"
        data = json.loads(raw.decode("utf-8") or "{}")
        if not isinstance(data, dict):
            raise ValueError("JSON object required")
        return data

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/health":
                self._json(200, {"ok": True, "yahoo": False, "orders": False})
                return
            if path == "/api/workspace":
                self._json(200, service.workspace())
                return
            if path == "/api/bars":
                self._json(200, {"bars": service.bars_payload()})
                return
            if path == "/api/caps":
                query = parse_qs(parsed.query)
                date = (query.get("date") or [""])[0]
                self._json(200, service.cap_day(date))
                return
            if path == "/api/archive":
                self._json(200, {"books": service.archive_index()})
                return
            if path.startswith("/api/archive/"):
                book_id = unquote(path.removeprefix("/api/archive/"))
                self._json(200, service.archive_detail(book_id))
                return
            if path.startswith("/api/"):
                self._json(404, {"error": "not found"})
                return
            self._static(path)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001 — surface engine failures to the UI
            self._json(500, {"error": str(exc)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            body = self._read_json()
            if parsed.path == "/api/run":
                self._json(200, service.run_request(body))
                return
            if parsed.path == "/api/export":
                filename, text, content_type = service.export_report(body)
                self._send(200, text.encode("utf-8"), content_type, filename)
                return
            self._json(404, {"error": "not found"})
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            self._json(500, {"error": str(exc)})

    def _static(self, path: str) -> None:
        if not DIST.exists():
            self._json(404, {"error": "frontend is not built"})
            return
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        root = DIST.resolve()
        target = (root / rel).resolve()
        if os.path.commonpath([str(root), str(target)]) != str(root):
            self._json(404, {"error": "not found"})
            return
        if not target.is_file():
            target = root / "index.html"
        data = target.read_bytes()
        content_type = STATIC_TYPES.get(target.suffix, "application/octet-stream")
        self._send(200, data, content_type)


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Workbench adapter on http://{HOST}:{PORT}")
    print("Reads local CSVs through the engine package. Does not call Yahoo. Does not place orders.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


if __name__ == "__main__":
    main()
