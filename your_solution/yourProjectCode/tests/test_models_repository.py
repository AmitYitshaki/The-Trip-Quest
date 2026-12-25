import json
from datetime import date
from shutil import copytree

import pytest
from jsonschema import Draft202012Validator
from pydantic import TypeAdapter, ValidationError

from trip_quest.config import DATA_DIR, OUTPUT_FORMAT_DIR
from trip_quest.models import (
    ActivitySlot,
    AgentDecision,
    AgentRequest,
    AgentResult,
    ConstraintViolation,
    FeasiblePlan,
    Lodging,
    Money,
    PassportRule,
    TraceEvent,
    TripPlan,
)
from trip_quest.repository import TravelRepository


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_official_inputs_and_output_examples():
    repository = TravelRepository()
    assert [repository.load_scenario(sid).scenario_id for sid in ("s1", "s2", "s3", "s4")] == ["s1", "s2", "s3", "s4"]
    world = repository.load_world()
    assert (len(world.transport), len(world.hotels), len(world.activities)) == (14, 9, 30)
    plan = TypeAdapter(TripPlan).validate_json((OUTPUT_FORMAT_DIR / "example_trip_plan.json").read_bytes())
    payload = plan.model_dump(mode="json", exclude_none=True)
    assert payload == load_json(OUTPUT_FORMAT_DIR / "example_trip_plan.json")
    Draft202012Validator(load_json(OUTPUT_FORMAT_DIR / "trip_plan.schema.json")).validate(payload)
    trace = TypeAdapter(list[TraceEvent]).validate_json((OUTPUT_FORMAT_DIR / "example_trace.json").read_bytes())
    assert len(trace) == 8


@pytest.mark.parametrize("value", [True, "100", float("inf"), float("nan"), -1])
def test_money_rejects_nonfinite_and_coerced_values(value):
    with pytest.raises(ValidationError):
        TypeAdapter(Money).validate_python(value)


def test_structural_plan_and_passport_checks():
    with pytest.raises(ValidationError, match="validity in months"):
        PassportRule(type="schengen", note="Missing months")
    with pytest.raises(ValidationError, match="end after"):
        ActivitySlot(activity_id="A-ETH-01", start="13:00", end="08:30", traveler_ids=["dana"])
    with pytest.raises(ValidationError, match="Duplicate identifiers"):
        ActivitySlot(activity_id="A-ETH-01", start="08:30", end="13:00", traveler_ids=["dana", "dana"])
    with pytest.raises(ValidationError, match="after check-in"):
        Lodging(hotel_id="H-ETH-1", check_in="2027-03-15", check_out="2027-03-11",
                rooms=[{"room_type": "single", "traveler_ids": ["dana"]}])

    plan = load_json(OUTPUT_FORMAT_DIR / "example_trip_plan.json")
    for field in ("transport", "lodging", "days", "traveler_ids"):
        with pytest.raises(ValidationError):
            FeasiblePlan.model_validate({**plan, field: []})
    with pytest.raises(ValidationError, match="Each date must appear once"):
        FeasiblePlan.model_validate({**plan, "days": plan["days"] + [plan["days"][0]]})
    plan["days"][0]["items"] = []
    assert FeasiblePlan.model_validate(plan).days[0].items == []


def test_catalog_snapshots_protect_shared_prices_and_rules():
    repository = TravelRepository()
    world = repository.load_world()
    transport_id = next(iter(world.transport))
    price = world.transport[transport_id].price_pp
    world.transport[transport_id].price_pp = 999999
    world.transport.clear()
    assert repository.get_transport(transport_id).price_pp == price
    hotel = repository.list_hotels("ETH")[0]
    hotel.room_price_per_night.clear()
    assert repository.get_hotel(hotel.id).room_price_per_night
    destination = repository.get_destination_rules("LON")
    destination.documents.clear()
    assert repository.get_destination_rules("LON").documents == ["DOC-UK-ETA"]
    assert not repository.list_transport("ETH", "outbound", date(2027, 3, 13))


@pytest.mark.parametrize("problem, message", [
    ("document", "unknown documents"),
    ("destination", "unknown destination"),
    ("transport", "endpoints inconsistent"),
    ("duplicate", "Duplicate ID"),
])
def test_catalog_rejects_inconsistent_records(tmp_path, problem, message):
    data_dir = tmp_path / "data"
    copytree(DATA_DIR, data_dir)
    file = data_dir / ("rules.json" if problem in ("document", "destination") else "transport.json")
    payload = load_json(file)
    if problem == "document":
        payload["documents"].clear()
    elif problem == "destination":
        del payload["destinations"]["LON"]
    elif problem == "transport":
        payload[0]["from"], payload[0]["to"] = payload[0]["to"], payload[0]["from"]
    else:
        payload.append(payload[0])
    file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        TravelRepository(data_dir=data_dir).load_world()


def test_message_metadata_and_findings_are_protected():
    context = {"travelers": [{"id": "dana"}]}
    request = AgentRequest[dict](scenario_id="s2", request_id="req-1", agent="itinerary",
                                 task="review", round=1, plan_version=2, context=context)
    context["travelers"][0]["id"] = "changed"
    assert request.context["travelers"][0]["id"] == "dana"

    finding = ConstraintViolation(constraint="steps", message="Too many stairs", traveler_id="dana")
    decision = AgentDecision[dict](action="veto", summary="Accessibility", violations=[finding],
                                    payload={"ids": ["A-ATH-03"]})
    result = AgentResult[dict].from_request(request, decision)
    assert result.plan_version == 2 and result.request_id == "req-1"
    decision.payload["ids"].clear()
    assert result.payload == {"ids": ["A-ATH-03"]}
    with pytest.raises(ValidationError, match="frozen"):
        result.round = 99
    with pytest.raises(ValidationError, match="frozen"):
        result.violations[0].message = "changed"
    assert AgentResult[dict].model_validate_json(result.model_dump_json()) == result
    with pytest.raises(ValueError, match="invalid for task"):
        AgentResult[dict].from_request(request, AgentDecision[dict](action="propose", summary="Wrong action", payload={}))
    with pytest.raises(ValidationError, match="requires at least one"):
        AgentDecision[dict](action="veto", summary="Missing evidence")
