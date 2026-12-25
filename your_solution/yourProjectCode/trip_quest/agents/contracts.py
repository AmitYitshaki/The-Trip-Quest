"""Compact decision contracts shared by the specialist agents.

The models the language model returns are deliberately small: they name catalog
IDs and one action, and the code derives documents, time windows, schedules and
prices from them. Every payload model here is a closed object, so the Bedrock
Structured Outputs schema check accepts it and a single response is enough.
"""

from datetime import date
from typing import Literal

from pydantic import Field

from trip_quest.models import (
    AgentName,
    CostSummary,
    DayPlan,
    Destination,
    DocumentRequirement,
    Identifier,
    Lodging,
    NonBlank,
    NonNegativeInt,
    PlanningRound,
    Relaxation,
    Tradeoff,
    TransportBooking,
    TravelerIds,
    TravelModel,
)


class LogisticsChoice(TravelModel):
    """The logistics proposal the model returns: catalog IDs it selected."""

    destination: Destination
    outbound_id: Identifier
    inbound_id: Identifier
    room_option_id: Identifier


class LogisticsProposal(TravelModel):
    """The derived logistics part of a plan, ready for the lead agent to assemble."""

    destination: Destination
    traveler_ids: TravelerIds
    transport: list[TransportBooking]
    lodging: list[Lodging]
    documents: list[DocumentRequirement]


class ItineraryItem(TravelModel):
    """One activity the model asks to schedule; the code fixes the exact hours."""

    activity_id: Identifier
    day: date | None = None
    traveler_ids: TravelerIds


class ItineraryChoice(TravelModel):
    """The itinerary proposal the model returns."""

    items: list[ItineraryItem]


class ItineraryProposal(TravelModel):
    """The derived itinerary with validated hours and documented tradeoffs."""

    days: list[DayPlan]
    tradeoffs: list[Tradeoff]


class SavingsOption(TravelModel):
    """A concrete replacement the model recommends, with catalog IDs only."""

    kind: Literal["transport", "lodging", "activity"]
    current_id: Identifier
    replacement_id: Identifier
    reason: NonBlank


class SavingsChoice(TravelModel):
    """The savings suggestions the budget model returns."""

    suggestions: list[SavingsOption]


class BudgetAdvice(TravelModel):
    """The budget model's suggestions alongside the calculation the code attached."""

    costs: CostSummary
    savings: list[SavingsOption]


class DecisionBoard(TravelModel):
    """Compact state the lead agent sees before choosing the next step."""

    scenario_id: Identifier
    round: PlanningRound
    plan_version: NonNegativeInt
    destination: Destination | None = None
    proposed_by: list[AgentName] = Field(default_factory=list)
    approved_by: list[AgentName] = Field(default_factory=list)
    vetoed_by: list[AgentName] = Field(default_factory=list)
    search_status: Literal["feasible", "infeasible", "incomplete"] | None = None
    relaxes: list[Relaxation] = Field(default_factory=list)


class NextStep(TravelModel):
    """What the lead agent asks for: a targeted revision, approval or a human question.

    ``target="human"`` means the instruction is the single question for Noa, so the
    contract keeps only two optional fields and still fits the native output schema.
    """

    target: Literal["logistics", "itinerary", "budget", "human"] | None = None
    instruction: NonBlank | None = None
