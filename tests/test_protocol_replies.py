"""One line in, at most one line out: state reports are never answered and replies cannot shift.

Also: request files that no car can serve or that are written wrongly, and repeated ``request_id``s.
"""

import json
import random
import subprocess

import pytest

from elevator_sim.cli import main
from elevator_sim.contract import ElevatorState, Request
from elevator_sim.dispatch import TwinAllocator
from elevator_sim.dispatch.allocator import MAX_REMEMBERED
from elevator_sim.dispatch.remote import RemoteAllocator, SubprocessTransport, Transport, dumps, is_reply_to
from elevator_sim.simulator import Simulation
from elevator_sim.web.csvload import CsvError, parse_csv

from .conftest import building, elevator, make_cfg
from .test_native_parity import Both
from .test_twin_sync import traffic

STATE = {"elevator_id": "E1", "time_s": 1.0, "floor": 0, "queue": [1, 2]}
BAD_STATES = [
    dumps({**STATE, "queue": [i % 19 for i in range(510)]}),       # more JSON nodes than the board has
    dumps({**STATE, "queue": [i % 19 for i in range(1500)]}),
    dumps({**STATE, "queue": [1.5]}),
    dumps({**STATE, "queue": "1"}),
    dumps({**STATE, "elevator_id": 7}),
    dumps({**STATE, "building": {}}),
    dumps({**STATE, "dst": 3}),
    dumps({"elevator_id": "E1", "time_s": 1.0, "floor": 0}),
    dumps(STATE)[:-4],
    f"[{dumps(STATE)}]",
]


def request_line(rid: str, src: int = 0, dst: int = 5) -> str:
    return dumps(Request(2.0, rid, src, dst).to_dict())


@pytest.fixture
def cfg():
    return make_cfg()


def start(native_binary, cfg) -> SubprocessTransport:
    dev = SubprocessTransport(native_binary)
    assert dev.request(dumps(cfg.contract.to_dict())) == "OK CONFIG"
    return dev


# ------------------------------------------------------ bugs 1 and 2: the board
@pytest.mark.native
@pytest.mark.parametrize("state", BAD_STATES, ids=range(len(BAD_STATES)))
def test_a_bad_state_report_is_counted_but_never_answered(native_binary, cfg, state):
    dev = start(native_binary, cfg)
    try:
        dev.send(state)
        assert json.loads(dev.request(request_line("R1")))["request_id"] == "R1"
        assert " errors=1 " in dev.request("STATS")
    finally:
        dev.close()


@pytest.mark.native
def test_a_state_before_the_config_is_not_answered(native_binary):
    dev = SubprocessTransport(native_binary)
    try:
        dev.send(dumps(STATE))
        dev.send(BAD_STATES[0])
        assert dev.request("PING").startswith("PONG")
    finally:
        dev.close()


@pytest.mark.native
def test_error_replies_name_the_request(native_binary, cfg):
    dev = SubprocessTransport(native_binary)
    try:
        assert dev.request(request_line("R1")) == "ERR not configured request_id=R1"
        dev.request(dumps(cfg.contract.to_dict()))
        assert dev.request(request_line("R2", 0, 99)) == "ERR no elevator serves 0->99 request_id=R2"
        bad = '{"request_id":"R3","time_s":0,"src":1,"dst":1}'
        assert dev.request(bad) == "ERR bad Request request_id=R3"
    finally:
        dev.close()


@pytest.mark.native
def test_a_line_that_does_not_fit_the_input_buffer(native_binary, cfg):
    lines = [BAD_STATES[1], request_line("x" * 7000), "PING"]
    out = subprocess.run([str(native_binary), "6144"], input="\n".join(lines) + "\n", capture_output=True,
                         text=True, check=True).stdout.splitlines()
    assert out[0] == "ERR line-too-long" and out[1].startswith("PONG") and len(out) == 2


# ------------------------------------------------------ bugs 1 and 2: the client
class Scripted(Transport):
    """Answers each line with what the script says (stale lines first)."""

    def __init__(self, script):
        self.script, self.replies = script, []

    def send(self, line):
        self.replies += self.script(line)

    def receive(self):
        return self.replies.pop(0)


def test_the_client_skips_stale_lines(cfg):
    stale = ["ERR too many JSON nodes", "ERR unrecognised message", "ERR bad Request request_id=R0",
             '{"request_id":"R0","elevator_id":"E1"}']

    def script(line):
        if line == "PING":
            return ["PONG new 2.1.0"]
        if line.startswith("SETTINGS"):
            return ["OK SETTINGS"]
        if line == "STATS":
            return [*stale, "STATS requests=1 corrections=0"]
        if '"building"' in line:
            return ["OK CONFIG"]
        return [*stale, '{"request_id":"R1","elevator_id":"E2"}']

    allocator = RemoteAllocator(cfg.settings, Scripted(script))
    allocator.configure(cfg.contract)
    assert allocator.on_request(Request(0.0, "R1", 0, 3)).elevator_id == "E2"
    assert allocator.stats()["requests"] == 1


@pytest.mark.parametrize("reply, mine", [
    ("ERR no elevator serves 0->3 request_id=R1", True),
    ("ERR no elevator serves 0->3", True),                  # firmware that does not name the request
    ('ERR bad Request request_id=R10', False),
    ("ERR invalid value", False),
    ("OK CONFIG", False),
    ("HTTP/1.1 400", True),                                 # not a board: reported, not skipped
])
def test_which_lines_answer_a_request(reply, mine):
    assert is_reply_to(request_line("R1", 0, 3), reply) is mine


