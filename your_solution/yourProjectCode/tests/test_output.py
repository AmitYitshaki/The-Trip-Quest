import json
from datetime import date
from pathlib import Path

import pytest

from trip_quest.models import InfeasiblePlan
from trip_quest.output import plan_payload, save_outputs, save_trace, save_trip_plan
from trip_quest.repository import TravelRepository
from trip_quest.services import search
from trip_quest.services.validation import validate_alternatives, validate_output_schema, validate_plan
from trip_quest.trace import validate_trace


REPOSITORY = TravelRepository()
FAILING_TRACE = [
    {"step": 1, "agent": "logistics", "action": "veto", "summary": "אין מועמד לוגיסטי.", "round": 1},
    {"step": 2, "agent": "travel_agent", "action": "escalate", "summary": "להגדיל את התקציב?", "round": 1},
]


class FakePlan:
    scenario_id = "s1"

    def model_dump(self, **kwargs):
        return {"scenario_id": "s1", "status": "feasible"}


@pytest.fixture(scope="module")
def feasible_plan():
    return search.find_feasible_plan(REPOSITORY.load_scenario("s1"), repository=REPOSITORY).plan


@pytest.fixture(scope="module")
def feasible_trace():
    return [
        {"step": 1, "agent": "logistics", "action": "propose", "summary": "אילת עם אוטובוס ובית מלון.", "round": 1},
        {"step": 2, "agent": "itinerary", "action": "propose", "summary": "שנורקלינג.", "round": 1},
        {"step": 3, "agent": "travel_agent", "action": "approve", "summary": "התוכנית מאושרת.", "round": 1},
    ]


@pytest.fixture(scope="module")
def infeasible_plan():
    scenario = REPOSITORY.load_scenario("s4")
    result = search.find_feasible_plan(scenario, repository=REPOSITORY)
    alternatives = search.generate_alternatives(scenario, result.violations, repository=REPOSITORY)
    return InfeasiblePlan(
        scenario_id="s4",
        status="infeasible",
        violated_constraints=["היעד צריך להיות בחו״ל.", "התקציב אינו מספיק."],
        question_for_human="להגדיל את התקציב או לבחור בחלופה?",
        alternatives=alternatives,
    )


def test_feasible_payload_has_the_official_shape(feasible_plan):
    scenario = REPOSITORY.load_scenario("s1")
    payload = plan_payload(feasible_plan)
    assert validate_output_schema(payload) == []
    assert {"scenario_id", "status", "destination", "transport", "lodging", "days", "budget"} <= set(payload)
    assert payload["scenario_id"] == "s1" and payload["status"] == "feasible"
    assert payload["budget"]["total"] == feasible_plan.budget.total
    assert validate_plan(feasible_plan, scenario) == []


def test_output_pair_uses_the_official_names_and_readable_hebrew(tmp_path, feasible_plan, feasible_trace):
    plan_path, trace_path = save_outputs(feasible_plan, feasible_trace, "s1", tmp_path)
    assert (plan_path.name, trace_path.name) == ("trip_plan_s1.json", "trace_s1.json")
    raw_plan = plan_path.read_text(encoding="utf-8")
    raw_trace = trace_path.read_text(encoding="utf-8")
    assert "\\u05" not in raw_plan and "\\u05" not in raw_trace
    assert raw_plan.endswith("\n") and raw_trace.endswith("\n")
    assert json.loads(raw_plan)["budget"]["total"] == feasible_plan.budget.total
    events = json.loads(raw_trace)
    assert [event["step"] for event in events] == [1, 2, 3]
    assert validate_trace(events, "feasible") == []


def test_infeasible_plan_is_written_with_validated_alternatives(tmp_path, infeasible_plan):
    scenario = REPOSITORY.load_scenario("s4")
    plan_path, trace_path = save_outputs(infeasible_plan, FAILING_TRACE, "s4", tmp_path)
    payload = json.loads(plan_path.read_text(encoding="utf-8"))
    assert payload["status"] == "infeasible"
    assert payload["violated_constraints"] and payload["question_for_human"]
    assert len(payload["alternatives"]) >= 2
    assert all(item["relaxes"] for item in payload["alternatives"])
    assert validate_output_schema(payload) == []
    assert validate_alternatives(infeasible_plan.alternatives, scenario) == []
    assert validate_trace(json.loads(trace_path.read_text(encoding="utf-8")), "infeasible") == []


def test_an_invalid_plan_is_rejected_before_any_file_is_touched(tmp_path):
    with pytest.raises(ValueError, match="אינה תואמת לסכמה"):
        save_trip_plan(FakePlan(), tmp_path)
    assert not list(tmp_path.iterdir())


def test_a_failed_replace_leaves_the_previous_pair_and_no_temporary_files(tmp_path, feasible_plan, feasible_trace):
    save_outputs(feasible_plan, feasible_trace, "s1", tmp_path)
    before = {
        name: (tmp_path / name).read_text(encoding="utf-8")
        for name in ("trip_plan_s1.json", "trace_s1.json")
    }

    def broken_replace(self, target):
        raise OSError("disk full")

    original = Path.replace
    Path.replace = broken_replace
    try:
        with pytest.raises(OSError, match="disk full"):
            save_outputs(feasible_plan, feasible_trace, "s1", tmp_path)
    finally:
        Path.replace = original
    assert {
        name: (tmp_path / name).read_text(encoding="utf-8")
        for name in before
    } == before
    assert not list(tmp_path.glob("*.tmp"))
    with pytest.raises(ValueError, match="belongs to"):
        save_outputs(feasible_plan, feasible_trace, "s2", tmp_path)
    assert save_trace(feasible_trace, "s1", tmp_path) == tmp_path / "trace_s1.json"
