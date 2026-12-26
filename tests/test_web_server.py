"""The localhost server: access rules, commands and the event stream."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from elevator_sim.config import SimulationConfig
from elevator_sim.web.server import make_engine, make_server

TOKEN = "test-token"


@pytest.fixture
def base():
    engine = make_engine(SimulationConfig.load())
    server = make_server(engine, TOKEN)
    engine.start()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    engine.stop()
    server.shutdown()
    server.server_close()


def call(url: str, body: object = None, token: str = TOKEN, headers: dict | None = None):
    data = None if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers={"X-Token": token, **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers


def test_page_is_served_with_a_strict_policy(base):
    status, body, headers = call(base + "/", token="")
    assert status == 200 and b"<canvas" in body
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert call(base + "/static/vendor/three.module.min.js", token="")[0] == 200


@pytest.mark.parametrize("path", ["/static/../server.py", "/static/%2e%2e/server.py", "/server.py"])
def test_only_listed_files_are_served(base, path):
    assert call(base + path)[0] == 404


def test_api_needs_the_token_the_own_host_and_origin(base):
    assert call(base + "/api/sim", {"op": "pause"}, token="wrong")[0] == 401
    assert call(base + "/api/events", token="")[0] == 401
    assert call(base + "/api/sim", {"op": "pause"}, headers={"Origin": "http://evil.example"})[0] == 403
    assert call(base + "/api/sim", {"op": "pause"}, headers={"Host": "evil.example"})[0] == 403
    assert call(base + "/api/sim", {"op": "pause"})[0] == 200


def test_bad_bodies_are_answered(base):
    assert call(base + "/api/sim", b"[1]")[0] == 400
    assert call(base + "/api/sim", {"op": "explode"})[0] == 400
    assert call(base + "/api/sim", b"x" * 1_300_000)[0] == 413
    assert call(base + "/api/nothing", {})[0] == 404


def test_preview_run_stream_and_download(base):
    status, body, _ = call(base + "/api/csv/preview", {"sample": "morning"})
    preview = json.loads(body)
    assert status == 200 and preview["count"] > 0 and len(preview["rows"]) == 10
    stream = urllib.request.urlopen(urllib.request.Request(base + "/api/events",
                                                           headers={"X-Token": TOKEN}), timeout=5)
    assert stream.readline() == b"event: hello\n"
    assert call(base + "/api/sim", {"op": "speed", "value": 40})[0] == 200
    assert call(base + "/api/csv/run", {"id": preview["id"]})[0] == 200
    for line in stream:
        if line == b"event: decision\n":
            break
    stream.close()
    status, output, _ = call(base + "/api/output.csv")
    assert status == 200 and output.startswith(b"request_id,time_s,src,dst,elevator_id,event,floor")


def test_board_actions_over_http_need_the_token_and_a_confirm(base):
    assert call(base + "/api/board", {"op": "way", "way": "shared"}, token="wrong")[0] == 401
    assert call(base + "/api/board", {"op": "way", "way": "shared"})[0] == 200
    assert call(base + "/api/board", {"op": "join_hotspot"})[0] == 400
    assert call(base + "/api/board", {"op": "move_computer", "confirm": False})[0] == 400
    assert call(base + "/api/board", {"op": "explode"})[0] == 400
    assert call(base + "/static/connect.js", token="")[0] == 200
