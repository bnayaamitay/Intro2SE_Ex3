"""The class JSON contract: schema, the 8 cross-field rules, messages and round trips."""

import copy
import json

import pytest

from elevator_sim.contract import (
    ContractConfig,
    ContractError,
    ElevatorState,
    Request,
    Response,
    message_kind,
    parse_floors,
    validate_request,
    validate_response,
)

from .conftest import ROOT, building, elevator

jsonschema = pytest.importorskip("jsonschema")
SCHEMA = json.loads((ROOT / "contract" / "elevator-contract.schema.json").read_text())


def schema_validate(doc):
    jsonschema.validate(doc, SCHEMA)


@pytest.mark.parametrize("path", ["contract/example.config.json", "config/building.json"])
def test_shipped_files_satisfy_schema_and_rules(path):
    doc = json.loads((ROOT / path).read_text())
    schema_validate(doc)
    c = ContractConfig.from_dict(doc)
    assert c.to_dict() == doc                       # lossless round trip


def test_test_builder_produces_valid_contract():
    doc = building()
    schema_validate(doc)
    assert len(ContractConfig.from_dict(doc).building.elevators) == 4


def test_floors_both_forms():
    assert parse_floors("f", {"min": -2, "max": 1}) == (-2, -1, 0, 1)
    assert parse_floors("f", [5, -1, 3]) == (-1, 3, 5)
    for bad in ([], [1, 1], {"min": 3, "max": 1}, {"min": 0}, "0..5", [1.5]):
        with pytest.raises(ContractError):
            parse_floors("f", bad)


def _bad(mutate):
    doc = building()
    mutate(doc)
    with pytest.raises(ContractError):
        ContractConfig.from_dict(doc)


def test_rule1_unique_elevator_ids():
    _bad(lambda d: d["building"]["elevators"][1].update(id="E1"))


def test_rule2_elevator_floors_inside_building():
    _bad(lambda d: d["building"]["elevators"][0].update(floors={"min": 0, "max": 25}))


def test_rule3_initial_floor_served():
    _bad(lambda d: d["building"]["elevators"][0].update(floors=[0, 5, 10], initial_floor=3))


def test_rule4_floor_range_ordered():
    _bad(lambda d: d["building"].update(floors={"min": 10, "max": 0}))


def test_rule5_boarding_min_not_above_mean():
    _bad(lambda d: d["building"]["elevators"][0]["boarding_time_s"].update(min=2.0))


def test_rule6_requests():
    b = ContractConfig.from_dict(building(elevators=[elevator("A", [0, 1, 2]), elevator("B", [0, 5, 6])],
                                          floors={"min": 0, "max": 6})).building
    with pytest.raises(ContractError):
        Request(0.0, "R1", 3, 3)                                  # src == dst
    with pytest.raises(ContractError):
        validate_request(Request(0.0, "R1", 0, 9), b)              # outside the building
    with pytest.raises(ContractError):
        validate_request(Request(0.0, "R1", 1, 5), b)              # no single car serves both
    validate_request(Request(0.0, "R1", 5, 0), b)


def test_rule7_lobby_floor_exists():
    _bad(lambda d: d["building"].update(metadata={"lobby_floor": 40}))
    ok = building(lobby_floor=3)
    assert ContractConfig.from_dict(ok).building.lobby_floor == 3


def test_rule8_response_car_serves_both_floors():
    b = ContractConfig.from_dict(building(elevators=[elevator("A", [0, 1, 2]), elevator("B", [0, 5, 6])],
                                          floors={"min": 0, "max": 6})).building
    req = Request(0.0, "R1", 0, 5)
    assert validate_response(Response("R1", "B"), req, b).id == "B"
    with pytest.raises(ContractError):
        validate_response(Response("R1", "A"), req, b)
    with pytest.raises(ContractError):
        validate_response(Response("R2", "B"), req, b)
    with pytest.raises(ContractError):
        validate_response(Response("R1", "Z"), req, b)


def test_extra_and_missing_keys_rejected():
    _bad(lambda d: d.update(algorithm="mci"))
    _bad(lambda d: d["building"]["elevators"][0].update(color="red"))
    _bad(lambda d: d["building"]["elevators"][0].pop("door_open_s"))
    _bad(lambda d: d["building"].update(elevators=[]))
    _bad(lambda d: d["building"].update(metadata={"building_type": "castle"}))
    _bad(lambda d: d.update(seed=1.5))


def test_messages_round_trip_and_kinds():
    r = Request(1.5, "R0001", 0, 7)
    assert Request.from_dict(r.to_dict()) == r and message_kind(r.to_dict()) == "request"
    resp = Response("R0001", "E2")
    assert Response.from_dict(resp.to_dict()) == resp and message_kind(resp.to_dict()) == "response"
    s = ElevatorState("E2", 3.0, 4, (7, 2), 3, 210.5)
    assert ElevatorState.from_dict(s.to_dict()) == s and message_kind(s.to_dict()) == "state"
    minimal = {"elevator_id": "E1", "time_s": 0, "floor": 0, "queue": []}
    assert ElevatorState.from_dict(minimal).persons is None
    assert message_kind(building()) == "config"
    with pytest.raises(ContractError):
        message_kind({"hello": 1})
    with pytest.raises(ContractError):
        Request.from_dict({**r.to_dict(), "priority": 1})


def test_schema_and_code_agree_on_a_broken_document():
    doc = copy.deepcopy(building())
    doc["building"]["elevators"][0]["max_persons"] = 0
    with pytest.raises(jsonschema.ValidationError):
        schema_validate(doc)
    with pytest.raises(ContractError):
        ContractConfig.from_dict(doc)
