"""Calculate trip costs in ILS from catalog prices and actual participants."""

from collections.abc import Collection
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from trip_quest.models import (
    BudgetBreakdown,
    BudgetCategories,
    ConstraintViolation,
    CostSummary,
    Money,
    PlanDetails,
    Relaxation,
    Scenario,
)
from trip_quest.repository import TravelRepository
from trip_quest.services.scheduling import get_trip_dates


_DEFAULT_REPOSITORY = TravelRepository()
_AGORA = Decimal("0.01")


class InvalidCharge(ValueError):
    """An invalid booking or assignment prevents pricing the complete trip."""


@dataclass
class CategoryCost:
    """Derive the group total from the same charges used for personal limits."""

    per_traveler: dict[str, Decimal]

    @property
    def total(self) -> Decimal:
        return sum(self.per_traveler.values(), Decimal(0))


def _empty_cost(plan: PlanDetails) -> CategoryCost:
    ids = plan.traveler_ids
    if ids is None:
        ids = [i for booking in plan.transport for i in booking.traveler_ids]
    return CategoryCost(dict.fromkeys(ids, Decimal(0)))


def _charge(cost: CategoryCost, traveler_id: str, amount: Decimal) -> None:
    if traveler_id not in cost.per_traveler:
        raise InvalidCharge(f"Charge for a traveler outside the trip: {traveler_id}")
    cost.per_traveler[traveler_id] += amount


def _price(price: Money, units: int = 1) -> Decimal:
    """Round a complete charge to agorot, avoiding binary float arithmetic."""
    return (Decimal(str(price)) * units).quantize(_AGORA, rounding=ROUND_HALF_UP)


def calculate_transport_cost(
    plan: PlanDetails, *, repository: TravelRepository | None = None
) -> CategoryCost:
    """Charge each ticket holder for each booked leg at its catalog price."""
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    cost = _empty_cost(plan)
    for booking in plan.transport:
        fare = _price(catalog.get_transport(booking.transport_id).price_pp)
        for traveler_id in booking.traveler_ids:
            _charge(cost, traveler_id, fare)
    return cost


def calculate_lodging_cost(
    plan: PlanDetails, *, repository: TravelRepository | None = None
) -> CategoryCost:
    """Split each room's entire stay, assigning spare agorot by traveler ID."""
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    cost = _empty_cost(plan)
    for stay in plan.lodging:
        nights = (stay.check_out - stay.check_in).days
        if nights <= 0:
            raise InvalidCharge(f"Invalid stay dates at {stay.hotel_id}")
        hotel = catalog.get_hotel(stay.hotel_id)
        for room in stay.rooms:
            occupants = sorted(room.traveler_ids)
            if not occupants or len(occupants) > catalog.get_room_capacity(room.room_type):
                raise InvalidCharge(f"Invalid occupancy for {room.room_type} at {stay.hotel_id}")
            amount = _price(hotel.room_price_per_night[room.room_type], nights)
            share, remainder = divmod(int(amount / _AGORA), len(occupants))
            for index, traveler_id in enumerate(occupants):
                agorot = share + (1 if index < remainder else 0)
                _charge(cost, traveler_id, agorot * _AGORA)
    return cost


def calculate_activities_cost(
    plan: PlanDetails, *, repository: TravelRepository | None = None
) -> CategoryCost:
    """Charge only actual attendees, including meals listed as food activities."""
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    cost = _empty_cost(plan)
    for day in plan.days:
        for slot in day.items:
            price = _price(catalog.get_activity(slot.activity_id).price_pp)
            for traveler_id in slot.traveler_ids:
                _charge(cost, traveler_id, price)
    return cost


def calculate_documents_cost(
    plan: PlanDetails, *, repository: TravelRepository | None = None
) -> CategoryCost:
    """Charge each listed document once per holder, even across overlapping entries."""
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    cost = _empty_cost(plan)
    holders: dict[str, set[str]] = {}
    for document in plan.documents:
        holders.setdefault(document.doc_id, set()).update(document.traveler_ids)
    for doc_id, traveler_ids in holders.items():
        fee = _price(catalog.get_document_rule(doc_id).fee_pp_ils)
        for traveler_id in traveler_ids:
            _charge(cost, traveler_id, fee)
    return cost


