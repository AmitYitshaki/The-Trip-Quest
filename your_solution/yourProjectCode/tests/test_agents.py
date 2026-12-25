import json
from datetime import date, timedelta
from decimal import Decimal

import pytest

from trip_quest import agent_checks
from trip_quest.agents import (
    BudgetAgent,
    ItineraryAgent,
    LogisticsAgent,
    TravelAgent,
    budget_agent,
    itinerary_agent,
    logistics_agent,
    travel_agent,
)
from trip_quest.agents.base import finding
from trip_quest.agents.contracts import (
    DecisionBoard,
    ItineraryChoice,
    ItineraryItem,
    LogisticsChoice,
    NextStep,
    SavingsChoice,
    SavingsOption,
)
from trip_quest.config import STAGE3_AGENTS_DIR
from trip_quest.llm import CallContext, InvalidModelResponse, bedrock_json_schema
from trip_quest.models import ActivitySlot, AgentDecision, DayPlan
from trip_quest.repository import TravelRepository
from trip_quest.services import search
from trip_quest.services.budget import calculate_budget

REPOSITORY = TravelRepository()


def load(scenario_id):
    return REPOSITORY.load_scenario(scenario_id)


class StubClient:
    """Return scripted decisions and record every model call like the real client does."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def generate_structured(self, instructions, context, response_model, max_tokens=4096, *, call_context=None):
        self.calls.append({
            "instructions": instructions,
            "context": context,
            "model": response_model,
            "max_tokens": max_tokens,
            "call_context": call_context,
        })
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def answer(payload, *, action="propose", summary="הצעה.", violations=()):
    return AgentDecision(action=action, summary=summary, payload=payload, violations=tuple(violations))


def menu(scenario, **kwargs):
    return LogisticsAgent(None, REPOSITORY).build_context(scenario, **kwargs)


def choose(context, *, destination="ETH", transport_index=0, room_index=0):
    entry = next(item for item in context["destinations"] if item["destination"] == destination)
    option = entry["transport_options"][transport_index]
    room = entry["room_options"][room_index]
    return LogisticsChoice(
        destination=destination,
        outbound_id=option["outbound_id"],
        inbound_id=option["inbound_id"],
        room_option_id=room["id"],
    )


def logistics_proposal(scenario_id="s2"):
    return agent_checks.feasible_logistics(load(scenario_id), REPOSITORY)


PARTY = ["noa", "dana", "itai", "ran", "yael"]


@pytest.mark.parametrize("payload", [LogisticsChoice, ItineraryChoice, SavingsChoice, NextStep])
def test_decision_contracts_pass_the_native_schema_check(payload):
    assert bedrock_json_schema(AgentDecision[payload].model_json_schema()) is not None


def test_logistics_menu_offers_admissible_candidates_and_rejects_the_rest():
    context = menu(load("s3"))
    assert [entry["destination"] for entry in context["destinations"]] == ["ETH", "LON"]
    rejected = {entry["destination"]: entry["findings"] for entry in context["rejected_destinations"]}
    assert "ATH" in rejected and "2027-06-25" in rejected["ATH"][0]
    eth, lon = context["destinations"]
    assert len(eth["transport_options"]) == 9 and len(lon["transport_options"]) == 4
    assert len(eth["room_options"]) <= logistics_agent.ROOM_MENU_SIZE + 1
    assert all(item["id"].startswith("ETH-") for item in eth["room_options"])
    quiet = [item for item in eth["room_options"] if item["quiet_ok"]]
    assert quiet and all("H-ETH-1" in item["hotels"] for item in quiet)
    assert json.dumps(context, ensure_ascii=False, allow_nan=False)


def test_logistics_propose_derives_bookings_documents_and_sends_the_contract():
    scenario = load("s3")
    context = menu(scenario)
    chosen = choose(context, destination="LON")
    client = StubClient(answer(chosen, summary="לונדון מתאימה, ויש להשלים אישורי כניסה."))
    call = CallContext(scenario_id="s3", agent="logistics", round=1, request_id="req-7")
    decision = LogisticsAgent(client, REPOSITORY).propose(scenario, call_context=call)
    assert decision.action == "propose"
    assert decision.payload.destination == "LON" and decision.payload.traveler_ids == PARTY
    assert [booking.transport_id for booking in decision.payload.transport] == [
        chosen.outbound_id, chosen.inbound_id,
    ]
    assert str(decision.payload.transport[0].date) == "2027-03-21"
    assert str(decision.payload.transport[1].date) == "2027-03-25"
    assert [document.doc_id for document in decision.payload.documents] == ["DOC-UK-ETA"]
    assert decision.payload.documents[0].traveler_ids == PARTY
    assert decision.payload.lodging
    sent = client.calls[0]
    assert sent["instructions"] == logistics_agent.LOGISTICS_INSTRUCTIONS
    assert sent["max_tokens"] == logistics_agent.PROPOSE_MAX_TOKENS == 1200
    assert sent["call_context"] == call
    definitions = sent["model"].model_json_schema()["$defs"]
    assert {"destination", "outbound_id", "inbound_id", "room_option_id"} <= set(
        definitions["LogisticsChoice"]["properties"]
    )


def test_agent_calls_carry_scenario_role_round_and_request_metadata():
    scenario = load("s3")
    client = StubClient(answer(choose(menu(scenario))))
    LogisticsAgent(client, REPOSITORY).propose(scenario)
    call = client.calls[0]["call_context"]
    assert (call.scenario_id, call.agent, call.round) == ("s3", "logistics", 1)
    assert call.request_id.startswith("logistics-")


def test_logistics_propose_vetoes_a_choice_outside_the_menu():
    scenario = load("s3")
    context = menu(scenario)
    bad = choose(context).model_copy(update={"room_option_id": "ETH-R99", "outbound_id": "T-LON-F1"})
    client = StubClient(answer(bad))
    decision = LogisticsAgent(client, REPOSITORY).propose(scenario)
    assert decision.action == "veto" and decision.payload is None
    assert [item.constraint for item in decision.violations] == ["transport", "lodging"]

    wrong_land = choose(context, destination="LON").model_copy(update={"destination": "ETH"})
    client = StubClient(answer(wrong_land))
    decision = LogisticsAgent(client, REPOSITORY).propose(scenario)
    assert decision.action == "veto"
    assert {item.constraint for item in decision.violations} == {"transport", "lodging"}


def test_logistics_propose_reports_proven_infeasibility_without_calling_the_model():
    client = StubClient()
    decision = LogisticsAgent(client, REPOSITORY).propose(load("s4"))
    assert client.calls == []
    assert decision.action == "veto" and decision.payload is None
    assert {item.constraint for item in decision.violations} >= {"abroad_only", "passport", "budget"}
    assert min(int(item.actual) for item in decision.violations if item.constraint == "budget") == 21305


def test_logistics_propose_vetoes_a_combination_that_breaks_the_group_budget():
    scenario = load("s2")
    scenario.group_budget_ils = 9000
    context = menu(scenario)
    eth = context["destinations"][0]
    option = max(eth["transport_options"], key=lambda item: item["price_per_traveler"])
    room = max(eth["room_options"], key=lambda item: item["total"])
    chosen = LogisticsChoice(
        destination="ETH", outbound_id=option["outbound_id"], inbound_id=option["inbound_id"],
        room_option_id=room["id"],
    )
    expected = option["price_per_traveler"] * len(PARTY) + room["total"]
    assert expected > 9000
    client = StubClient(answer(chosen))
    decision = LogisticsAgent(client, REPOSITORY).propose(scenario)
    assert decision.action == "veto"
    overrun, = decision.violations
    assert (overrun.constraint, overrun.expected, overrun.actual) == ("budget", "9000", str(expected))


def test_logistics_review_approves_and_vetoes_with_the_shared_checks():
    scenario = load("s4")
    plan = search.find_feasible_plan(scenario, ["budget"]).plan
    agent = LogisticsAgent(None, REPOSITORY)
    approved = agent.review(plan, scenario, relaxes=["budget"])
    assert approved.action == "approve" and approved.violations == ()

    plan.documents = []
    vetoed = agent.review(plan, scenario, relaxes=["budget"])
    assert vetoed.action == "veto"
    assert {item.constraint for item in vetoed.violations} == {"documents"}
    assert {item.traveler_id for item in vetoed.violations} == set(PARTY)

    stepped = search.find_feasible_plan(load("s4"), ["budget"]).plan
    for stay in stepped.lodging:
        stay.hotel_id = "H-LON-2"
    issues = agent.review(stepped, load("s4"), relaxes=["budget"]).violations
    assert {item.traveler_id for item in issues if item.constraint == "steps"} == {"dana"}


def test_logistics_revise_keeps_the_previous_choice_and_feedback_in_the_context():
    scenario = load("s3")
    context = menu(scenario)
    client = StubClient(answer(choose(context, destination="ETH", room_index=0)))
    agent = LogisticsAgent(client, REPOSITORY)
    proposal = agent.propose(scenario).payload
    feedback = [finding(
        "budget", "העלות האישית של רן חרגה מהתקרה.", traveler_id="ran", expected="6000", actual="6100",
    )]
    client.answers.append(answer(choose(context, destination="ETH", room_index=-1)))
    revised = agent.revise(scenario, proposal, feedback)
    sent = client.calls[1]["context"]
    assert sent["previous"] == {
        "destination": "ETH",
        "transport_ids": [booking.transport_id for booking in proposal.transport],
        "hotel_ids": [stay.hotel_id for stay in proposal.lodging],
    }
    assert sent["feedback"] == [item.model_dump(mode="json", exclude_none=True) for item in feedback]
    assert revised.action == "revise" and revised.payload.destination == "ETH"
    assert revised.payload.lodging != proposal.lodging


def test_logistics_destination_assessment_reports_rules_and_bounds():
    assessments = {
        item.option.destination: item
        for item in LogisticsAgent(None, REPOSITORY).evaluate_destinations(load("s4"))
    }
    assert set(assessments) == {"ETH", "ATH", "LON"}
    assert not assessments["ETH"].admissible
    assert {item.constraint for item in assessments["ETH"].option.findings} == {"abroad_only"}
    assert [(item.traveler_id, item.constraint, item.expected) for item in assessments["ATH"].option.findings] == [
        ("yael", "passport", "2027-06-11"),
    ]
    assert assessments["LON"].admissible and assessments["LON"].bound.total == Decimal(21305)


def test_itinerary_propose_builds_a_saturday_schedule_and_passes_its_own_review():
    scenario = load("s2")
    logistics = logistics_proposal("s2")
    items = [
        ItineraryItem(activity_id="A-ETH-01", day=date(2027, 3, 13), traveler_ids=PARTY),
        ItineraryItem(activity_id="A-ETH-07", day=date(2027, 3, 13), traveler_ids=["itai"]),
    ]
    client = StubClient(answer(ItineraryChoice(items=items), summary="טבע בשבת בבוקר וחיי לילה לאיתי בערב."))
    agent = ItineraryAgent(client, REPOSITORY)
    decision = agent.propose(scenario, logistics)
    assert decision.action == "propose" and decision.violations == ()
    assert len(decision.payload.days) == 5
    saturday = next(day for day in decision.payload.days if day.date == date(2027, 3, 13))
    assert [(slot.activity_id, slot.start, slot.traveler_ids) for slot in saturday.items] == [
        ("A-ETH-01", "08:30", PARTY),
        ("A-ETH-07", "20:30", ["itai"]),
    ]
    assert decision.payload.tradeoffs == []
    assert agent.review(decision.payload.days, scenario, logistics).action == "approve"
    sent = client.calls[0]
    assert sent["instructions"] == itinerary_agent.ITINERARY_INSTRUCTIONS
    assert sent["max_tokens"] == itinerary_agent.PROPOSE_MAX_TOKENS == 2000
    context = sent["context"]
    assert context["destination"] == "ETH" and len(context["activities"]) == 10
    windows = {entry["date"]: entry["windows"] for entry in context["windows"]}
    assert windows["2027-03-11"]["noa"]["start"] == "13:30"
    assert windows["2027-03-15"]["noa"]["end"] == "08:00"
    assert windows["2027-03-13"]["dana"] == {"start": "00:00", "end": "24:00"}
    saturday_activity = next(item for item in context["activities"] if item["id"] == "A-ETH-07")
    assert saturday_activity["hours"]["2027-03-13"] == "20:30-23:30"
    assert context["current_costs"]["spent_before_activities"] == 10800
    assert context["current_costs"]["remaining_for_activities"] == 17500 - 10800


def test_itinerary_propose_reports_an_activity_that_cannot_be_placed():
    scenario = load("s2")
    client = StubClient(answer(
        ItineraryChoice(items=[ItineraryItem(activity_id="A-ETH-02", day=date(2027, 3, 15), traveler_ids=["noa"])]),
        summary="ג'יפים ביום האחרון.",
    ))
    decision = ItineraryAgent(client, REPOSITORY).propose(scenario, logistics_proposal("s2"))
    assert decision.action == "propose"
    issue, = decision.violations
    assert (issue.constraint, issue.item_id, issue.traveler_id) == ("activity", "A-ETH-02", "noa")
    assert "לא שובצה" in issue.message


def test_itinerary_propose_vetoes_unknown_city_travelers_and_days():
    scenario = load("s2")
    items = [
        ItineraryItem(activity_id="A-LON-01", day=None, traveler_ids=["noa"]),
        ItineraryItem(activity_id="A-ETH-01", day=None, traveler_ids=["ghost"]),
        ItineraryItem(activity_id="A-ETH-01", day=date(2027, 4, 1), traveler_ids=["noa"]),
    ]
    client = StubClient(answer(ItineraryChoice(items=items)))
    decision = ItineraryAgent(client, REPOSITORY).propose(scenario, logistics_proposal("s2"))
    assert decision.action == "veto"
    assert [item.constraint for item in decision.violations] == ["activity", "traveler", "days"]


def test_itinerary_review_vetoes_closed_activities_missing_days_and_overlaps():
    scenario = load("s2")
    logistics = logistics_proposal("s2")
    days = [DayPlan(date=date(2027, 3, 11) + timedelta(days=offset), items=[]) for offset in range(5)]
    days[1].items = [
        ActivitySlot(activity_id="A-ETH-02", start="08:00", end="13:00", traveler_ids=["noa"]),
        ActivitySlot(activity_id="A-ETH-06", start="12:30", end="14:00", traveler_ids=["noa"]),
    ]
    days[2].items = [ActivitySlot(activity_id="A-ETH-02", start="10:00", end="15:00", traveler_ids=["noa"])]
    decision = ItineraryAgent(None, REPOSITORY).review(days[:4], scenario, logistics)
    assert decision.action == "veto"
    constraints = {item.constraint for item in decision.violations}
    assert {"days", "overlap", "activity"} <= constraints


def test_itinerary_revise_forwards_the_previous_items_and_feedback():
    scenario = load("s2")
    logistics = logistics_proposal("s2")
    client = StubClient(answer(ItineraryChoice(items=[
        ItineraryItem(activity_id="A-ETH-01", day=date(2027, 3, 13), traveler_ids=PARTY),
    ])))
    agent = ItineraryAgent(client, REPOSITORY)
    proposal = agent.propose(scenario, logistics).payload
    feedback = [finding("steps", "במקום המצפה התת־ימי יש 40 מדרגות.", traveler_id="dana", item_id="A-ETH-03")]
    client.answers.append(answer(ItineraryChoice(items=[
        ItineraryItem(activity_id="A-ETH-01", day=date(2027, 3, 13), traveler_ids=PARTY),
        ItineraryItem(activity_id="A-ETH-08", day=date(2027, 3, 14), traveler_ids=PARTY),
    ])))
    revised = agent.revise(scenario, logistics, proposal, feedback)
    context = client.calls[1]["context"]
    assert context["previous_items"] == [
        {"activity_id": "A-ETH-01", "day": "2027-03-13", "traveler_ids": PARTY},
    ]
    assert context["feedback"] == [item.model_dump(mode="json", exclude_none=True) for item in feedback]
    booked = [slot.activity_id for day in revised.payload.days for slot in day.items]
    assert booked == ["A-ETH-01", "A-ETH-08"]


def test_budget_review_vetoes_ran_overrun_inside_the_group_budget():
    scenario = load("s2")
    plan = agent_checks.ran_cap_plan(scenario, REPOSITORY)
    costs = calculate_budget(plan, scenario, repository=REPOSITORY)
    suggestion = SavingsOption(
        kind="lodging", current_id="H-ETH-1", replacement_id="H-ETH-2", reason="מלון זול יותר.",
    )
    client = StubClient(answer(
        SavingsChoice(suggestions=[suggestion]), action="veto",
        summary="רן חורג מהתקרה האישית שלו.", violations=[finding("budget", "חריגה אישית.", traveler_id="ran")],
    ))
    decision = BudgetAgent(client, REPOSITORY).review(plan, scenario)
    assert decision.action == "veto"
    assert [(item.constraint, item.traveler_id, item.expected, item.actual) for item in decision.violations] == [
        ("budget", "ran", "3200", "3325"),
    ]
    assert decision.payload.costs == costs and costs.budget.total == 16715
    assert decision.payload.savings == [suggestion]
    sent = client.calls[0]
    assert sent["instructions"] == budget_agent.BUDGET_INSTRUCTIONS
    assert sent["max_tokens"] == budget_agent.REVIEW_MAX_TOKENS == 600
    context = sent["context"]
    assert (context["total"], context["group_budget_ils"]) == (16715, 17500)
    assert {"id": "ran", "name": "רן", "cap_ils": 3200, "total": 3325} in context["per_traveler"]
    assert context["findings"][0]["actual"] == "3325"


def test_budget_review_approves_a_plan_within_caps_even_if_the_model_objects():
    scenario = load("s2")
    plan = search.find_feasible_plan(scenario, repository=REPOSITORY).plan
    client = StubClient(answer(
        SavingsChoice(suggestions=[]), action="veto", summary="המחיר נראה גבוה.",
        violations=[finding("budget", "נראה יקר מדי.", expected="0", actual="1")],
    ))
    decision = BudgetAgent(client, REPOSITORY).review(plan, scenario)
    assert decision.action == "approve" and decision.violations == ()
    assert decision.payload.costs.budget.total == plan.budget.total == 12515


def test_budget_review_keeps_the_evidence_when_the_model_approves_an_overrun():
    scenario = load("s2")
    plan = agent_checks.ran_cap_plan(scenario, REPOSITORY)
    client = StubClient(answer(SavingsChoice(suggestions=[]), action="approve", summary="הכול תקין."))
    decision = BudgetAgent(client, REPOSITORY).review(plan, scenario)
    assert decision.action == "veto"
    assert [item.traveler_id for item in decision.violations] == ["ran"]


def test_budget_review_reports_a_plan_that_cannot_be_priced():
    scenario = load("s2")
    plan = search.find_feasible_plan(scenario, repository=REPOSITORY).plan
    plan.lodging[0].hotel_id = "H-ETH-9"
    client = StubClient()
    decision = BudgetAgent(client, REPOSITORY).review(plan, scenario)
    assert client.calls == []
    assert decision.action == "veto" and decision.violations[0].constraint == "budget"


def test_budget_savings_keep_only_priced_catalog_replacements():
    scenario = load("s2")
    plan = search.find_feasible_plan(scenario, repository=REPOSITORY).plan
    costs = calculate_budget(plan, scenario, repository=REPOSITORY)
    context = BudgetAgent(None, REPOSITORY).build_context(plan, scenario, costs)
    candidates = context["candidates"]
    assert {"lodging", "activity"} <= {item["kind"] for item in candidates}
    valid = next(item for item in candidates if item["kind"] == "lodging")
    offered = [
        SavingsOption(
            kind=valid["kind"], current_id=valid["current_id"],
            replacement_id=valid["replacement_id"], reason="החלפה זולה יותר.",
        ),
        SavingsOption(
            kind="lodging", current_id=valid["current_id"], replacement_id="H-XXX-9",
            reason="מלון שלא קיים בקטלוג.",
        ),
    ]
    client = StubClient(answer(SavingsChoice(suggestions=offered), action="approve", summary="אפשר לחסוך בלינה."))
    decision = BudgetAgent(client, REPOSITORY).suggest_savings(plan, scenario, [])
    assert decision.action == "revise"
    assert decision.payload.suggestions == offered[:1]
    assert decision.summary == f"אפשר לחסוך בלינה. (חיסכון פוטנציאלי: {valid['saving']} ₪)"

    client = StubClient(answer(SavingsChoice(suggestions=[offered[1]])))
    nothing = BudgetAgent(client, REPOSITORY).suggest_savings(plan, scenario, [])
    assert nothing.action == "approve" and nothing.payload.suggestions == []


def test_lead_agent_asks_the_responsible_agent_to_fix_a_veto():
    scenario = load("s2")
    board = agent_checks.veto_board(scenario)
    findings = agent_checks.vetoed_findings(scenario, REPOSITORY)
    step = NextStep(target="itinerary", instruction="החלף לדנה פעילות עם עד 10 מדרגות.")
    client = StubClient(AgentDecision(action="revise", summary="נדרש תיקון במסלול.", payload=step))
    call = CallContext(scenario_id="s2", agent="travel_agent", round=1, request_id="lead-1")
    decision = TravelAgent(client, REPOSITORY).decide_next_action(board, findings, call_context=call)
    assert decision.action == "revise" and decision.payload.target == "itinerary"
    sent = client.calls[0]
    assert sent["instructions"] == travel_agent.TRAVEL_AGENT_INSTRUCTIONS
    assert sent["max_tokens"] == travel_agent.DECIDE_MAX_TOKENS == 768
    assert sent["call_context"] == call
    assert sent["context"]["board"]["vetoed_by"] == ["itinerary"]
    assert sent["context"]["findings"] == [item.model_dump(mode="json", exclude_none=True) for item in findings]
    assert len(sent["context"]["scenario"]["travelers"]) == 5


def test_lead_agent_turns_an_approval_with_open_findings_into_a_targeted_revision():
    scenario = load("s2")
    board = agent_checks.veto_board(scenario)
    findings = agent_checks.vetoed_findings(scenario, REPOSITORY)
    client = StubClient(AgentDecision(action="approve", summary="הכול נראה תקין."))
    decision = TravelAgent(client, REPOSITORY).decide_next_action(board, findings)
    assert decision.action == "revise" and decision.payload.target == "itinerary"
    assert "40" in decision.payload.instruction
    assert decision.violations == tuple(findings)

    clean_board = board.model_copy(update={"vetoed_by": [], "approved_by": ["logistics", "itinerary", "budget"]})
    client = StubClient(AgentDecision(action="approve", summary="התוכנית מאושרת."))
    approved = TravelAgent(client, REPOSITORY).decide_next_action(clean_board, [])
    assert approved.action == "approve" and approved.summary == "התוכנית מאושרת."


def test_lead_agent_escalates_with_one_clear_question():
    board = DecisionBoard(
        scenario_id="s4", round=3, plan_version=3, destination="LON",
        proposed_by=["logistics", "itinerary", "budget"], approved_by=["logistics", "itinerary"],
        search_status="infeasible", relaxes=[],
    )
    step = NextStep(target="human", instruction="להגדיל את התקציב ב-4,305 ₪ או לצמצם את הקבוצה?")
    client = StubClient(AgentDecision(action="escalate", summary="אין פתרון בתוך התקציב.", payload=step))
    decision = TravelAgent(client, REPOSITORY).decide_next_action(board, [])
    assert decision.action == "escalate" and decision.payload.target == "human"
    assert decision.payload.instruction.startswith("להגדיל")
    context = client.calls[0]["context"]
    assert context["board"]["search_status"] == "infeasible" and context["findings"] == []


def test_lead_agent_treats_a_proposal_as_a_targeted_revision():
    board = agent_checks.veto_board(load("s2"))
    step = NextStep(target="budget", instruction="חשב מחדש את עלות הלינה.")
    client = StubClient(AgentDecision(action="propose", summary="אבקש תיקון בתקציב.", payload=step))
    decision = TravelAgent(client, REPOSITORY).decide_next_action(board, [])
    assert decision.action == "revise" and decision.payload.target == "budget"


@pytest.mark.parametrize("action, payload", [
    ("revise", NextStep(target="itinerary")),
    ("revise", NextStep()),
    ("revise", NextStep(target="human", instruction="שאלה")),
    ("escalate", NextStep(target="human")),
    ("escalate", NextStep(target="budget", instruction="לבדוק מחדש")),
    ("escalate", NextStep(instruction="שאלה בלי יעד")),
])
def test_lead_agent_rejects_incomplete_decisions(action, payload):
    board = agent_checks.veto_board(load("s2"))
    client = StubClient(AgentDecision(action=action, summary="החלטה.", payload=payload))
    with pytest.raises(InvalidModelResponse):
        TravelAgent(client, REPOSITORY).decide_next_action(board, [])


@pytest.mark.parametrize("agent, scenario_id", sorted(agent_checks.DEFAULT_SCENARIOS.items()))
def test_isolated_check_inputs_are_reproducible(tmp_path, agent, scenario_id):
    first, _ = agent_checks.prepare_check(agent, load(scenario_id), REPOSITORY)
    second, _ = agent_checks.prepare_check(agent, load(scenario_id), REPOSITORY)
    assert first == second
    input_path, output_path = agent_checks.save_check(agent, first, None, tmp_path / "check")
    assert output_path is None
    assert json.loads(input_path.read_text(encoding="utf-8")) == first


def test_saved_outputs_are_the_agent_decision(tmp_path):
    decision = AgentDecision(action="approve", summary="תקין.", payload=NextStep())
    input_path, output_path = agent_checks.save_check(
        "travel", {"scenario_id": "s2"}, decision, tmp_path / "travel-agent",
    )
    assert input_path.name == "test_input.json" and output_path.name == "test_output.json"
    assert json.loads(output_path.read_text(encoding="utf-8")) == {
        "action": "approve", "summary": "תקין.", "payload": {}, "violations": [], "suggestions": [],
    }


@pytest.mark.parametrize("directory, prompt", [
    ("logistics-agent", logistics_agent.LOGISTICS_INSTRUCTIONS),
    ("itinerary-agent", itinerary_agent.ITINERARY_INSTRUCTIONS),
    ("budget-agent", budget_agent.BUDGET_INSTRUCTIONS),
    ("travel-agent", travel_agent.TRAVEL_AGENT_INSTRUCTIONS),
])
def test_agent_docs_embed_the_prompts_used_by_the_code(directory, prompt):
    document = (STAGE3_AGENTS_DIR / directory / "agent.md").read_text(encoding="utf-8")
    assert prompt.strip() in document.replace("\r\n", "\n")