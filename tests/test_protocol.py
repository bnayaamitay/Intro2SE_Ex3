import pytest

from elevator_sim.dispatch import PlannerParams, create_dispatcher
from elevator_sim.model import Request
from elevator_sim.protocol import ProtocolError, decode_assignment, encode_config, encode_request
from elevator_sim.simulator import Simulation


def test_encode_config_has_16_fields(cfg):
    line = encode_config(PlannerParams.from_config(cfg), 0)
    tok = line.split()
    assert tok[0] == "CFG" and len(tok) == 17
    assert float(tok[1]) == cfg.building.floor_height_m


def test_encode_request_structure(cfg):
    sim = Simulation(cfg, create_dispatcher(cfg), [Request(0, 0, 5), Request(1, 3, 9)])
    sim.advance_to(1.5)
    view = sim.view()
    tok = encode_request(7, view, 1).split()
    assert tok[:2] == ["REQ", "7"] and float(tok[2]) == view.now
    assert tok[3] == "1" and tok[4] == "-1"
    assert int(tok[5]) == len(view.passengers)


def test_floats_round_trip_exactly(cfg):
    sim = Simulation(cfg, create_dispatcher(cfg), [Request(0.1, 0, 19)])
    sim.advance_to(9.123456789)
    view = sim.view()
    line = encode_request(1, view, 0)
    car0 = view.cars[sim.passengers[0].car_id]
    assert repr(car0.x) in line.split()


def test_decode_assignment_ok():
    a = decode_assignment("ASSIGN 3 2 1 0 2 1 12.5 12.5 40.25 61.0 17 120")
    assert a.seq == 3 and a.car_id == 2
    assert (a.spec.pickup_index, a.spec.pickup_merge, a.spec.dropoff_index, a.spec.dropoff_merge) == (1, False, 2, True)
    assert a.board == 40.25 and a.evaluations == 17 and a.micros == 120


@pytest.mark.parametrize("line", ["", "ERR 3 no feasible car", "HELLO", "ASSIGN 1 2 3", "ASSIGN a b c d e f g h i j k l"])
def test_decode_assignment_errors(line):
    with pytest.raises(ProtocolError):
        decode_assignment(line)
