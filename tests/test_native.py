"""The ESP32 firmware logic (host build): contract protocol and Python <-> C++ parity.

The same C++ sources (planner, twin, JSON, protocol) are compiled for the ESP32 and
for this host binary, so equal decisions here prove the board decides like Python.
"""

import json
import socket
import subprocess
import threading
from dataclasses import replace

import pytest

from elevator_sim.contract import ElevatorState, Request
from elevator_sim.dispatch import create_allocator
from elevator_sim.dispatch.remote import (
    ProtocolError,
    RemoteAllocator,
    SubprocessTransport,
    TcpTransport,
    dumps,
    settings_message,
)
from elevator_sim.generator import RequestGenerator, with_preset
from elevator_sim.simulator import Simulation

from .conftest import building, elevator, make_cfg, run_sim

pytestmark = pytest.mark.native


@pytest.fixture
def dev(native_binary):
    t = SubprocessTransport(native_binary)
    yield t
    t.close()


# ------------------------------------------------------------------ protocol
def test_ping_settings_config_request_state(dev, cfg):
    assert dev.request("PING").startswith("PONG SmartElevatorESP32")
    assert dev.request(settings_message(cfg.settings, "mci")) == "OK SETTINGS"
    assert dev.request(dumps(cfg.contract.to_dict())) == "OK CONFIG"
    reply = json.loads(dev.request(dumps(Request(0.0, "R0001", 0, 9).to_dict())))
    assert set(reply) == {"request_id", "elevator_id"} and reply["request_id"] == "R0001"
    assert reply["elevator_id"] in {e.id for e in cfg.elevators}
    dev.send(dumps(ElevatorState(reply["elevator_id"], 0.0, 0, (0, 9), 0, 0.0).to_dict()))   # no reply
    stats = dev.request("STATS")
    assert stats.startswith("STATS requests=1 states=1") and "errors=0" in stats


@pytest.mark.parametrize("line, err", [
    ("{not json", "ERR"),
    ('SETTINGS {"algorithm":"telepathy"}', "ERR unknown algorithm"),
    ('SETTINGS {"warp":1}', "ERR unknown settings key"),
    ('{"request_id":"R1","time_s":0,"src":0,"dst":3}', "ERR not configured"),
    ('{"hello":1}', "ERR"),
])
def test_protocol_errors_before_config(dev, line, err):
    assert dev.request(line).startswith(err)


def _config_reply(dev, doc):
    return dev.request(dumps(doc))


def test_config_validation_on_device(dev):
    assert _config_reply(dev, building()) == "OK CONFIG"
    bad = building()
    bad["building"]["elevators"][0]["color"] = "red"
    assert _config_reply(dev, bad).startswith("ERR")
    bad = building(elevators=[elevator("A"), elevator("A")])
    assert "duplicate" in _config_reply(dev, bad)
    bad = building(elevators=[elevator("A", {"min": 0, "max": 30})])
    assert _config_reply(dev, bad).startswith("ERR")
    bad = building(elevators=[elevator("A", [0, 5], initial_floor=3)])
    assert _config_reply(dev, bad).startswith("ERR")
    bad = building(elevators=[elevator("A", minimum=3.0)])
    assert _config_reply(dev, bad).startswith("ERR")


def test_request_errors_after_config(dev):
    assert _config_reply(dev, building(elevators=[elevator("A", [0, 1, 2])], floors={"min": 0, "max": 5})) \
        == "OK CONFIG"
    assert dev.request(dumps({"request_id": "R1", "time_s": 0, "src": 0, "dst": 4})).startswith("ERR no elevator")
    assert dev.request(dumps({"request_id": "R1", "time_s": 0, "src": 2, "dst": 2})) == "ERR bad Request request_id=R1"
    assert dev.request(dumps({"request_id": "R1", "time_s": 0, "src": 0, "dst": 2, "vip": True})) == \
        "ERR bad Request request_id=R1"
    dev.send(dumps({"elevator_id": "NOPE", "time_s": 0, "floor": 0, "queue": []}))
    assert "errors=4" in dev.request("STATS")


