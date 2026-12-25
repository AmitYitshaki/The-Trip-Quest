import json
from datetime import timedelta
from decimal import Decimal

import pytest
from jsonschema import Draft202012Validator

from trip_quest.config import OUTPUT_FORMAT_DIR
from trip_quest.models import AlternativePlan, CostSummary, DocumentRequirement, FeasiblePlan, Scenario
from trip_quest.repository import TravelRepository
from trip_quest.services.budget import (
    calculate_activities_cost,
    calculate_budget,
    calculate_documents_cost,
    calculate_local_transport_cost,
    calculate_lodging_cost,
    calculate_transport_cost,
    check_budget,
)
from trip_quest.services.eligibility import required_documents


@pytest.fixture
def plan():
    return FeasiblePlan.model_validate_json((OUTPUT_FORMAT_DIR / "example_trip_plan.json").read_bytes())


@pytest.fixture
def scenario():
    return Scenario.model_validate_json((OUTPUT_FORMAT_DIR / "example_scenario.json").read_bytes())


@pytest.mark.parametrize("scenario_id, expected", [
    ("s1", []),
    ("s2", [("ran", "3200", "3245", "45.00")]),
    ("s3", []),
    ("s4", [(None, "17000", "17475", "475.00")]),
])
def test_same_priced_trip_under_each_official_set_of_caps(plan, scenario, scenario_id, expected):
    costs = calculate_budget(plan, scenario)
    limits = TravelRepository().load_scenario(scenario_id)
    findings = check_budget(costs, limits)
    assert len(findings) == len(expected)
    for issue, (traveler_id, cap, amount, excess) in zip(findings, expected, strict=True):
        assert (issue.constraint, issue.traveler_id, issue.expected, issue.actual) == (
            "budget", traveler_id, cap, amount,
        )
        assert f"{excess} ₪" in issue.message


def test_exact_caps_pass_and_one_agora_over_each_cap_is_reported(plan, scenario):
    costs = calculate_budget(plan, scenario)
    scenario.group_budget_ils = costs.budget.total
    for traveler in scenario.travelers:
        traveler.personal_budget_ils = costs.per_traveler[traveler.id]
    assert check_budget(costs, scenario) == []
    scenario.group_budget_ils = 17474.99
    scenario.travelers[0].personal_budget_ils = 3489.99
    scenario.travelers[1].personal_budget_ils = 3489.90
    findings = check_budget(costs, scenario)
    assert [issue.traveler_id for issue in findings] == [None, *plan.traveler_ids[:2]]
    assert "0.01 ₪" in findings[0].message
    assert "0.01 ₪" in findings[1].message
    assert "0.10 ₪" in findings[2].message
    assert scenario.travelers[1].name in findings[2].message


def test_only_active_travelers_with_a_cap_are_checked_including_zero(plan, scenario):
    costs = calculate_budget(plan, scenario)
    active, absent = scenario.travelers[:2]
    scenario.group_budget_ils = 0
    active.personal_budget_ils = absent.personal_budget_ils = 0
    costs.per_traveler.pop(absent.id)
    costs.budget.total = sum(costs.per_traveler.values())
    group, personal = check_budget(costs, scenario, relaxes=["everyone_travels"])
    assert (group.traveler_id, group.expected, group.actual) == (None, "0", str(costs.budget.total))
    assert (personal.traveler_id, personal.expected, personal.actual) == (active.id, "0", "3490")


def test_only_authorized_budget_relaxation_lifts_both_limits_and_preserves_evidence(plan, scenario):
    costs = calculate_budget(plan, scenario)
    scenario.group_budget_ils = 17000
    scenario.travelers[0].personal_budget_ils = 3400
    original = scenario.model_dump(), costs.model_dump()
    findings = check_budget(costs, scenario, relaxes=("passport", "abroad_only", "everyone_travels"))
    assert len(findings) == 2
    assert check_budget(costs, scenario, relaxes=["budget"]) == []
    assert check_budget(costs, scenario, relaxes={"passport", "budget"}) == []
    assert check_budget(costs, scenario) == findings
    assert (scenario.model_dump(), costs.model_dump()) == original
    with pytest.raises(TypeError, match="relaxes"):
        check_budget(costs, scenario, relaxes="budget")


