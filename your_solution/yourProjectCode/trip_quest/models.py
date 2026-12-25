"""Typed input, travel-world data, and output contracts for The Trip Quest."""

from copy import deepcopy
from datetime import date as Date
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)


Destination = Literal["ETH", "ATH", "LON"]
Location = Literal["TLV", "ETH", "ATH", "LON"]
Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
Direction = Literal["outbound", "return"]
RoomType = Literal["single", "double"]
Relaxation = Literal["budget", "passport", "abroad_only", "everyone_travels"]
TraceAction = Literal["propose", "veto", "revise", "approve", "escalate"]
AgentName = Literal["travel_agent", "logistics", "itinerary", "budget"]
AgentTask = Literal["propose", "review", "revise", "decide"]
PlanningRound = Annotated[int, Field(strict=True, ge=1, le=3)]
TimeOfDay = Annotated[str, StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
Identifier = Annotated[str, StringConstraints(min_length=1, pattern=r"^\S+$")]
NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Money = Annotated[StrictInt | Annotated[float, Field(strict=True, allow_inf_nan=False)], Field(ge=0)]
NonNegativeInt = Annotated[int, Field(strict=True, ge=0)]
PositiveInt = Annotated[int, Field(strict=True, gt=0)]


def unique_ids(ids: list[str]) -> list[str]:
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate identifiers are not allowed")
    return ids


TravelerIds = Annotated[list[Identifier], Field(min_length=1), AfterValidator(unique_ids)]
Relaxations = Annotated[list[Relaxation], Field(min_length=1), AfterValidator(unique_ids)]


class TravelModel(BaseModel):
    model_config = ConfigDict(extra="forbid", serialize_by_alias=True)


class Traveler(TravelModel):
    id: Identifier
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
    scenario_id: Identifier
    title: str
    story: str
    today: Date
    trip: TripDates
    group_budget_ils: Money
    abroad_only: bool
    currency: Literal["ILS"]
    destinations_allowed: Annotated[list[Destination], Field(min_length=1), AfterValidator(unique_ids)]
    travelers: list[Traveler] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_travelers(self) -> "Scenario":
        ids = [traveler.id for traveler in self.travelers]
        if len(ids) != len(set(ids)):
            raise ValueError("The scenario contains duplicate traveler IDs")
        return self


class TransportOption(TravelModel):
    id: Identifier
    direction: Direction
    city: Destination
    from_city: Location = Field(alias="from")
    to: Location
    mode: Literal["flight", "bus"]
    depart: TimeOfDay
    arrive: TimeOfDay
    price_pp: Money
    days: Annotated[list[Weekday], Field(min_length=1), AfterValidator(unique_ids)]
    name: str

    @model_validator(mode="after")
    def validate_route(self) -> "TransportOption":
        expected = ("TLV", self.city) if self.direction == "outbound" else (self.city, "TLV")
        if (self.from_city, self.to) != expected:
            raise ValueError(f"Transport {self.id} has endpoints inconsistent with its direction and destination")
        return self


class Hotel(TravelModel):
    id: Identifier
    city: Destination
    name: str
    stars: NonNegativeInt
    steps: NonNegativeInt
    elevator: bool
    quiet: bool
    room_price_per_night: dict[RoomType, Money] = Field(min_length=1)
    notes: str


class Activity(TravelModel):
    id: Identifier
    city: Destination
    name: str
    category: Literal["nature", "culture", "relax", "nightlife", "food"]
    price_pp: Money
    duration_min: PositiveInt
    days: Annotated[list[Weekday], Field(min_length=1), AfterValidator(unique_ids)]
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

    @model_validator(mode="after")
    def validate_passport_rule(self) -> "PassportRule":
        if self.type == "schengen" and self.min_validity_months_after_departure is None:
            raise ValueError("A Schengen passport rule requires a minimum validity in months")
        return self


class DestinationRules(TravelModel):
    name: str
    country: str
    abroad: bool
    transfer_min: NonNegativeInt
    local_transport_pp_per_day: Money
    passport: PassportRule | None
    documents: Annotated[list[Identifier], AfterValidator(unique_ids)]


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
    destinations: dict[Destination, DestinationRules] = Field(min_length=1)
    documents: dict[Identifier, DocumentRule]
    step_rule: str

    @model_validator(mode="after")
    def validate_references(self) -> "WorldRules":
        if set(self.days) != {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}:
            raise ValueError("World rules must include all seven weekdays")
        if self.room_types != {"single": 1, "double": 2}:
            raise ValueError("World rules require single and double rooms with capacities 1 and 2")
        for destination, rules in self.destinations.items():
            missing = set(rules.documents) - self.documents.keys()
            if missing:
                raise ValueError(f"Destination {destination} refers to unknown documents: {sorted(missing)}")
        return self


class TransportBooking(TravelModel):
    transport_id: Identifier
    date: Date
    traveler_ids: TravelerIds


class RoomBooking(TravelModel):
    room_type: RoomType
    traveler_ids: TravelerIds

    @model_validator(mode="after")
    def validate_capacity(self) -> "RoomBooking":
        capacity = 1 if self.room_type == "single" else 2
        if len(self.traveler_ids) > capacity:
            raise ValueError("Room occupancy exceeds its capacity")
        return self


class Lodging(TravelModel):
    hotel_id: Identifier
    check_in: Date
    check_out: Date
    rooms: list[RoomBooking] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_stay(self) -> "Lodging":
        if self.check_out <= self.check_in:
            raise ValueError("Check-out must be after check-in")
        ids = [traveler for room in self.rooms for traveler in room.traveler_ids]
        unique_ids(ids)
        return self


class ActivitySlot(TravelModel):
    activity_id: Identifier
    start: TimeOfDay
    end: TimeOfDay
    traveler_ids: TravelerIds

    @model_validator(mode="after")
    def validate_times(self) -> "ActivitySlot":
        if self.end <= self.start:
            raise ValueError("An activity must end after it starts")
        return self


class DayPlan(TravelModel):
    date: Date
    items: list[ActivitySlot]


class DocumentRequirement(TravelModel):
    doc_id: Identifier
    traveler_ids: TravelerIds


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
    per_traveler: dict[Identifier, Money]


class Tradeoff(TravelModel):
    traveler_id: Identifier | None = None
    issue: NonBlank
    decision: NonBlank
    reason: NonBlank


class PlanDetails(TravelModel):
    destination: Destination
    traveler_ids: TravelerIds | None = None
    transport: list[TransportBooking] = Field(min_length=1)
    lodging: list[Lodging] = Field(min_length=1)
    days: list[DayPlan] = Field(min_length=1)
    documents: list[DocumentRequirement] = Field(default_factory=list)
    budget: BudgetBreakdown
    tradeoffs: list[Tradeoff] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_unique_days(self) -> "PlanDetails":
        dates = [day.date for day in self.days]
        if len(dates) != len(set(dates)):
            raise ValueError("Each date must appear once in a trip plan")
        return self


class FeasiblePlan(PlanDetails):
    scenario_id: Identifier
    status: Literal["feasible"]


class AlternativePlan(PlanDetails):
    scenario_id: Identifier | None = None
    status: Literal["feasible"] = "feasible"
    relaxes: Relaxations


class InfeasiblePlan(TravelModel):
    scenario_id: Identifier
    status: Literal["infeasible"]
    violated_constraints: list[NonBlank] = Field(min_length=1)
    question_for_human: NonBlank
    alternatives: list[AlternativePlan] = Field(min_length=2)


TripPlan = Annotated[FeasiblePlan | InfeasiblePlan, Field(discriminator="status")]


class ConstraintViolation(TravelModel):
    model_config = ConfigDict(frozen=True)

    constraint: NonBlank
    message: NonBlank
    traveler_id: Identifier | None = None
    item_id: Identifier | None = None
    date: Date | None = None
    expected: str | None = None
    actual: str | None = None


class RevisionSuggestion(TravelModel):
    model_config = ConfigDict(frozen=True)

    target_agent: AgentName
    constraint: NonBlank
    message: NonBlank
    item_id: Identifier | None = None
    replacement_id: Identifier | None = None


Context = TypeVar("Context")
Payload = TypeVar("Payload")


class AgentRequest(TravelModel, Generic[Context]):
    model_config = ConfigDict(frozen=True)

    scenario_id: Identifier
    request_id: Identifier
    agent: AgentName
    task: AgentTask
    round: PlanningRound
    plan_version: NonNegativeInt
    relaxes: tuple[Relaxation, ...] = ()
    context: Context
    feedback: tuple[ConstraintViolation, ...] = ()
    suggestions: tuple[RevisionSuggestion, ...] = ()

    @field_validator("context")
    @classmethod
    def snapshot_context(cls, context: Context) -> Context:
        return deepcopy(context)

    @model_validator(mode="after")
    def validate_task(self) -> "AgentRequest[Context]":
        if (self.task == "decide") != (self.agent == "travel_agent"):
            raise ValueError("The decide task belongs to the travel agent")
        if len(self.relaxes) != len(set(self.relaxes)):
            raise ValueError("Duplicate relaxations are not allowed")
        return self


class AgentDecision(TravelModel, Generic[Payload]):
    """Decision content returned by a model before adding trusted request metadata."""

    model_config = ConfigDict(frozen=True)

    action: TraceAction
    summary: NonBlank
    payload: Payload | None = None
    violations: tuple[ConstraintViolation, ...] = ()
    suggestions: tuple[RevisionSuggestion, ...] = ()

    @field_validator("payload")
    @classmethod
    def snapshot_payload(cls, payload: Payload | None) -> Payload | None:
        return deepcopy(payload)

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

    scenario_id: Identifier
    request_id: Identifier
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