def calculate_local_transport_cost(
    plan: PlanDetails, scenario: Scenario, *, repository: TravelRepository | None = None
) -> CategoryCost:
    """Use the scenario's inclusive dates, even on days with no planned activities."""
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    dates, _ = get_trip_dates(scenario)
    rules = catalog.get_destination_rules(plan.destination)
    amount = _price(rules.local_transport_pp_per_day, len(dates))
    participants = {traveler.id: amount for traveler in scenario.travelers}
    if plan.traveler_ids is None:
        return CategoryCost(participants)
    return CategoryCost({traveler_id: participants[traveler_id] for traveler_id in plan.traveler_ids})


def _json_amount(amount: Decimal) -> Money:
    """Keep whole shekels integral and reject any loss of agorot at the JSON boundary."""
    if amount == amount.to_integral_value():
        return int(amount)
    number = float(amount)
    if Decimal(str(number)) != amount:
        raise ValueError(f"Cannot represent {amount} as a JSON number without losing precision")
    return number


def calculate_budget(
    plan: PlanDetails, scenario: Scenario, *, repository: TravelRepository | None = None
) -> CostSummary:
    """Reprice the selected party from the catalog, ignoring the reported budget."""
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    scenario_ids = [traveler.id for traveler in scenario.travelers]
    if plan.traveler_ids is None:
        # Category calculators without a scenario would otherwise infer the party from tickets.
        plan = plan.model_copy(update={"traveler_ids": scenario_ids})
    else:
        for traveler_id in plan.traveler_ids:
            if traveler_id not in scenario_ids:
                raise InvalidCharge(f"Unknown scenario traveler: {traveler_id}")

    costs = {
        "transport": calculate_transport_cost(plan, repository=catalog),
        "lodging": calculate_lodging_cost(plan, repository=catalog),
        "activities": calculate_activities_cost(plan, repository=catalog),
        "documents": calculate_documents_cost(plan, repository=catalog),
        "local_transport": calculate_local_transport_cost(plan, scenario, repository=catalog),
    }
    totals = {name: cost.total for name, cost in costs.items()}
    personal = {
        traveler_id: sum(cost.per_traveler[traveler_id] for cost in costs.values())
        for traveler_id in plan.traveler_ids
    }
    total = sum(totals.values())
    if total != sum(personal.values()):
        raise ValueError("Personal costs do not add up to the group total")

    return CostSummary(
        budget=BudgetBreakdown(
            total=_json_amount(total),
            by_category=BudgetCategories(**{key: _json_amount(value) for key, value in totals.items()}),
        ),
        per_traveler={key: _json_amount(value) for key, value in personal.items()},
    )


def check_budget(
    budget: CostSummary, scenario: Scenario, relaxes: Collection[Relaxation] = ()
) -> list[ConstraintViolation]:
    """Check the recalculated total and active travelers against the original caps.

    Pass only caller-authorized relaxations. Omit them to document the overruns
    that a budget-relaxed alternative would require.
    """
    if isinstance(relaxes, str):
        raise TypeError("relaxes must be a collection of identifiers")
    if "budget" in relaxes:
        return []

    findings = []

    def check_limit(label: str, amount: Money, limit: Money, traveler_id: str | None = None) -> None:
        excess = _price(amount) - _price(limit)
        if excess <= 0:
            return
        findings.append(ConstraintViolation(
            constraint="budget",
            traveler_id=traveler_id,
            expected=str(limit),
            actual=str(amount),
            message=(
                f"{label} היא {amount} ₪ והתקרה היא {limit} ₪. "
                f"כדי לעמוד בתקרה יש להפחית {excess:.2f} ₪."
            ),
        ))

    check_limit("עלות הטיול לקבוצה", budget.budget.total, scenario.group_budget_ils)
    for traveler in scenario.travelers:
        cap = traveler.personal_budget_ils
        if cap is not None and traveler.id in budget.per_traveler:
            check_limit(f"העלות האישית של {traveler.name}", budget.per_traveler[traveler.id], cap, traveler.id)
    return findings