def test_rebuild_official_budget_from_catalog_without_changing_plan(plan, scenario):
    expected = plan.budget.model_copy(deep=True)
    plan.budget.total = 1
    plan.budget.by_category.activities = 0
    original = plan.model_dump()
    summary = calculate_budget(plan, scenario)
    assert summary.budget == expected
    assert summary.per_traveler == dict(zip(plan.traveler_ids, [3490, 3490, 3245, 3245, 4005], strict=True))
    assert plan.model_dump() == original
    payload = json.loads(summary.model_dump_json())
    assert type(payload["budget"]["total"]) is int
    assert all(type(value) is int for value in payload["budget"]["by_category"].values())
    assert all(type(value) is int for value in payload["per_traveler"].values())


def test_partial_party_with_all_five_costs(plan, scenario):
    first, second = plan.traveler_ids[:2]
    alternative = AlternativePlan(**plan.model_dump(), relaxes=["everyone_travels"])
    alternative.traveler_ids = [first, second]
    alternative.destination = "LON"
    for booking, item_id in zip(alternative.transport, ["T-LON-F1", "T-LON-R1"], strict=True):
        booking.transport_id = item_id
        booking.traveler_ids = [first, second]
    alternative.lodging = alternative.lodging[:1]
    alternative.lodging[0].hotel_id = "H-LON-1"
    alternative.documents = required_documents(alternative.destination, alternative.traveler_ids)
    for day in alternative.days:
        day.items = []
    meal = plan.days[0].items[0].model_copy(update={"activity_id": "A-LON-05", "traveler_ids": [second]})
    alternative.days[1].items.append(meal)
    summary = calculate_budget(alternative, scenario)
    assert summary.budget.by_category.model_dump() == {
        "transport": 5800, "lodging": 3600, "activities": 150, "documents": 150, "local_transport": 700,
    }
    assert summary.per_traveler == {first: 5125, second: 5275}
    assert summary.budget.total == 10400


def test_omitted_party_uses_scenario_even_without_tickets_for_one_traveler(plan, scenario):
    plan.traveler_ids = None
    missing = plan.transport[0].traveler_ids.pop()
    plan.transport[1].traveler_ids.remove(missing)
    summary = calculate_budget(plan, scenario)
    assert summary.per_traveler[missing] == 3605
    assert summary.budget.total == 17075
    assert plan.traveler_ids is None


def test_unknown_party_member_cannot_be_included_in_budget(plan, scenario):
    plan.traveler_ids.append("outside")
    with pytest.raises(ValueError, match="outside"):
        calculate_budget(plan, scenario)


def test_fractional_room_and_fares_reconcile_after_json_round_trip(plan, scenario, monkeypatch):
    repository = TravelRepository()
    hotel_lookup = repository.get_hotel
    stay = plan.lodging[0]
    hotel = hotel_lookup(stay.hotel_id)
    hotel.room_price_per_night["double"] = 900.01
    monkeypatch.setattr(repository, "get_hotel", lambda key: hotel if key == hotel.id else hotel_lookup(key))
    change = stay.check_in + timedelta(days=1)
    plan.lodging.append(stay.model_copy(update={"hotel_id": "H-ETH-2", "check_in": change}))
    stay.check_out = change
    fare = repository.get_transport(plan.transport[0].transport_id)
    fare.price_pp = 0.105
    monkeypatch.setattr(repository, "get_transport", lambda _: fare)
    summary = calculate_budget(plan, scenario, repository=repository)
    payload = json.loads(summary.model_dump_json(), parse_float=Decimal)
    amounts = payload["per_traveler"]
    categories = payload["budget"]["by_category"]
    assert categories["transport"] == Decimal("1.10")
    assert categories["lodging"] == Decimal("7800.01")
    assert sum(amounts.values()) == sum(categories.values()) == payload["budget"]["total"] == Decimal("14876.11")
    first, second = sorted(stay.rooms[0].traveler_ids)
    assert amounts[first] - amounts[second] == Decimal("0.01")
    assert CostSummary.model_validate_json(summary.model_dump_json()) == summary
    plan.budget = summary.budget
    serialized = plan.model_dump_json(exclude_none=True)
    schema = json.loads((OUTPUT_FORMAT_DIR / "trip_plan.schema.json").read_bytes())
    Draft202012Validator(schema).validate(json.loads(serialized))
    assert FeasiblePlan.model_validate_json(serialized).budget == summary.budget


@pytest.mark.parametrize("destination, fee", [("ETH", 0), ("ATH", 0), ("LON", 75)])
def test_document_charges_follow_catalog_requirements(plan, destination, fee):
    plan.destination = destination
    plan.documents = required_documents(destination, plan.traveler_ids)
    cost = calculate_documents_cost(plan)
    assert cost.per_traveler == dict.fromkeys(plan.traveler_ids, fee)
    assert cost.total == fee * len(plan.traveler_ids)


