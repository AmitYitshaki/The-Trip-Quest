import json
from datetime import date

import pytest

from trip_quest.agents.base import finding
from trip_quest.agents.contracts import ItineraryChoice, ItineraryItem, LogisticsChoice, NextStep, SavingsChoice
from trip_quest.agents.logistics_agent import LogisticsAgent
from trip_quest.agents.travel_agent import TravelAgent
from trip_quest.models import AgentDecision, AlternativePlan, FeasiblePlan, InfeasiblePlan
from trip_quest.output import save_outputs, save_trip_plan
from trip_quest.planning import PlanningState
from trip_quest.repository import TravelRepository
from trip_quest.runner import check_products, run_scenario
from trip_quest.services import search
from trip_quest.services.validation import validate_alternatives, validate_plan
from trip_quest.trace import TraceRecorder, validate_trace

REPOSITORY = TravelRepository()
PARTY = ["noa", "dana", "itai", "ran", "yael"]


def load(scenario_id):
    return REPOSITORY.load_scenario(scenario_id)


class StubClient:
    """Scripted model answers with the same surface as the real client."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []
        self.call_records = ()
        self.reported_usage = {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0}

    def generate_structured(self, instructions, context, response_model, max_tokens=4096, *, call_context=None):
        self.calls.append(call_context)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def choose(scenario, *, destination="ETH", hotel=None):
    """Build a valid menu choice from the real candidate menu."""
    context = LogisticsAgent(None, REPOSITORY).build_context(scenario)
    entry = next(item for item in context["destinations"] if item["destination"] == destination)
    pair = entry["transport_options"][0]
    rooms = entry["room_options"]
    if hotel is None:
        room = rooms[0]
    else:
        room = min((item for item in rooms if hotel in item["hotels"]), key=lambda item: item["total"])
    return LogisticsChoice(
        destination=destination,
        outbound_id=pair["outbound_id"],
        inbound_id=pair["inbound_id"],
        room_option_id=room["id"],
    )


def budget_approves(summary="העלות בתוך התקרות."):
    return AgentDecision(action="approve", summary=summary, payload=SavingsChoice(suggestions=[]))


def lead_approves(summary="התוכנית מאושרת."):
    return AgentDecision(action="approve", summary=summary, payload=NextStep())


def lead_revises(target, instruction="תקן לפי הממצאים."):
    return AgentDecision(
        action="revise", summary="נדרש תיקון.", payload=NextStep(target=target, instruction=instruction),
    )


def lead_escalates(question="להגדיל את התקציב או לבחור בחלופה מלאה?"):
    return AgentDecision(
        action="escalate", summary="אין פתרון בתוך האילוצים.", payload=NextStep(target="human", instruction=question),
    )


EXPENSIVE_ITINERARY = (
    ItineraryItem(activity_id="A-ETH-02", day=date(2027, 3, 12), traveler_ids=PARTY),
    ItineraryItem(activity_id="A-ETH-08", traveler_ids=PARTY),
    ItineraryItem(activity_id="A-ETH-04", traveler_ids=PARTY),
    ItineraryItem(activity_id="A-ETH-01", traveler_ids=PARTY),
    ItineraryItem(activity_id="A-ETH-06", traveler_ids=PARTY),
    ItineraryItem(activity_id="A-ETH-10", traveler_ids=PARTY),
    ItineraryItem(activity_id="A-ETH-09", traveler_ids=("noa", "dana", "ran", "yael")),
    ItineraryItem(activity_id="A-ETH-05", traveler_ids=("noa", "dana", "ran", "yael")),
)
CHEAP_ITINERARY = (ItineraryItem(activity_id="A-ETH-01", day=date(2027, 3, 12), traveler_ids=PARTY),)


def test_happy_path_collects_proposals_reviews_and_approval():
    scenario = load("s1")
    client = StubClient(
        AgentDecision(action="propose", summary="אילת עם אוטובוס ובית מלון זול.", payload=choose(scenario)),
        AgentDecision(
            action="propose", summary="שנורקלינג וחיי לילה.",
            payload=ItineraryChoice(items=(
                ItineraryItem(activity_id="A-ETH-01", day=date(2027, 3, 8), traveler_ids=PARTY),
                ItineraryItem(activity_id="A-ETH-07", day=date(2027, 3, 9), traveler_ids=["itai"]),
            )),
        ),
        budget_approves(),
        lead_approves("אשרתי את התוכנית."),
    )
    plan, trace = TravelAgent(client, REPOSITORY).run(scenario)
    assert isinstance(plan, FeasiblePlan) and plan.status == "feasible"
    assert validate_plan(plan, scenario) == []
    assert plan.budget.total == 6555
    assert [item.issue for item in plan.tradeoffs] == ["שקט"]
    assert [(event["step"], event["agent"], event["action"], event["round"]) for event in trace] == [
        (1, "logistics", "propose", 1),
        (2, "itinerary", "propose", 1),
        (3, "logistics", "approve", 1),
        (4, "itinerary", "approve", 1),
        (5, "budget", "approve", 1),
        (6, "travel_agent", "approve", 1),
    ]
    assert validate_trace(trace, "feasible") == []
    assert [(call.scenario_id, call.agent, call.round) for call in client.calls] == [
        ("s1", "logistics", 1), ("s1", "itinerary", 1), ("s1", "budget", 1), ("s1", "travel_agent", 1),
    ]


def test_budget_veto_sends_a_targeted_revision_and_the_second_round_is_approved():
    scenario = load("s2")
    client = StubClient(
        AgentDecision(action="propose", summary="אילת, מלון שקט.", payload=choose(scenario, hotel="H-ETH-1")),
        AgentDecision(action="propose", summary="מסלול עמוס.", payload=ItineraryChoice(items=EXPENSIVE_ITINERARY)),
        AgentDecision(
            action="veto", summary="רן חורג מהתקרה האישית ב-125 ₪.", payload=SavingsChoice(suggestions=[]),
            violations=(finding("budget", "חריגה מתקרת התקציב האישית.", traveler_id="ran"),),
        ),
        lead_revises("itinerary", "החלף פעילויות יקרות כדי שרן יעמוד בתקרה."),
        AgentDecision(action="revise", summary="החלפתי לפעילות זולה.", payload=ItineraryChoice(items=CHEAP_ITINERARY)),
        budget_approves("עכשיו הכול בתוך התקרות."),
        lead_approves(),
    )
    plan, trace = TravelAgent(client, REPOSITORY).run(scenario)
    assert isinstance(plan, FeasiblePlan) and validate_plan(plan, scenario) == []
    assert [booking.transport_id for booking in plan.transport] == ["T-ETH-B1", "T-ETH-B2"]
    assert [stay.hotel_id for stay in plan.lodging] == ["H-ETH-1"]
    steps = [(event["agent"], event["action"], event["round"]) for event in trace]
    assert ("budget", "veto", 1) in steps
    assert steps.index(("travel_agent", "veto", 1)) + 1 == steps.index(("travel_agent", "revise", 1))
    assert ("itinerary", "revise", 1) in steps
    assert steps[-1] == ("travel_agent", "approve", 2)
    assert max(event["round"] for event in trace) == 2
    assert validate_trace(trace, "feasible") == []
    assert len(client.calls) == 7
    budget_veto = [event for event in trace if event["agent"] == "budget" and event["action"] == "veto"]
    assert len(budget_veto) == 1 and "125" in budget_veto[0]["summary"]
    lead_veto = [event for event in trace if event["agent"] == "travel_agent" and event["action"] == "veto"]
    assert len(lead_veto) == 1 and "ממצאים" in lead_veto[0]["summary"]


def test_vetoed_itinerary_proposal_is_repaired_instead_of_escalated():
    scenario = load("s1")
    client = StubClient(
        AgentDecision(action="propose", summary="אילת.", payload=choose(scenario)),
        AgentDecision(
            action="veto", summary="ההצעה כוללת פעילויות או משתתפים שאינם אפשריים.", payload=None,
            violations=(finding(
                "traveler", "המשתתפים אינם בין המטיילים הפעילים.",
                item_id="A-ETH-01", expected="noa", actual="ghost",
            ),),
        ),
        lead_revises("itinerary", "הפעילות A-ETH-01 צוינה עם משתתף שאינו בטיול; תקן את המשתתפים."),
        AgentDecision(
            action="propose", summary="מסלול מתוקן.",
            payload=ItineraryChoice(items=(
                ItineraryItem(activity_id="A-ETH-01", day=date(2027, 3, 8), traveler_ids=PARTY),
            )),
        ),
        budget_approves(),
        lead_approves(),
    )
    plan, trace = TravelAgent(client, REPOSITORY).run(scenario)
    assert isinstance(plan, FeasiblePlan) and validate_plan(plan, scenario) == []
    steps = [(event["agent"], event["action"], event["round"]) for event in trace]
    assert steps[:3] == [("logistics", "propose", 1), ("itinerary", "veto", 1), ("travel_agent", "veto", 1)]
    assert ("itinerary", "propose", 1) in steps
    assert steps[-1] == ("travel_agent", "approve", 2)
    assert validate_trace(trace, "feasible") == []
    assert len(client.calls) == 6
    assert client.calls[3].agent == "itinerary"


def test_infeasible_scenario_stops_with_one_question_and_validated_alternatives():
    scenario = load("s4")
    client = StubClient(lead_escalates("להגדיל את התקציב, לבחור יעד אחר או לצמצם את הקבוצה?"))
    plan, trace = TravelAgent(client, REPOSITORY).run(scenario)
    assert isinstance(plan, InfeasiblePlan) and plan.status == "infeasible"
    assert plan.question_for_human.startswith("להגדיל")
    assert len(plan.alternatives) >= 2
    assert validate_alternatives(plan.alternatives, scenario) == []
    assert {tuple(item.relaxes) for item in plan.alternatives} >= {
        ("budget",), ("passport",), ("abroad_only",), ("everyone_travels",),
    }
    assert any("21305" in item for item in plan.violated_constraints)
    assert any("2027-06-11" in item for item in plan.violated_constraints)
    assert [(event["agent"], event["action"]) for event in trace] == [
        ("logistics", "veto"), ("travel_agent", "escalate"),
    ]
    assert validate_trace(trace, "infeasible") == []
    assert len(client.calls) == 1 and client.calls[0].agent == "travel_agent"


def four_travelers(scenario, excluded):
    """A real alternative that releases everyone_travels by leaving one traveler out."""
    party = [traveler.id for traveler in scenario.travelers if traveler.id != excluded]
    result = search.find_feasible_plan(scenario, ["everyone_travels"], traveler_ids=party, repository=REPOSITORY)
    data = result.plan.model_dump()
    data["relaxes"] = ["everyone_travels"]
    return AlternativePlan.model_validate(data)


def test_three_rounds_without_agreement_escalate_with_the_open_findings(monkeypatch):
    scenario = load("s2")
    monkeypatch.setattr(
        search, "generate_alternatives",
        lambda scenario, violations=(), **kwargs: [four_travelers(scenario, "noa"), four_travelers(scenario, "dana")],
    )
    quiet_choice = choose(scenario, hotel="H-ETH-1")
    client = StubClient(
        AgentDecision(action="propose", summary="אילת, מלון שקט.", payload=quiet_choice),
        AgentDecision(action="propose", summary="מסלול עמוס.", payload=ItineraryChoice(items=EXPENSIVE_ITINERARY)),
        budget_approves(),
        lead_revises("itinerary"),
        AgentDecision(action="revise", summary="לא שיניתי דבר.", payload=ItineraryChoice(items=EXPENSIVE_ITINERARY)),
        budget_approves(),
        lead_revises("itinerary"),
        AgentDecision(action="revise", summary="אותו מלון ואותה לינה.", payload=quiet_choice),
        budget_approves(),
        lead_escalates("להחליף את המלון או להסיר פעילות כדי שרן יעמוד בתקרה?"),
    )
    plan, trace = TravelAgent(client, REPOSITORY).run(scenario)
    assert isinstance(plan, InfeasiblePlan)
    assert plan.question_for_human.startswith("להחליף")
    assert len(plan.alternatives) == 2
    assert any("רן" in item for item in plan.violated_constraints)
    assert max(event["round"] for event in trace) == 3
    steps = [(event["agent"], event["action"], event["round"]) for event in trace]
    assert steps.count(("budget", "veto", 2)) == 1
    assert steps.count(("itinerary", "revise", 1)) == 1
    assert steps.count(("logistics", "revise", 2)) == 1
    assert any("ללא שינוי" in event["summary"] for event in trace if event["action"] == "revise")
    assert steps[-1] == ("travel_agent", "escalate", 3)
    assert validate_trace(trace, "infeasible") == []
    assert len(client.calls) == 10


def test_a_run_that_exceeds_its_request_budget_stops_with_a_clear_error(monkeypatch):
    from trip_quest import planning

    monkeypatch.setattr(planning, "MAX_REQUESTS", 2)
    scenario = load("s1")
    client = StubClient(
        AgentDecision(action="propose", summary="אילת.", payload=choose(scenario)),
        AgentDecision(
            action="propose", summary="מסלול.",
            payload=ItineraryChoice(items=(
                ItineraryItem(activity_id="A-ETH-01", day=date(2027, 3, 8), traveler_ids=PARTY),
            )),
        ),
    )
    with pytest.raises(ValueError, match="תקציב הבקשות"):
        TravelAgent(client, REPOSITORY).run(scenario)


def test_planning_state_ties_each_answer_to_its_active_request():
    state = PlanningState(scenario=load("s1"), trace=TraceRecorder("s1"))
    request = state.request("logistics", "propose")
    decision = AgentDecision(
        action="veto", summary="אין מועמד.", payload=None,
        violations=(finding("destination", "אין יעד כשיר."),),
    )
    result = state.accept(request, decision)
    assert (result.scenario_id, result.agent, result.round, result.plan_version) == ("s1", "logistics", 1, 0)
    assert result.request_id == request.request_id
    with pytest.raises(ValueError, match="no longer active"):
        state.accept(request, decision)


def test_trace_recorder_and_validator_report_structural_problems():
    recorder = TraceRecorder("s1")
    first = recorder.record("logistics", "propose", "הצעה ראשונה.", 1)
    second = recorder.record("travel_agent", "approve", "אושר.", 1)
    assert (first.step, second.step) == (1, 2)
    with pytest.raises(ValueError, match="Unknown team agent"):
        recorder.record("ghost", "propose", "סוכן לא מוכר.", 1)
    with pytest.raises(ValueError, match="summary"):
        recorder.record("budget", "approve", "   ", 1)
    trace = recorder.to_list()
    assert validate_trace(trace, "feasible") == []
    assert validate_trace([trace[0]], "feasible") == [
        "trace: מופיע סוכן אחד בלבד, והצוות צריך להיראות ביומן.",
    ]
    assert validate_trace([trace[0], dict(trace[1], step=5)], "feasible") == [
        "trace: הצעד בשורה 2 הוא 5 במקום 2.",
    ]
    assert validate_trace(trace, "infeasible") == ["trace: התוכנית infeasible בלי אירוע escalate."]
    escalated = [*trace, dict(trace[1], step=3, agent="travel_agent", action="escalate")]
    assert "trace: יש escalate בתוכנית feasible." in validate_trace(escalated, "feasible")
    vetoed = [
        trace[0],
        dict(trace[1], step=2, agent="budget", action="veto"),
        dict(trace[1], step=3),
    ]
    assert "trace: יש וטו בתוכנית feasible בלי תיקון." in validate_trace(vetoed, "feasible")
    invalid_action = [trace[0], dict(trace[1], step=2, action="review")]
    assert validate_trace(invalid_action, "feasible") == [
        "trace: הפעולה 'review' בשורה 2 אינה חוקית (מותר: propose, veto, revise, approve, escalate).",
    ]


def test_outputs_are_written_as_a_pair_and_guarded_by_the_plan_identity(tmp_path):
    scenario = load("s1")
    client = StubClient(
        AgentDecision(action="propose", summary="אילת.", payload=choose(scenario)),
        AgentDecision(
            action="propose", summary="מסלול.",
            payload=ItineraryChoice(items=(
                ItineraryItem(activity_id="A-ETH-01", day=date(2027, 3, 8), traveler_ids=PARTY),
            )),
        ),
        budget_approves(),
        lead_approves(),
    )
    run = run_scenario("s1", repository=REPOSITORY, client=client, output_dir=tmp_path)
    assert run.plan_path.name == "trip_plan_s1.json" and run.trace_path.name == "trace_s1.json"
    plan_payload = json.loads(run.plan_path.read_text(encoding="utf-8"))
    trace_payload = json.loads(run.trace_path.read_text(encoding="utf-8"))
    assert plan_payload["scenario_id"] == "s1" and plan_payload["status"] == "feasible"
    assert plan_payload["budget"]["total"] == run.plan.budget.total
    assert [event["step"] for event in trace_payload] == list(range(1, len(trace_payload) + 1))
    assert trace_payload[-1]["action"] == "approve"
    assert check_products(run.plan, run.trace, scenario) == []
    assert check_products(run.plan, trace_payload[:1], scenario) != []

    before = run.plan_path.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="belongs to"):
        save_outputs(run.plan, run.trace, "s2", tmp_path)
    assert run.plan_path.read_text(encoding="utf-8") == before
    assert save_trip_plan(run.plan, tmp_path) == run.plan_path