def test_sixteen_car_config_fits_device_buffers(dev):
    doc = building(elevators=[elevator(f"E{i:02d}", list(range(12, 24)), 12) for i in range(16)],
                   floors={"min": 0, "max": 23})
    assert len(dumps(doc)) < 6144   # firmware line buffer (esp32_dispatcher.ino LINE_BUF_SIZE)
    assert _config_reply(dev, doc) == "OK CONFIG"


def test_config_too_many_json_nodes_fails_cleanly(dev):
    doc = building(elevators=[elevator(f"E{i:02d}", list(range(60))) for i in range(16)])
    assert _config_reply(dev, doc) == "ERR too many JSON nodes"
    assert dev.request("PING").startswith("PONG")


def test_passenger_table_overflow_is_answered_not_corrupted(dev):
    """The table holds 128 people; later calls still get a car that serves them (1.x and 2.0 refused them)."""
    cars = [elevator(f"E{i:02d}", persons=200, weight=20000) for i in range(16)]
    assert _config_reply(dev, building(elevators=cars)) == "OK CONFIG"
    replies = [dev.request(dumps({"request_id": f"R{i}", "time_s": 0.0, "src": i % 3, "dst": 5 + i % 14}))
               for i in range(150)]
    answers = [json.loads(r) for r in replies]
    assert [a["request_id"] for a in answers] == [f"R{i}" for i in range(150)]
    assert {a["elevator_id"] for a in answers} <= {c["id"] for c in cars}
    assert dev.request("PING").startswith("PONG")
    assert "requests=150" in (stats := dev.request("STATS")) and "errors=0" in stats


def test_new_settings_keys_are_checked(dev):
    for key in ("route_end_load_weight", "uniform_prior_weight", "unavailable_prob", "busy_weight", "min_gain_s"):
        assert dev.request(f'SETTINGS {{"{key}":0.5}}') == "OK SETTINGS"
        assert dev.request(f'SETTINGS {{"{key}":-0.1}}') == f"ERR {key}"
    assert dev.request('SETTINGS {"unavailable_prob":1}') == "ERR unavailable_prob"


def test_stats_report_the_time_before_and_after_the_answer(dev, cfg):
    assert _config_reply(dev, cfg.contract.to_dict()) == "OK CONFIG"
    for i in range(20):
        assert dev.request(dumps({"request_id": f"R{i}", "time_s": 5.0 * i, "src": i % 7, "dst": 9})).startswith("{")
    stats = {k: int(v) for k, v in (kv.split("=") for kv in dev.request("STATS").split()[1:])}
    assert stats["requests"] == 20
    assert {"avg_us", "max_us", "park_avg_us", "park_max_us"} <= set(stats)
    assert stats["avg_us"] <= stats["max_us"]
    assert 0 < stats["park_max_us"] and stats["park_avg_us"] <= stats["park_max_us"]


def test_floors_too_far_apart_are_refused(dev):
    far = [0, 1, 200]
    assert _config_reply(dev, building(elevators=[elevator("A", far)], floors=far)) == "ERR too many floors"
    assert _config_reply(dev, building(elevators=[elevator("A", [0, 1, 127])], floors=[0, 1, 127])) == "OK CONFIG"


def test_report_with_too_many_stops_is_ignored(dev, cfg):
    assert _config_reply(dev, cfg.contract.to_dict()) == "OK CONFIG"
    state = {"elevator_id": "E1", "time_s": 1.0, "floor": 3, "queue": [i % 20 for i in range(300)]}
    dev.send(dumps(state))
    dev.send(dumps({**state, "elevator_id": "E2"}))         # the 320 stops of the table are used up
    assert "states=1 " in (stats := dev.request("STATS")) and "errors=1" in stats
    assert dev.request(dumps({"request_id": "R1", "time_s": 2, "src": 0, "dst": 3})).startswith("{")


