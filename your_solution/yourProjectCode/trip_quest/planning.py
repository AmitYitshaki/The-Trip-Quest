"""Shared planning state and plan assembly for the lead agent."""

from dataclasses import dataclass, field
from typing import Any

from trip_quest.agents.contracts import ItineraryProposal, LogisticsProposal
from trip_quest.models import (
    AgentDecision,
    AgentName,
    AgentRequest,
    AgentResult,
    AgentTask,
    BudgetBreakdown,
    ConstraintViolation,
    FeasiblePlan,
    Relaxation,
    Scenario,
)
from trip_quest.repository import TravelRepository
from trip_quest.services.budget import calculate_budget
from trip_quest.services.validation import evaluate_wishes
from trip_quest.trace import TraceRecorder


MAX_REQUESTS = 18


@dataclass
class PlanningState:
    """Everything one scenario run knows: the round, the current plan and the evidence."""

    scenario: Scenario
    trace: TraceRecorder
    round: int = 1
    plan_version: int = 0
    logistics: LogisticsProposal | None = None
    itinerary: ItineraryProposal | None = None
    plan: FeasiblePlan | None = None
    reviews: list[AgentResult[Any]] = field(default_factory=list)
    findings: list[ConstraintViolation] = field(default_factory=list)
    history: list[ConstraintViolation] = field(default_factory=list)
    search_status: str | None = None
    relaxes: tuple[Relaxation, ...] = ()
    notes: list[ConstraintViolation] = field(default_factory=list)
    repeated: bool = False
    active: dict[str, AgentRequest[Any]] = field(default_factory=dict)
    results: list[AgentResult[Any]] = field(default_factory=list)
    _counter: int = 0

    def request(
        self, agent: AgentName, task: AgentTask, feedback: tuple[ConstraintViolation, ...] | list = (),
    ) -> AgentRequest[Any]:
        """Open a tracked request so every answer is tied to its scenario, round and version."""
        if self._counter >= MAX_REQUESTS:
            raise ValueError(
                f"תקציב הבקשות ({MAX_REQUESTS}) להרצה נגמר והתכנון טרם הושלם."
            )
        self._counter += 1
        request = AgentRequest(
            scenario_id=self.scenario.scenario_id,
            request_id=f"{self.scenario.scenario_id}-r{self.round}-{self._counter:02d}",
            agent=agent,
            task=task,
            round=self.round,
            plan_version=self.plan_version,
            relaxes=self.relaxes,
            context={"round": self.round, "plan_version": self.plan_version, "agent": agent},
            feedback=tuple(feedback),
        )
        self.active[request.request_id] = request
        return request

    def accept(self, request: AgentRequest[Any], decision: AgentDecision[Any]) -> AgentResult[Any]:
        """Match an answer to its active request and store a safe copy."""
        if request.request_id not in self.active:
            raise ValueError(f"Request {request.request_id} is no longer active")
        result = AgentResult.from_request(request, decision)
        if result.scenario_id != self.scenario.scenario_id:
            raise ValueError("The answer belongs to another scenario")
        if result.round != request.round or result.plan_version != request.plan_version:
            raise ValueError("The answer does not match its request metadata")
        del self.active[request.request_id]
        self.results.append(result)
        return result

    def set_logistics(self, proposal: LogisticsProposal) -> None:
        self.logistics = proposal
        self.plan_version += 1

    def set_itinerary(self, proposal: ItineraryProposal) -> None:
        self.itinerary = proposal
        self.plan_version += 1


def assemble_plan(
    scenario: Scenario,
    logistics: LogisticsProposal,
    itinerary: ItineraryProposal,
    *,
    repository: TravelRepository | None = None,
) -> FeasiblePlan:
    """Combine the approved parts into one priced plan with documented tradeoffs."""
    catalog = repository if repository is not None else TravelRepository()
    draft = FeasiblePlan(
        scenario_id=scenario.scenario_id,
        status="feasible",
        destination=logistics.destination,
        traveler_ids=list(logistics.traveler_ids),
        transport=list(logistics.transport),
        lodging=list(logistics.lodging),
        days=list(itinerary.days),
        documents=list(logistics.documents),
        budget=BudgetBreakdown(total=0),
        tradeoffs=list(itinerary.tradeoffs),
    )
    costs = calculate_budget(draft, scenario, repository=catalog)
    unmet = evaluate_wishes(draft, scenario, repository=catalog)
    unmet_wishes = {(item.traveler_id, item.issue) for item in unmet}
    tradeoffs = [item for item in itinerary.tradeoffs if (item.traveler_id, item.issue) not in unmet_wishes] + unmet
    return draft.model_copy(update={"budget": costs.budget, "tradeoffs": tradeoffs})
