"""The C++ firmware core (host build) must make exactly the same decisions as Python."""

import subprocess

import pytest

from elevator_sim.dispatch.remote import RemoteDispatcher, SubprocessTransport
from elevator_sim.generator import RequestGenerator, with_preset

from .conftest import make_cfg, run_sim

pytestmark = pytest.mark.native


def talk(binary, *lines):
    r = subprocess.run([str(binary)], input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=10)
    return r.stdout.splitlines()


def test_ping_and_stats(native_binary):
    out = talk(native_binary, "PING", "STATS")
    assert out[0].startswith("PONG SmartElevatorESP32")
    assert out[1].startswith("STATS 0 0")


@pytest.mark.parametrize("line", [
    "FOO", "CFG 1 2", "CFG 3.5 0 1 2 2.5 1 1 2 13 1 1 60 0.05 0.5 0 0",
    "REQ 1 0 5 -1 0 1", "REQ 1 0 5 -1 1 4 0 0 3 -1 1", "REQ 1 0 5 -1 1 5 0 0 3 -1 0",
    "REQ 1 0 5 -1 1 5 0 0 3 -1 1 0 0 0 0 0 0 1e300 0 0 garbage",
])
def test_malformed_input_gets_err(native_binary, line):
    out = talk(native_binary, line)
    assert out[0].startswith("ERR")


@pytest.mark.parametrize("algorithm", ["mci", "greedy", "nearest", "round_robin"])
@pytest.mark.parametrize("preset,monotone", [("full_day", False), ("heavy", False), ("up_peak", True),
                                             ("interfloor", True), ("down_peak", False)])
def test_cpp_and_python_decide_identically(native_binary, algorithm, preset, monotone):
    cfg = with_preset(make_cfg(monotone_ride=monotone), preset, 1200, seed=5)
    reqs = RequestGenerator(cfg).generate()
    _, py = run_sim(cfg, reqs, algorithm, "none")
    _, cc = run_sim(cfg, reqs, algorithm, "subprocess")
    assert [(p.car_id, p.board_time, p.arrival_time) for p in py.passengers] == \
           [(p.car_id, p.board_time, p.arrival_time) for p in cc.passengers]
    flat = lambda r: [x for p in r.passengers for x in (p.predicted_wait, p.predicted_journey)]  # noqa: E731
    assert flat(py) == pytest.approx(flat(cc), abs=1e-9)


def test_remote_dispatcher_records_latency(native_binary, cfg):
    d = RemoteDispatcher(cfg, SubprocessTransport(native_binary))
    from elevator_sim.simulator import Simulation
    sim = Simulation(cfg, d)
    sim.call_now(13, 2)
    assert d.latencies_ms and d.device_micros
    assert d.device.startswith("PONG")
    d.close()
