"""Localhost-only HTTP server: static page, Server-Sent Events down, JSON commands up."""

from __future__ import annotations

import json
import logging
import secrets
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

from ..board.session import BoardSession
from ..config import SimulationConfig
from .connect import BoardAccess, ConnectionWizard
from .controller import SimController
from .engine import Engine

log = logging.getLogger(__name__)

STATIC = Path(__file__).with_name("static")
_TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript"}
FILES = {"/": "index.html", **{f"/static/{name}": name for name in (
    "app.css", "app.js", "connect.js", "viewmodel.js", "scene.js", "panels.js", "vendor/three.module.min.js")}}
MAX_BODY = 1_200_000          # a 1 MB CSV plus its JSON escaping
DRAIN_LIMIT = 20_000_000
CSP = ("default-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'none'")
TIMEOUT_S = 10


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    engine: Engine
    token: str


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, *args: object) -> None:  # request logging off (it would show the token path)
        pass

    # ------------------------------------------------------------ plumbing
    def _reply(self, status: int, body: bytes = b"", content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data: object) -> None:
        self._reply(status, json.dumps(data).encode())

    def _security_headers(self) -> None:
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")

    def _local(self) -> bool:
        """Reject foreign ``Host`` (DNS rebinding) and foreign ``Origin``."""
        own = f"127.0.0.1:{self.server.server_address[1]}"
        origin = self.headers.get("Origin")
        return self.headers.get("Host") == own and origin in (None, f"http://{own}")

    def _authorised(self) -> bool:
        return secrets.compare_digest(self.headers.get("X-Token", ""), self.server.token)

    def _discard(self, length: int) -> None:
        while length > 0 and (chunk := self.rfile.read(min(length, 65536))):
            length -= len(chunk)

    def _on_engine(self, fn: Callable):
        return self.server.engine.submit(fn).result(TIMEOUT_S)

    # ------------------------------------------------------------ routes
    def do_GET(self) -> None:  # noqa: N802 - http.server API
        path = self.path.split("?", 1)[0]
        if not self._local():
            self._json(403, {"error": "forbidden"})
        elif path in FILES:
            file = STATIC / FILES[path]
            self._reply(200, file.read_bytes(), _TYPES[file.suffix])
        elif not path.startswith("/api/"):
            self._json(404, {"error": "not found"})
        elif not self._authorised():
            self._json(401, {"error": "missing or wrong token"})
        elif path == "/api/events":
            self._stream()
        elif path == "/api/output.csv":
            self._reply(200, self._on_engine(self.server.engine.controller.output_csv), "text/csv")
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        if not self._local():
            self._json(403, {"error": "forbidden"})
            return
        if not self._authorised():
            self._json(401, {"error": "missing or wrong token"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            self._discard(min(length, DRAIN_LIMIT))       # else the browser sees a reset, not the answer
            self._json(413, {"error": "The request is too large (the limit is 1 MB)."})
            return
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("the body must be a JSON object")
            result = self._post(self.path, body)
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - never drop the connection without an answer
            log.exception("request failed")
            self._json(500, {"error": str(exc)})
        else:
            self._json(404, {"error": "not found"}) if result is None else self._json(200, result)

    def _post(self, path: str, body: dict) -> dict | None:
        controller = self.server.engine.controller
        if path == "/api/sim":
            self._on_engine(lambda: controller.command(str(body["op"]), body.get("value")))
        elif path == "/api/board":
            wizard = self.server.engine.wizard
            self._on_engine(lambda: wizard.command(str(body["op"]), body))
        elif path == "/api/csv/preview":
            if "sample" in body:
                return self._on_engine(lambda: controller.preview_sample(str(body["sample"])))
            return self._on_engine(lambda: controller.preview(str(body["name"]), str(body["text"])))
        elif path == "/api/csv/run":
            self._on_engine(lambda: controller.run(str(body["id"])))
        elif path == "/api/clientlog":
            log.warning("page error: %.500s", str(body.get("message", "")))
        else:
            return None
        return {"ok": True}

    def _stream(self) -> None:
        engine = self.server.engine
        subscriber = engine.subscribe()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self._security_headers()
            self.end_headers()
            while not subscriber.closed:
                items = subscriber.get(1.0)
                chunk = "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in items)
                self.wfile.write((chunk or ": ping\n\n").encode())
                self.wfile.flush()
        except OSError:
            pass                                   # the tab was closed
        finally:
            engine.unsubscribe(subscriber)


def make_server(engine: Engine, token: str, port: int = 0) -> ThreadingHTTPServer:
    """An HTTP server bound to 127.0.0.1 only."""
    server = _Server(("127.0.0.1", port), _Handler)
    server.engine, server.token = engine, token
    return server


def make_engine(cfg: SimulationConfig, algorithm: str | None = None, transport: str | None = None,
                access: BoardAccess | None = None) -> Engine:
    """An engine with its simulation controller and the board connection wizard.

    ``transport == "tcp"`` connects to the configured address at once. ``access`` is how the board and
    this computer's Wi-Fi are reached (the real network by default).
    """
    access = access or BoardAccess.real()
    kind = transport or cfg.remote.transport

    def controller(engine: Engine) -> SimController:
        session = BoardSession(engine.submit, cfg.remote.host, cfg.remote.port, cfg.remote.timeout_s,
                               transport_factory=access.transport_factory)
        sim = SimController(cfg, session, algorithm, kind)
        engine.wizard = ConnectionWizard(session, access, cfg.remote.port,
                                         on_ssid=lambda ssid: setattr(sim, "board_ssid", ssid))
        if kind == "tcp":
            engine.wizard.connect(cfg.remote.host)
        return sim
    return Engine(controller)


def serve(cfg: SimulationConfig, algorithm: str | None = None, transport: str | None = None,
          open_browser: bool = True, announce: Callable[[str], None] = print) -> int:
    """Run the web interface until Ctrl-C."""
    engine = make_engine(cfg, algorithm, transport)
    token = secrets.token_urlsafe(24)
    server = make_server(engine, token)
    url = f"http://127.0.0.1:{server.server_address[1]}/#t={token}"
    engine.start()
    announce(f"Smart elevator web interface: {url}\nPress Ctrl-C to stop.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop()
        engine.controller.session.disconnect()
        server.server_close()
    return 0
