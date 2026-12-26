"""Per-car values of a decision (``decision_sink``): right, identical in Python and C++, and free of side effects."""

import json

import pytest

from elevator_sim.dispatch import allocator as allocator_module
from elevator_sim.dispatch import create_allocator
from elevator_sim.dispatch.planner import TIE_EPS, best_insertion, brute_force_insertion, to_internal
from elevator_sim.dispatch.remote import SubprocessTransport, dumps, parse_scores, settings_message
from elevator_sim.generator import RequestGenerator, with_preset
from elevator_sim.io_formats import write_output
from elevator_sim.simulator import Simulation

ALGORITHMS = ["mci", "greedy", "nearest", "round_robin"]


def run(cfg, algorithm, transport, path, explain):
    """One seeded simulation; returns the output file's bytes and the reported decisions."""
    decisions = []
    allocator = create_allocator(cfg, algorithm, transport)
    if explain:
        allocator.decision_sink = decisions.append
    try:
        write_output(path, Simulation(cfg, allocator, RequestGenerator(cfg).generate()).run())
    finally:
        allocator.close()
    return path.read_bytes(), decisions


def traffic(cfg):
    return with_preset(cfg, "heavy", 600)


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_python_values_match_a_brute_force(cfg_random, tmp_path, monkeypatch, algorithm):
    original, expected = allocator_module.choose_car, []

    def spy(view, pv, params, mode, only=None, trace=None, mu=0.0, skip=()):
        results = {}
        for c in view.cars:
            if c.car_id not in skip and (only is None or c.car_id == only):
                problem = (c, to_internal(c.plan), pv, view.passengers, params[c.car_id], view.now, mode, mu)
                results[c.car_id], brute = best_insertion(*problem), brute_force_insertion(*problem)
                assert results[c.car_id].spec == brute.spec
                assert results[c.car_id].score == pytest.approx(brute.score, rel=0, abs=1e-9)
        expected.append(results)
        return original(view, pv, params, mode, only, trace, mu, skip)
    monkeypatch.setattr(allocator_module, "choose_car", spy)
    cfg = traffic(cfg_random)
    _, decisions = run(cfg, algorithm, "none", tmp_path / "out.csv", True)
    assert len(decisions) == len(expected) > 20
    ids = [e.id for e in cfg.elevators]
    for decision, results in zip(decisions, expected):
        assert [c.elevator_id for c in decision.cars] == ids
        assert (decision.mode, decision.source) == (algorithm, "python")
        for i, car in enumerate(decision.cars):
            res = results.get(i)
            assert car.score == (None if res is None else res.score)
            assert car.marginal == (None if res is None else res.marginal_cost)
        best = min(res.score for res in results.values())
        assert decision.winner == ids[min(i for i, res in results.items() if res.score <= best + TIE_EPS)]


@pytest.mark.parametrize("transport", ["none", pytest.param("subprocess", marks=pytest.mark.native)])
def test_output_is_byte_identical_with_explain_on_or_off(request, cfg_random, tmp_path, transport):
    if transport == "subprocess":
        request.getfixturevalue("native_binary")
    cfg = traffic(cfg_random)
    off, none = run(cfg, "mci", transport, tmp_path / "off.csv", False)
    on, decisions = run(cfg, "mci", transport, tmp_path / "on.csv", True)
    assert off == on and not none and decisions


@pytest.mark.native
@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_board_scores_match_python(native_binary, cfg_random, tmp_path, algorithm):
    cfg = traffic(cfg_random)
    _, python = run(cfg, algorithm, "none", tmp_path / "py.csv", True)
    _, board = run(cfg, algorithm, "subprocess", tmp_path / "cc.csv", True)
    assert len(python) == len(board) > 20
    for p, b in zip(python, board):
        assert (p.request_id, p.src, p.dst, p.mode, p.winner) == (b.request_id, b.src, b.dst, b.mode, b.winner)
        assert b.source == "host"
        for x, y in zip(p.cars, b.cars, strict=True):
            assert x.elevator_id == y.elevator_id
            for name in ("score", "marginal", "board", "arrival"):
                expected = getattr(x, name)
                assert getattr(y, name) == (None if expected is None else pytest.approx(expected, rel=0, abs=1e-6))


@pytest.mark.native
def test_explain_commands_on_the_board(native_binary, cfg):
    dev = SubprocessTransport(native_binary)
    request = '{"request_id":"R1","time_s":0,"src":0,"dst":3}'
    try:
        assert dev.request(dumps(cfg.contract.to_dict())) == "OK CONFIG"
        dev.request(request)
        assert dev.request("SCORES") == "ERR no scores"                # off by default
        assert dev.request("EXPLAIN 1") == "OK EXPLAIN"
        assert dev.request("SCORES") == "ERR no scores"                # nothing decided since
        dev.request(request)
        line = dev.request("SCORES")
        data = json.loads(line[len("SCORES "):])
        assert data["request_id"] == "R1" and data["mode"] == "mci"
        assert [c.elevator_id for c in parse_scores(line)] == [e.id for e in cfg.elevators]
        assert dev.request(settings_message(cfg.settings, "mci")) == "OK SETTINGS"
        dev.request(request)
        assert dev.request("SCORES") == "ERR no scores"                # a new session starts with explain off
    finally:
        dev.close()


@pytest.mark.parametrize("line", ["ERR no scores", "ERR unrecognised message", "SCORES {", "SCORES []",
                                  'SCORES {"cars":[["E1",1]]}', 'SCORES {"cars":[["E1","x",1,1,1]]}'])
def test_parse_scores_gives_nothing_for_anything_else(line):
    assert parse_scores(line) == ()


def test_old_firmware_reports_the_winner_without_values(cfg):
    from elevator_sim.contract import Request
    from elevator_sim.dispatch.remote import RemoteAllocator, Transport

    class OldBoard(Transport):
        def __init__(self):
            self.lines, self.replies = [], []

        def send(self, line):
            self.lines.append(line)
            if line == "PING":
                self.replies.append("PONG old")
            elif line.startswith("SETTINGS"):
                self.replies.append("OK SETTINGS")
            elif line.startswith("{") and "request_id" in line:
                self.replies.append('{"request_id":"R1","elevator_id":"E2"}')
            else:
                self.replies.append("ERR unrecognised message")

        def receive(self):
            return self.replies.pop(0)

    board, decisions = OldBoard(), []
    allocator = RemoteAllocator(cfg.settings, board)
    allocator.decision_sink = decisions.append
    assert allocator.on_request(Request(0.0, "R1", 0, 3)).elevator_id == "E2"
    assert decisions[0].winner == "E2" and decisions[0].cars == () and decisions[0].source == "esp32"
    assert "SCORES" not in board.lines
    allocator.decision_sink = None
    allocator.on_request(Request(1.0, "R1", 0, 3))
    assert board.lines[-2] == "EXPLAIN 0" and len(decisions) == 1
