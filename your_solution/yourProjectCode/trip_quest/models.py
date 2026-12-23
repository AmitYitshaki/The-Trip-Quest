"""Typed input, travel-world data, and output contracts for The Trip Quest."""

from datetime import date as Date
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


Destination = Literal["ETH", "ATH", "LON"]
Location = Literal["TLV", "ETH", "ATH", "LON"]
Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
Direction = Literal["outbound", "return"]
RoomType = Literal["single", "double"]
Relaxation = Literal["budget", "passport", "abroad_only", "everyone_travels"]
TraceAction = Literal["propose", "veto", "revise", "approve", "escalate"]
AgentName = Literal["travel_agent", "logistics", "itinerary", "budget"]
AgentTask = Literal["propose", "review", "revise", "decide"]
PlanningRound = Annotated[int, Field(ge=1, le=3)]
TimeOfDay = Annotated[str, StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
Money = Annotated[int | float, Field(ge=0)]
NonNegativeInt = Annotated[int, Field(ge=0)]
PositiveInt = Annotated[int, Field(gt=0)]


class TravelModel(BaseModel):
    model_config = ConfigDict(extra="forbid", serialize_by_alias=True)


class Traveler(TravelModel):
    id: str
    name: str
    passport_expires: Date
    max_steps: NonNegativeInt | None
    dietary: str | None
    personal_budget_ils: Money | None
    wishes: list[str]
    notes: str


class TripDates(TravelModel):
    start_date: Date
    end_date: Date
    origin: Location
    note: str

    @model_validator(mode="after")
    def validate_dates(self) -> "TripDates":
        if self.end_date < self.start_date:
            raise ValueError("The trip end date precedes its start date")
        return self


class Scenario(TravelModel):
    scenario_id: str
    title: str
    story: str
    today: Date
    trip: TripDates
    group_budget_ils: Money
    abroad_only: bool
    currency: Literal["ILS"]
    destinations_allowed: list[Destination] = Field(min_length=1)
    travelers: list[Traveler] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_travelers(self) -> "Scenario":
        ids = [traveler.id for traveler in self.travelers]
        if len(ids) != len(set(ids)):
            raise ValueError("The scenario contains duplicate traveler IDs")
        return self


class TransportOption(TravelModel):
    id: str
    direction: Direction
    city: Destination
    from_city: Location = Field(alias="from")
    to: Location
    mode: Literal["flight", "bus"]
    depart: TimeOfDay
    arrive: TimeOfDay
    price_pp: Money
    days: list[Weekday]
    name: str


class Hotel(TravelModel):
    id: str
    city: Destination
    name: str
    stars: NonNegativeInt
    steps: NonNegativeInt
    elevator: bool
    quiet: bool
    room_price_per_night: dict[RoomType, Money]
    notes: str


class Activity(TravelModel):
    id: str
    city: Destination
    name: str
    category: Literal["nature", "culture", "relax", "nightlife", "food"]
    price_pp: Money
    duration_min: PositiveInt
    days: list[Weekday]
    open: TimeOfDay
    close: TimeOfDay
    hours_override: dict[Weekday, tuple[TimeOfDay, TimeOfDay]]
    steps: NonNegativeInt
    quiet: bool
    vegetarian_ok: bool | None
    notes: str


class PassportRule(TravelModel):
    type: Literal["schengen", "valid_through_stay"]
    min_validity_months_after_departure: NonNegativeInt | None = None
    note: str


class DestinationRules(TravelModel):
    name: str
    country: str
    abroad: bool
    transfer_min: NonNegativeInt
    local_transport_pp_per_day: Money
    passport: PassportRule | None
    documents: list[str]


class DocumentRule(TravelModel):
    name: str
    fee_pp_ils: Money
    per_traveler: bool
    note: str


class TimingRules(TravelModel):
    flight_checkin_buffer_min: NonNegativeInt
    bus_buffer_min: NonNegativeInt
    note: str


class WorldRules(TravelModel):
    world_version: str
    currency: Literal["ILS"]
    note: str
    time_format: str
    days: dict[Weekday, str]
    room_types: dict[RoomType, PositiveInt]
    shabbat: str
    costs: dict[str, str]
    timing: TimingRules
    destinations: dict[Destination, DestinationRules]
    documents: dict[str, DocumentRule]
    step_rule: str


class TransportBooking(TravelModel):
    transport_id: str
    date: Date
    traveler_ids: list[str] = Field(min_length=1)


class RoomBooking(TravelModel):
    room_type: RoomType
    traveler_ids: list[str] = Field(min_length=1)


class Lodging(TravelModel):
    hotel_id: str
    check_in: Date
    check_out: Date
    rooms: list[RoomBooking] = Field(min_length=1)


class ActivitySlot(TravelModel):
    activity_id: str
    start: TimeOfDay
    end: TimeOfDay
    traveler_ids: list[str] = Field(min_length=1)


class DayPlan(TravelModel):
    date: Date
    items: list[ActivitySlot]


class DocumentRequirement(TravelModel):
    doc_id: str
    traveler_ids: list[str] = Field(min_length=1)


class BudgetCategories(TravelModel):
    transport: Money = 0
    lodging: Money = 0
    activities: Money = 0
    documents: Money = 0
    local_transport: Money = 0


class BudgetBreakdown(TravelModel):
    total: Money
    by_category: BudgetCategories | None = None


class CostSummary(TravelModel):
    budget: BudgetBreakdown
    per_traveler: dict[str, Money]


class Tradeoff(TravelModel):
    traveler_id: str | None = None
    issue: str
    decision: str
    reason: str


class PlanDetails(TravelModel):
    destination: Destination
    traveler_ids: list[str] | None = None
    transport: list[TransportBooking]
    lodging: list[Lodging]
    days: list[DayPlan]
    documents: list[DocumentRequirement] = Field(default_factory=list)
    budget: BudgetBreakdown
    tradeoffs: list[Tradeoff] = Field(default_factory=list)


class FeasiblePlan(PlanDetails):
    scenario_id: str
    status: Literal["feasible"]


class AlternativePlan(PlanDetails):
    scenario_id: str | None = None
    status: Literal["feasible"] = "feasible"
    relaxes: list[Relaxation] = Field(min_length=1)


class InfeasiblePlan(TravelModel):
    scenario_id: str
    status: Literal["infeasible"]
    violated_constraints: list[str] = Field(min_length=1)
    question_for_human: str = Field(min_length=1)
    alternatives: list[AlternativePlan] = Field(min_length=2)


TripPlan = Annotated[FeasiblePlan | InfeasiblePlan, Field(discriminator="status")]


class ConstraintViolation(TravelModel):
    constraint: str = Field(min_length=1)
    message: str = Field(min_length=1)
    traveler_id: str | None = None
    item_id: str | None = None
    date: Date | None = None
    expected: str | None = None
    actual: str | None = None


class RevisionSuggestion(TravelModel):
    target_agent: AgentName
    constraint: str = Field(min_length=1)
    message: str = Field(min_length=1)
    item_id: str | None = None
    replacement_id: str | None = None


Context = TypeVar("Context")
Payload = TypeVar("Payload")


class AgentRequest(TravelModel, Generic[Context]):
    scenario_id: str = Field(min_length=1)
    request_id: str = Field(min_length=1)
    agent: AgentName
    task: AgentTask
    round: PlanningRound
    plan_version: NonNegativeInt
    relaxes: list[Relaxation] = Field(default_factory=list)
    context: Context
    feedback: list[ConstraintViolation] = Field(default_factory=list)
    suggestions: list[RevisionSuggestion] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_task(self) -> "AgentRequest[Context]":
        if (self.task == "decide") != (self.agent == "travel_agent"):
            raise ValueError("The decide task belongs to the travel agent")
        return self


class AgentDecision(TravelModel, Generic[Payload]):
    """Decision content returned by a model before adding trusted request metadata."""

    action: TraceAction
    summary: str = Field(min_length=1)
    payload: Payload | None = None
    violations: list[ConstraintViolation] = Field(default_factory=list)
    suggestions: list[RevisionSuggestion] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_action(self) -> "AgentDecision[Payload]":
        if self.action in ("propose", "revise") and self.payload is None:
            raise ValueError("A proposal or revision requires a payload")
        if self.action == "veto" and not self.violations:
            raise ValueError("A veto requires at least one constraint violation")
        if self.action == "approve" and self.violations:
            raise ValueError("An approval cannot contain unresolved violations")
        return self


class AgentResult(AgentDecision[Payload], Generic[Payload]):
    """A decision associated with the request and plan version it evaluated."""

    scenario_id: str = Field(min_length=1)
    request_id: str = Field(min_length=1)
    agent: AgentName
    round: PlanningRound
    plan_version: NonNegativeInt

    @model_validator(mode="after")
    def validate_escalation(self) -> "AgentResult[Payload]":
        if self.action == "escalate" and self.agent != "travel_agent":
            raise ValueError("Only the travel agent can escalate to the human")
        return self

    @classmethod
    def from_request(
        cls, request: AgentRequest, decision: AgentDecision[Payload]
    ) -> "AgentResult[Payload]":
        allowed_actions = {
            "propose": ("propose", "veto"),
            "review": ("approve", "veto"),
            "revise": ("revise", "veto"),
            "decide": ("propose", "revise", "veto", "approve", "escalate"),
        }
        if decision.action not in allowed_actions[request.task]:
            raise ValueError(f"Action {decision.action!r} is invalid for task {request.task!r}")
        return cls(
            scenario_id=request.scenario_id,
            request_id=request.request_id,
            agent=request.agent,
            round=request.round,
            plan_version=request.plan_version,
            action=decision.action,
            summary=decision.summary,
            payload=decision.payload,
            violations=decision.violations,
            suggestions=decision.suggestions,
        )


class TraceEvent(TravelModel):
    step: PositiveInt
    agent: str
    action: TraceAction
    summary: str
    round: PlanningRound