def test_document_fee_is_charged_once_across_overlapping_applications(plan):
    plan.destination = "LON"
    first, second, third = plan.traveler_ids[:3]
    plan.traveler_ids = None
    plan.documents = [
        DocumentRequirement(doc_id="DOC-UK-ETA", traveler_ids=[first, second]),
        DocumentRequirement(doc_id="DOC-UK-ETA", traveler_ids=[second, third]),
    ]
    cost = calculate_documents_cost(plan)
    assert cost.total == 225
    assert {i for i, amount in cost.per_traveler.items() if amount == 75} == {first, second, third}
    assert cost.per_traveler[plan.transport[0].traveler_ids[-1]] == 0


def test_document_pricing_rejects_unknown_ids_and_nonparticipants(plan):
    plan.destination = "LON"
    excluded = plan.traveler_ids.pop()
    plan.documents = [DocumentRequirement(doc_id="DOC-UK-ETA", traveler_ids=[excluded])]
    with pytest.raises(ValueError, match=excluded):
        calculate_documents_cost(plan)
    plan.documents[0].doc_id = "unknown"
    with pytest.raises(KeyError, match="unknown"):
        calculate_documents_cost(plan)


def test_document_price_comes_from_injected_catalog_without_mutating_it(plan, monkeypatch):
    repository = TravelRepository()
    plan.destination = "LON"
    plan.documents = required_documents(plan.destination, plan.traveler_ids)
    rule = repository.get_document_rule("DOC-UK-ETA")
    rule.fee_pp_ils = 12.35
    assert repository.get_document_rule("DOC-UK-ETA").fee_pp_ils == 75
    monkeypatch.setattr(repository, "get_document_rule", {"DOC-UK-ETA": rule}.__getitem__)
    assert calculate_documents_cost(plan, repository=repository).total == Decimal("61.75")


@pytest.mark.parametrize("destination, daily_rate", [("ETH", 0), ("ATH", 25), ("LON", 70)])
def test_local_transport_uses_full_scenario_even_with_omitted_party_and_days(plan, scenario, destination, daily_rate):
    plan.destination = destination
    plan.traveler_ids = None
    plan.days = plan.days[:1]
    plan.days[0].items = []
    plan.transport[0].traveler_ids.pop()
    plan.transport[1].traveler_ids.pop()
    cost = calculate_local_transport_cost(plan, scenario)
    assert cost.per_traveler == {t.id: 5 * daily_rate for t in scenario.travelers}
    assert cost.total == 25 * daily_rate


@pytest.mark.parametrize("nights", [0, 1, 4])
def test_only_selected_travelers_pay_for_both_travel_days_and_documents(plan, scenario, nights):
    scenario.trip.end_date = scenario.trip.start_date + timedelta(days=nights)
    alternative = AlternativePlan(**plan.model_dump(), relaxes=["everyone_travels"])
    alternative.destination = "LON"
    alternative.traveler_ids = plan.traveler_ids[::2]
    alternative.documents = required_documents(alternative.destination, alternative.traveler_ids)
    documents = calculate_documents_cost(alternative)
    local = calculate_local_transport_cost(alternative, scenario)
    assert documents.per_traveler == dict.fromkeys(alternative.traveler_ids, 75)
    assert local.per_traveler == dict.fromkeys(alternative.traveler_ids, 70 * (nights + 1))
    assert local.total == len(alternative.traveler_ids) * 70 * (nights + 1)


def test_local_transport_rejects_reversed_trip_dates(plan, scenario):
    scenario.trip.end_date = scenario.trip.start_date - timedelta(days=1)
    with pytest.raises(ValueError, match="end date"):
        calculate_local_transport_cost(plan, scenario)


def test_example_costs_come_from_bookings_even_when_reported_budget_is_wrong(plan):
    ids = plan.traveler_ids
    plan.budget.total = 0
    plan.budget.by_category = None
    transport = calculate_transport_cost(plan)
    lodging = calculate_lodging_cost(plan)
    activities = calculate_activities_cost(plan)
    assert (transport.total, lodging.total, activities.total) == (2000, 8400, 7075)
    assert transport.per_traveler == dict.fromkeys(ids, 400)
    assert lodging.per_traveler == dict(zip(ids, [1800, 1800, 1400, 1400, 2000], strict=True))
    assert activities.per_traveler == dict(zip(ids, [1290, 1290, 1445, 1445, 1605], strict=True))
    assert plan.budget.total == 0


