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
    constraint: str
    message: str
    traveler_id: str | None = None
    item_id: str | None = None
    expected: str | None = None
    actual: str | None = None


Payload = TypeVar("Payload")


class AgentResult(TravelModel, Generic[Payload]):
    agent: str
    action: Literal["propose", "veto", "revise", "approve", "escalate"]
    summary: str
    payload: Payload | None = None
    violations: list[ConstraintViolation] = Field(default_factory=list)


class TraceEvent(TravelModel):
    step: PositiveInt
    agent: str
    action: TraceAction
    summary: str
    round: int = Field(ge=1, le=3)