def test_the_client_gives_up_after_its_timeout():
    dev = Scripted(lambda line: ["OK CONFIG"] * 1000)
    dev.timeout_s = 0.0
    with pytest.raises(TimeoutError):
        dev.ask("PING")


@pytest.mark.native
def test_replies_stay_in_step_after_a_long_queue(native_binary, cfg):
    allocator = RemoteAllocator(cfg.settings, SubprocessTransport(native_binary))
    try:
        allocator.configure(cfg.contract)
        allocator.on_state(ElevatorState("E1", 1.0, 0, tuple(i % 19 for i in range(600))))
        for n in range(3):
            assert allocator.on_request(Request(2.0 + n, f"R{n}", 0, 5)).request_id == f"R{n}"
        assert allocator.stats()["errors"] == 1
    finally:
        allocator.close()


@pytest.mark.native
@pytest.mark.parametrize("cars", [1, 2])
def test_reports_that_overfill_the_stop_table(native_binary, cars):
    """Python ignores the same long queues as the board and decides the same afterwards."""
    cfg = make_cfg(building(elevators=[elevator(f"E{i + 1}") for i in range(cars)]))
    allocator, rng = Both(cfg), random.Random(5)
    try:
        allocator.configure(cfg.contract)
        for n in range(200):
            if n % 5 == 0:
                queue = tuple(rng.randrange(20) for _ in range(rng.choice([150, 250, 319, 320, 321, 600])))
                allocator.on_state(ElevatorState(rng.choice(cfg.elevators).id, n, rng.randrange(20), queue))
            allocator.on_request(Request(n, f"R{n}", *rng.sample(cfg.floors, 2)))
        allocator.check_corrections()
    finally:
        allocator.close()


@pytest.mark.native
def test_one_car_in_heavy_traffic(native_binary):
    cfg, requests = traffic(make_cfg(building(elevators=[elevator("E1")])), "heavy", 3600)
    allocator = Both(cfg)
    try:
        longest = []
        sim = Simulation(cfg, allocator, requests)
        sim.listeners.append(lambda event: longest.append(len(sim.elevators[0].plan)))
        result = sim.run()                  # one car cannot keep up, so not everybody arrives in time
        assert allocator.answers == len(result.passengers) >= len(requests)     # every call got its own answer
        assert max(longest) > 510 and allocator.board.stats()["errors"] > 0     # reports the board had to drop
        allocator.check_corrections()
    finally:
        allocator.close()


# ------------------------------------------------------ bug 3: validate
def test_validate_rejects_a_request_no_car_serves(tmp_path, capsys):
    doc = building(elevators=[elevator("E1", {"min": 0, "max": 9}), elevator("E2", [0, 10, 11])],
                   floors={"min": 0, "max": 11})
    (tmp_path / "b.json").write_text(json.dumps(doc), encoding="utf-8")
    (tmp_path / "r.csv").write_text("request_id,time_s,src,dst\nR1,1,5,11\n", encoding="utf-8")
    assert main(["-b", str(tmp_path / "b.json"), "validate", "-r", str(tmp_path / "r.csv")]) != 0
    assert "no elevator serves both 5 and 11" in capsys.readouterr().err


# ------------------------------------------------------ bug 4: CSV messages
@pytest.mark.parametrize("row, message, hint", [
    ("R1,1,2.5,3", "src must be a whole floor number, not '2.5'", "decimal point"),
    ("R1,1,2,x", "dst must be a whole floor number, not 'x'", "decimal point"),
    ("R1,soon,2,3", "time_s must be a number of seconds, not 'soon'", "Each row"),
    ("R1,1,3,3", "src and dst are both floor 3; they must be different", "Change src or dst"),
    ("R1,1", "src must be a whole floor number, not ''", "Floors"),
])
def test_csv_messages_are_plain(cfg, row, message, hint):
    with pytest.raises(CsvError) as caught:
        parse_csv(f"request_id,time_s,src,dst\n{row}\n", cfg.building)
    assert message in str(caught.value) and hint in caught.value.hint and caught.value.line == 2
    assert "invalid literal" not in str(caught.value)


# ------------------------------------------------------ bug 5: repeated request_id
def test_repeated_request_adds_no_passenger(cfg):
    allocator = TwinAllocator(cfg.settings)
    allocator.configure(cfg.contract)
    first = allocator.on_request(Request(0.0, "R1", 0, 9))
    for n in range(5):
        assert allocator.on_request(Request(1.0 + n, "R1", 0, 9)) == first
    assert allocator.twin.live_passengers() == 1


@pytest.mark.native
@pytest.mark.parametrize("algorithm", ["mci", "round_robin"])
def test_repeated_requests_are_the_same_on_the_board(native_binary, cfg, algorithm):
    allocator, rng = Both(cfg, algorithm), random.Random(9)
    try:
        allocator.configure(cfg.contract)
        sent = []
        for n in range(3 * MAX_REMEMBERED):
            old = sent and rng.random() < 0.4
            rid, src, dst = rng.choice(sent) if old else (f"R{n}", *rng.sample(cfg.floors, 2))
            if not old:
                sent.append((rid, src, dst))
            allocator.on_request(Request(n, rid, src, dst))
        allocator.check_corrections()
    finally:
        allocator.close()
