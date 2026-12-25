"""Deterministic inputs for the isolated stage-3 agent checks."""

import json
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from trip_quest.agents.budget_agent import BudgetAgent
from trip_quest.agents.contracts import DecisionBoard, LogisticsProposal
from trip_quest.agents.itinerary_agent import ItineraryAgent
from trip_quest.agents.logistics_agent import LogisticsAgent
from trip_quest.agents.travel_agent import TravelAgent
from trip_quest.config import STAGE3_AGENTS_DIR
from trip_quest.llm import LLMClient
from trip_quest.models import (
    AgentDecision,
    BudgetBreakdown,
    ConstraintViolation,
    FeasiblePlan,
    Scenario,
)
from trip_quest.repository import TravelRepository
from trip_quest.services import search
from trip_quest.services.budget import calculate_budget, check_budget
from trip_quest.services.eligibility import check_accessibility, required_documents
from trip_quest.services.scheduling import ActivityRequest, build_schedule


AGENT_DIRECTORIES = {
    "logistics": "logistics-agent",
    "itinerary": "itinerary-agent",
    "budget": "budget-agent",
    "travel": "travel-agent",
}
DEFAULT_SCENARIOS = {"logistics": "s3", "itinerary": "s2", "budget": "s2", "travel": "s2"}


def feasible_logistics(scenario: Scenario, repository: TravelRepository) -> LogisticsProposal:
    """The logistics part of the best feasible plan, used as a realistic itinerary input."""
    result = search.find_feasible_plan(scenario, repository=repository)
    if result.plan is None:
        raise ValueError(f"Scenario {scenario.scenario_id} has no feasible plan for a logistics check")
    plan = result.plan
    return LogisticsProposal(
        destination=plan.destination,
        traveler_ids=list(plan.traveler_ids or [traveler.id for traveler in scenario.travelers]),
        transport=list(plan.transport),
        lodging=list(plan.lodging),
        documents=list(plan.documents),
    )


def ran_cap_plan(scenario: Scenario, repository: TravelRepository) -> FeasiblePlan:
    """An ETH plan within the group budget where Ran alone crosses his personal cap."""
    party = [traveler.id for traveler in scenario.travelers]
    pair = search.enumerate_transport_options(scenario, "ETH", repository=repository)[0]
    room = next(
        option for option in search.enumerate_room_options(scenario, "ETH", repository=repository)
        if option.label == "H-ETH-1"
        and all(booking.room_type == "single" for stay in option.stays for booking in stay.rooms)
    )
    requests = [
        ActivityRequest("A-ETH-02", tuple(party), scenario.trip.start_date + timedelta(days=1)),
        ActivityRequest("A-ETH-01", tuple(party), scenario.trip.start_date + timedelta(days=2)),
        ActivityRequest("A-ETH-04", tuple(party), None),
        ActivityRequest("A-ETH-06", tuple(party), None),
        ActivityRequest("A-ETH-07", ("itai",), None),
        ActivityRequest("A-ETH-08", tuple(party), None),
    ]
    bookings = pair.bookings(scenario)
    schedule = build_schedule(
        scenario, bookings, traveler_ids=party, requests=requests, repository=repository,
    )
    draft = FeasiblePlan(
        scenario_id=scenario.scenario_id,
        status="feasible",
        destination="ETH",
        traveler_ids=party,
        transport=bookings,
        lodging=list(room.stays),
        days=schedule.days,
        documents=required_documents("ETH", party, repository=repository),
        budget=BudgetBreakdown(total=0),
        tradeoffs=list(schedule.tradeoffs),
    )
    costs = calculate_budget(draft, scenario, repository=repository)
    return draft.model_copy(update={"budget": costs.budget})


def veto_board(scenario: Scenario) -> DecisionBoard:
    """A round-one board where the itinerary was vetoed after logistics and budget approved."""
    return DecisionBoard(
        scenario_id=scenario.scenario_id,
        round=1,
        plan_version=1,
        destination="ETH",
        proposed_by=["logistics", "itinerary", "budget"],
        approved_by=["logistics", "budget"],
        vetoed_by=["itinerary"],
    )


def vetoed_findings(scenario: Scenario, repository: TravelRepository) -> list[ConstraintViolation]:
    """A real accessibility finding: Dana cannot climb the 40 steps of A-ETH-03."""
    traveler = next(traveler for traveler in scenario.travelers if traveler.id == "dana")
    return check_accessibility(traveler, repository.get_activity("A-ETH-03"))


def check_directory(agent: str, root: Path = STAGE3_AGENTS_DIR) -> Path:
    """The stage-3 folder of one agent."""
    return Path(root) / AGENT_DIRECTORIES[agent]


def prepare_check(
    agent: str, scenario: Scenario, repository: TravelRepository
) -> tuple[dict[str, Any], Callable[[LLMClient], AgentDecision[Any]]]:
    """Return the exact model context and a callable that runs the real agent on it."""
    if agent == "logistics":
        context = LogisticsAgent(None, repository).build_context(scenario)
        return context, lambda client: LogisticsAgent(client, repository).propose(scenario)
    if agent == "itinerary":
        logistics = feasible_logistics(scenario, repository)
        context = ItineraryAgent(None, repository).build_context(scenario, logistics)
        return context, lambda client: ItineraryAgent(client, repository).propose(scenario, logistics)
    if agent == "budget":
        plan = ran_cap_plan(scenario, repository)
        costs = calculate_budget(plan, scenario, repository=repository)
        findings = check_budget(costs, scenario)
        context = BudgetAgent(None, repository).build_context(plan, scenario, costs, findings)
        return context, lambda client: BudgetAgent(client, repository).review(plan, scenario)
    if agent == "travel":
        board = veto_board(scenario)
        findings = vetoed_findings(scenario, repository)
        context = TravelAgent(None, repository).build_context(board, findings)
        return context, lambda client: TravelAgent(client, repository).decide_next_action(board, findings)
    raise ValueError(f"Unknown agent: {agent!r}")


def save_check(
    agent: str, context: dict[str, Any], decision: AgentDecision[Any] | None, directory: Path
) -> tuple[Path, Path | None]:
    """Write the real input and, when the model was called, the real output."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    input_path = directory / "test_input.json"
    input_path.write_text(
        json.dumps(context, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8",
    )
    if decision is None:
        return input_path, None
    output_path = directory / "test_output.json"
    output_path.write_text(
        json.dumps(decision.model_dump(mode="json", exclude_none=True), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return input_path, output_path