def test_remote_allocator_rejects_bad_device(native_binary, cfg):
    class Liar(SubprocessTransport):
        def request(self, line):
            return "HELLO" if line == "PING" else super().request(line)

    t = Liar(native_binary)
    with pytest.raises(ProtocolError):
        RemoteAllocator(cfg.settings, t)
    t.close()
    with pytest.raises(ValueError):
        create_allocator(cfg, "telepathy", "subprocess")


# -------------------------------------------------------------------- parity
def _compare(cfg, algorithm, preset, duration):
    c = with_preset(cfg, preset, duration)
    rq = RequestGenerator(c).generate()
    _, py, a_py = run_sim(c, rq, algorithm, "none")
    a_cc = create_allocator(c, algorithm, "subprocess")
    try:
        cc = Simulation(c, a_cc, rq).run()
        corr = a_cc.stats()["corrections"]
    finally:
        a_cc.close()
    assign = lambda r: [(e.request_id, e.elevator_id) for e in r.events if e.event == "ASSIGN"]  # noqa: E731
    assert assign(py) == assign(cc)
    assert py.events == [replace(e) for e in cc.events]
    assert corr == a_py.corrections
    return corr


@pytest.mark.parametrize("algorithm", ["mci", "greedy", "nearest", "round_robin"])
def test_parity_default_building(native_binary, cfg_random, algorithm):
    assert _compare(cfg_random, algorithm, "lunch", 1200) > 0


def odd_building(std):
    return make_cfg(building(floors={"min": -2, "max": 15}, lobby_floor=0, seed=7, elevators=[
        elevator("L1", {"min": -2, "max": 15}, 0, persons=6, speed=0.8, accel=0.35, std=std),
        elevator("L2", [0, 2, 4, 6, 8, 10, 12, 14, -2], 4, persons=8, speed=1.0, accel=0.4, std=std),
        elevator("L3", {"min": -2, "max": 5}, -2, persons=5, speed=0.5, accel=0.25, std=std),
        elevator("L4", {"min": 0, "max": 15}, 15, persons=10, speed=1.2, accel=0.5, std=std)]))


@pytest.mark.parametrize("std", [0.0, 0.3])
@pytest.mark.parametrize("preset", ["heavy", "up_peak"])
def test_parity_odd_building(native_binary, std, preset):
    corr = _compare(odd_building(std), "mci", preset, 900)
    assert (corr == 0) == (std == 0.0)


@pytest.mark.slow
def test_parity_full_day(native_binary, cfg_random):
    _compare(cfg_random, "mci", "full_day", 3600)


# ----------------------------------------------------------------------- TCP
class FakeEsp32:
    """Local TCP server bridging to the host build: the PC side cannot tell it from the board."""

    def __init__(self, binary):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.proc = subprocess.Popen([str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                     bufsize=1)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        conn, _ = self.srv.accept()
        f = conn.makefile("rw", newline="\n")
        threading.Thread(target=self._pump_out, args=(f,), daemon=True).start()
        try:
            for line in f:
                self.proc.stdin.write(line)
                self.proc.stdin.flush()
        except (OSError, ValueError):
            pass
        conn.close()

    def _pump_out(self, f):
        try:
            for line in self.proc.stdout:
                f.write(line)
                f.flush()
        except (OSError, ValueError):
            pass

    def close(self):
        self.proc.kill()
        self.proc.wait()
        for stream in (self.proc.stdin, self.proc.stdout):
            try:
                stream.close()
            except OSError:
                pass
        self.srv.close()


def test_simulation_over_tcp_matches_local(native_binary, cfg_random):
    esp = FakeEsp32(native_binary)
    try:
        c = cfg_random.with_overrides(remote=replace(cfg_random.remote, host="127.0.0.1", port=esp.port))
        c = with_preset(c, "lunch", 600)
        rq = RequestGenerator(c).generate()
        _, local, _ = run_sim(c, rq, "mci", "none")
        _, remote, _ = run_sim(c, rq, "mci", "tcp")
        assert remote.algorithm == "mci@esp32"
        assert remote.events == local.events
    finally:
        esp.close()


def test_unreachable_esp_raises():
    with pytest.raises(ConnectionError):
        TcpTransport("127.0.0.1", 1, timeout=0.2, retries=1)