def test_split_tickets_charge_each_leg_to_its_passengers(plan):
    plan.traveler_ids = None
    passenger = plan.transport[0].traveler_ids.pop()
    plan.transport.append(plan.transport[0].model_copy(update={
        "transport_id": "T-ETH-F1", "traveler_ids": [passenger],
    }))
    cost = calculate_transport_cost(plan)
    assert cost.per_traveler[passenger] == 560
    assert cost.total == 4 * 400 + 560


def test_hotel_change_and_solo_occupancy_in_double_room(plan):
    first = plan.lodging[0]
    first_guest, second_guest = first.rooms[0].traveler_ids
    change = first.check_in + timedelta(days=1)
    second = first.model_copy(deep=True, update={"hotel_id": "H-ETH-2", "check_in": change})
    first.check_out = change
    second.rooms[0].traveler_ids = [first_guest]
    second.rooms.append(second.rooms[0].model_copy(update={"traveler_ids": [second_guest], "room_type": "single"}))
    plan.lodging.append(second)
    cost = calculate_lodging_cost(plan)
    assert cost.per_traveler[first_guest] == 450 + 3 * 700
    assert cost.per_traveler[second_guest] == 450 + 3 * 500
    assert cost.total == 900 + 3 * (700 + 500) + 4 * (700 + 500)


@pytest.mark.parametrize("nights, expected", [
    (1, [Decimal("50.01"), Decimal("50.00")]),
    (2, [Decimal("100.01"), Decimal("100.01")]),
])
def test_split_whole_stay_to_agorot_independent_of_guest_order(plan, monkeypatch, nights, expected):
    repository = TravelRepository()
    stay = plan.lodging[0]
    hotel = repository.get_hotel(stay.hotel_id)
    hotel.room_price_per_night["double"] = 100.01
    monkeypatch.setattr(repository, "get_hotel", {hotel.id: hotel}.__getitem__)
    plan.lodging = [stay]
    stay.check_out = stay.check_in + timedelta(days=nights)
    occupants = stay.rooms[0].traveler_ids
    for _ in range(2):
        cost = calculate_lodging_cost(plan, repository=repository)
        assert cost.total == Decimal("100.01") * nights
        assert [cost.per_traveler[i] for i in sorted(occupants)] == expected
        occupants.reverse()


def test_repeated_meals_only_charge_actual_attendees_even_in_alternative(plan):
    first, second = plan.traveler_ids[:2]
    alternative = AlternativePlan(**plan.model_dump(), relaxes=["everyone_travels"])
    alternative.traveler_ids = [first, second]
    for booking in alternative.transport:
        booking.traveler_ids = [first, second]
    alternative.lodging = alternative.lodging[:1]
    for day in alternative.days:
        day.items = []
    assert calculate_activities_cost(alternative).per_traveler == {first: 0, second: 0}
    meal = plan.days[0].items[0].model_copy(update={"activity_id": "A-ETH-06", "traveler_ids": [first]})
    for day in alternative.days[:2]:
        day.items.append(meal)
    cost = calculate_activities_cost(alternative)
    assert cost.per_traveler == {first: 280, second: 0}
    assert cost.total == 280


def test_decimal_fares_and_free_activities(plan, monkeypatch):
    repository = TravelRepository()
    fare = repository.get_transport(plan.transport[0].transport_id)
    fare.price_pp = 0.1
    monkeypatch.setattr(repository, "get_transport", lambda _: fare)
    assert calculate_transport_cost(plan, repository=repository).total == Decimal("1.00")
    plan.destination = "ATH"
    plan.days = plan.days[:1]
    plan.days[0].items = [plan.days[0].items[0].model_copy(update={"activity_id": "A-ATH-03"})]
    assert calculate_activities_cost(plan).total == 0


@pytest.mark.parametrize("calculator, category", [
    (calculate_transport_cost, "transport"),
    (calculate_lodging_cost, "lodging"),
    (calculate_activities_cost, "activities"),
])
def test_unpriced_items_and_outside_travelers_cannot_silently_change_totals(plan, calculator, category):
    if category == "transport":
        item, key = plan.transport[0], "transport_id"
        guests = item.traveler_ids
    elif category == "lodging":
        item, key = plan.lodging[0], "hotel_id"
        guests = item.rooms[0].traveler_ids
    else:
        item, key = plan.days[0].items[0], "activity_id"
        guests = item.traveler_ids
    guests[0] = "outside"
    with pytest.raises(ValueError, match="outside"):
        calculator(plan)
    setattr(item, key, "unknown")
    with pytest.raises(KeyError, match="unknown"):
        calculator(plan)
