from datetime import date
from decimal import Decimal

import pytest

from trip_quest.models import ConstraintViolation
from trip_quest.repository import TravelRepository
from trip_quest.services import search
from trip_quest.services.budget import calculate_budget
from trip_quest.services.scheduling import ActivityRequest
from trip_quest.services.search import (
    SearchPreferences,
    enumerate_destination_options,
    enumerate_room_options,
    enumerate_transport_options,
    estimate_minimum_cost,
    find_feasible_plan,
    generate_alternatives,
)
from trip_quest.services.validation import validate_alternatives, validate_plan


REPOSITORY = TravelRepository()
PARTY = ["noa", "dana", "itai", "ran", "yael"]


def load(scenario_id: str):
    return REPOSITORY.load_scenario(scenario_id)


def test_destination_options_report_rules_and_passports():
    scenario = load("s4")
    options = {option.destination: option for option in enumerate_destination_options(scenario)}
    assert list(options) == ["ETH", "ATH", "LON"]
    assert {item.constraint for item in options["ETH"].findings} == {"abroad_only"}
    assert [(item.traveler_id, item.constraint, item.expected) for item in options["ATH"].findings] == [
        ("yael", "passport", "2027-06-11"),
    ]
    assert options["LON"].admissible
    assert [document.doc_id for document in options["LON"].documents] == ["DOC-UK-ETA"]
    assert options["LON"].documents[0].traveler_ids == PARTY
    assert options["ETH"].documents == () and options["ATH"].documents == ()

    relaxed = {option.destination: option for option in enumerate_destination_options(scenario, ["passport"])}
    assert relaxed["ATH"].admissible and not relaxed["ETH"].admissible
    relaxed = {option.destination: option for option in enumerate_destination_options(scenario, ["abroad_only"])}
    assert relaxed["ETH"].admissible and not relaxed["ATH"].admissible
    assert all(option.admissible for option in enumerate_destination_options(scenario, ["abroad_only", "passport"]))

    first = {option.destination: option for option in enumerate_destination_options(load("s1"))}
    assert first["ETH"].admissible and first["LON"].admissible and not first["ATH"].admissible


def test_transport_pairs_keep_unavailable_services_as_evidence():
    scenario = load("s2")
    pairs = enumerate_transport_options(scenario, "ETH")
    assert len(pairs) == 9 and all(pair.admissible for pair in pairs)
    assert pairs[0].label == "T-ETH-B1+T-ETH-B2" and pairs[0].price_per_traveler == 240

    scenario.trip.start_date = date(2027, 3, 12)  # Friday: T-ETH-F2 runs Sunday to Thursday
    scenario.trip.end_date = date(2027, 3, 16)
    pairs = enumerate_transport_options(scenario, "ETH")
    rejected = {pair.label: pair for pair in pairs if not pair.admissible}
    assert set(rejected) == {"T-ETH-F2+T-ETH-R1", "T-ETH-F2+T-ETH-R2", "T-ETH-F2+T-ETH-B2"}
    finding, = rejected["T-ETH-F2+T-ETH-R1"].findings
    assert (finding.constraint, finding.item_id, finding.actual) == ("transport", "T-ETH-F2", "fri")
    assert str(finding.date) == "2027-03-12"
    assert len([pair for pair in pairs if pair.admissible]) == 6


def test_transport_pair_books_both_travel_days():
    scenario = load("s1")
    pair = enumerate_transport_options(scenario, "LON")[0]
    bookings = pair.bookings(scenario)
    assert [(booking.transport_id, str(booking.date), booking.traveler_ids) for booking in bookings] == [
        (pair.outbound.id, "2027-03-07", PARTY),
        (pair.inbound.id, "2027-03-11", PARTY),
    ]


def test_room_options_assign_every_guest_and_respect_stairs():
    scenario = load("s2")
    options = enumerate_room_options(scenario, "ETH")
    assert options and [option.cost for option in options] == sorted(option.cost for option in options)
    cheapest = options[0]
    assert (cheapest.label, cheapest.cost) == ("H-ETH-2+H-ETH-3", Decimal(5040))
    assert cheapest.charges["dana"] == Decimal(2000) and cheapest.charges["noa"] == Decimal(760)
    quiet = [option for option in options if option.label == "H-ETH-1"]
    assert quiet and min(option.cost for option in quiet) == Decimal(9600)
    assert all(option.stays[0].hotel_id == "H-ETH-1" for option in quiet)

    for option in options:
        assert option.destination == "ETH"
        beds = [guest for stay in option.stays for room in stay.rooms for guest in room.traveler_ids]
        assert sorted(beds) == sorted(PARTY)
        assert sum(option.charges.values()) == option.cost
        assert all(str(stay.check_in) == "2027-03-11" and str(stay.check_out) == "2027-03-15" for stay in option.stays)
        for stay in option.stays:
            for room in stay.rooms:
                assert len(room.traveler_ids) <= (2 if room.room_type == "double" else 1)
        if "H-ETH-3" in option.label:
            guests = [guest for stay in option.stays if stay.hotel_id == "H-ETH-3"
                      for room in stay.rooms for guest in room.traveler_ids]
            assert "dana" not in guests
    profiles = [(option.label, option.cost, tuple(sorted(option.charges.items()))) for option in options]
    assert len(profiles) == len(set(profiles))


def test_room_options_follow_the_party_and_need_a_night():
    scenario = load("s2")
    options = enumerate_room_options(scenario, "ETH", ["noa", "dana"])
    assert options and all(sorted(option.charges) == ["dana", "noa"] for option in options)
    shared = options[0]
    assert (shared.label, shared.cost) == ("H-ETH-2", Decimal(2800))  # the two share a double room
    assert shared.stays[0].rooms[0].room_type == "double"
    scenario.trip.end_date = scenario.trip.start_date
    assert enumerate_room_options(scenario, "ETH") == []


def test_minimum_cost_bound_prices_the_s4_destinations():
    scenario = load("s4")
    bound = estimate_minimum_cost(scenario, "LON")
    assert bound.total == Decimal(21305)
    assert (bound.transport, bound.lodging, bound.documents, bound.local_transport) == (13500, 5680, 375, 1750)
    assert bound.per_traveler["ran"] == Decimal(4165)
    finding, = bound.findings
    assert (finding.constraint, finding.expected, finding.actual) == ("budget", "17000", "21305")
    assert "4305" in finding.message and not bound.within_caps
    assert estimate_minimum_cost(scenario, "LON", relaxes=["budget"]).findings == ()

    athens = estimate_minimum_cost(scenario, "ATH")
    assert (athens.total, athens.lodging, athens.local_transport) == (10325, 3200, 625)
    assert athens.findings == () and athens.per_traveler["ran"] == Decimal(2025)
    eilat = estimate_minimum_cost(scenario, "ETH")
    assert (eilat.transport, eilat.lodging, eilat.total) == (1200, 4040, 5240)
    assert eilat.findings == () and eilat.per_traveler["ran"] == Decimal(1000)

    pair = {pair.label: pair for pair in enumerate_transport_options(scenario, "LON")}["T-LON-F1+T-LON-R1"]
    priced = estimate_minimum_cost(scenario, "LON", transport=pair)
    assert (priced.transport, priced.total) == (14500, 22305)

    scenario = load("s2")
    scenario.travelers[3].personal_budget_ils = 900
    finding, = estimate_minimum_cost(scenario, "ETH").findings
    assert (finding.constraint, finding.traveler_id, finding.actual) == ("budget", "ran", "1000")


@pytest.mark.parametrize("scenario_id", ["s1", "s2", "s3"])
def test_feasible_plans_answer_all_wishes_within_the_original_caps(scenario_id):
    scenario = load(scenario_id)
    result = find_feasible_plan(scenario)
    assert result.status == "feasible" and result.feasible and result.limits == ()
    plan, costs = result.plan, result.costs
    assert plan.scenario_id == scenario_id and plan.destination == "ETH" and plan.tradeoffs == []
    assert [stay.hotel_id for stay in plan.lodging] == ["H-ETH-1"]
    assert validate_plan(plan, scenario) == []
    assert costs == calculate_budget(plan, scenario)
    assert costs.budget.total == plan.budget.total <= scenario.group_budget_ils
    ran = scenario.travelers[3]
    assert costs.per_traveler["ran"] <= ran.personal_budget_ils
    assert plan.traveler_ids == PARTY and len(plan.days) == 5 and len(plan.transport) == 2
    assert not [entry for entry in result.evidence if entry.stage == "plan" and entry.candidate.startswith("LON:")]
    assert any(entry.stage == "destination" and entry.candidate == "ATH" and not entry.admitted
               for entry in result.evidence)


def test_s4_is_proven_infeasible_with_evidence_for_each_destination():
    scenario = load("s4")
    result = find_feasible_plan(scenario)
    assert (result.status, result.plan, result.costs, result.limits) == ("infeasible", None, None, ())
    destinations = {entry.candidate: entry for entry in result.evidence if entry.stage == "destination"}
    assert {name: entry.admitted for name, entry in destinations.items()} == {"ETH": False, "ATH": False, "LON": True}
    assert {item.constraint for item in destinations["ETH"].findings} == {"abroad_only"}
    assert [(item.traveler_id, item.constraint) for item in destinations["ATH"].findings] == [("yael", "passport")]

    costs = {entry.candidate: entry for entry in result.evidence if entry.stage == "cost"}
    assert {name: entry.admitted for name, entry in costs.items()} == {
        "LON:T-LON-F1+T-LON-R1": False,
        "LON:T-LON-F1+T-LON-R2": False,
        "LON:T-LON-F2+T-LON-R1": False,
        "LON:T-LON-F2+T-LON-R2": False,
    }
    assert {name: entry.findings[0].actual for name, entry in costs.items()} == {
        "LON:T-LON-F1+T-LON-R1": "22305",
        "LON:T-LON-F1+T-LON-R2": "21805",
        "LON:T-LON-F2+T-LON-R1": "21805",
        "LON:T-LON-F2+T-LON-R2": "21305",
    }
    assert not [entry for entry in result.evidence if entry.stage == "plan"]
    assert {item.constraint for item in result.violations} >= {"abroad_only", "passport", "budget"}
    bounds = [int(item.actual) for item in result.violations if item.constraint == "budget"]
    assert min(bounds) == 21305


def test_preferences_are_tried_first_without_bypassing_the_checks():
    scenario = load("s1")
    result = find_feasible_plan(scenario, preferences=SearchPreferences(destination="LON"))
    first = next(entry for entry in result.evidence if entry.stage == "plan")
    assert first.candidate.startswith("LON:")
    assert result.plan.destination == "ETH" and result.plan.tradeoffs == []
    assert validate_plan(result.plan, scenario) == []


def test_activity_requests_shape_the_itinerary_and_unusable_ones_are_skipped():
    scenario = load("s1")
    requests = (
        ActivityRequest("A-ETH-08", tuple(PARTY), date(2027, 3, 9)),
        ActivityRequest("A-LON-01", ("noa",), date(2027, 3, 9)),
        ActivityRequest("A-ETH-01", ("ghost",), None),
        ActivityRequest("A-ETH-01", ("noa",), date(2027, 4, 1)),
        ActivityRequest("unknown-activity", ("noa",), None),
    )
    result = find_feasible_plan(scenario, preferences=SearchPreferences(requests=requests))
    booked = {(slot.activity_id, day.date) for day in result.plan.days for slot in day.items}
    assert ("A-ETH-08", date(2027, 3, 9)) in booked
    assert result.plan.destination == "ETH"
    assert validate_plan(result.plan, scenario) == []


def test_subset_party_needs_the_everyone_travels_relaxation():
    scenario = load("s4")
    party = ["noa", "dana", "itai", "ran"]
    strict = find_feasible_plan(scenario, traveler_ids=party)
    assert strict.status == "infeasible"
    assert any(item.constraint == "everyone_travels" for item in strict.violations)
    relaxed = find_feasible_plan(scenario, ["everyone_travels"], traveler_ids=party)
    assert relaxed.status == "feasible" and relaxed.plan.traveler_ids == party
    assert relaxed.plan.destination == "ATH" and relaxed.plan.budget.total <= scenario.group_budget_ils
    assert validate_plan(relaxed.plan, scenario, ["everyone_travels"]) == []


def test_a_limited_search_is_incomplete_rather_than_infeasible(monkeypatch):
    scenario = load("s2")
    rejects = [ConstraintViolation(constraint="timing", message="הצעה נפסלה לצורך הבדיקה.")]
    monkeypatch.setattr(search, "MAX_PLANS", 3)
    monkeypatch.setattr(search, "validate_plan", lambda *args, **kwargs: rejects)
    result = search.find_feasible_plan(scenario)
    assert (result.status, result.plan, result.costs) == ("incomplete", None, None)
    assert len([entry for entry in result.evidence if entry.stage == "plan"]) == 3
    assert result.limits and "3" in result.limits[0]
    plan_findings = {item.constraint for entry in result.evidence if entry.stage == "plan" for item in entry.findings}
    assert plan_findings == {"timing"} and "timing" in {item.constraint for item in result.violations}


def test_an_exhausted_search_without_a_valid_plan_is_not_infeasible(monkeypatch):
    scenario = load("s2")
    rejects = [ConstraintViolation(constraint="timing", message="הצעה נפסלה לצורך הבדיקה.")]
    monkeypatch.setattr(search, "validate_plan", lambda *args, **kwargs: rejects)
    result = search.find_feasible_plan(scenario, ["everyone_travels"], traveler_ids=["noa", "dana"])
    assert result.status == "incomplete" and result.plan is None
    assert result.limits and "החיפוש אינו מוכיח" in result.limits[0]
    assert len([entry for entry in result.evidence if entry.stage == "plan"]) > 1


def test_alternatives_release_constraints_and_pass_the_shared_validator():
    scenario = load("s4")
    proven = find_feasible_plan(scenario)
    alternatives = generate_alternatives(scenario, proven.violations)
    assert {tuple(alternative.relaxes) for alternative in alternatives} == {
        ("budget",), ("passport",), ("abroad_only",), ("everyone_travels",),
    }
    assert validate_alternatives(alternatives, scenario) == []
    by_relax = {tuple(alternative.relaxes): alternative for alternative in alternatives}
    for alternative in alternatives:
        assert validate_plan(alternative, scenario, alternative.relaxes) == []
        assert alternative.scenario_id == "s4"

    overrun = by_relax[("budget",)]
    assert overrun.destination == "LON" and overrun.budget.total > scenario.group_budget_ils
    priced, = [item for item in overrun.tradeoffs if item.issue == "budget"]
    assert priced.traveler_id is None and "17000" in priced.reason

    embassy = by_relax[("passport",)]
    assert embassy.destination == "ATH"
    condition, = [item for item in embassy.tradeoffs if item.issue == "passport"]
    assert condition.traveler_id == "yael"
    assert "2027-06-11" in condition.reason and "לחדש" in condition.reason

    home = by_relax[("abroad_only",)]
    assert home.destination == "ETH" and home.budget.total <= scenario.group_budget_ils
    assert any(item.issue == "abroad_only" for item in home.tradeoffs)

    smaller = by_relax[("everyone_travels",)]
    assert smaller.traveler_ids == ["noa", "dana", "itai", "ran"]
    assert smaller.budget.total <= scenario.group_budget_ils
    absent, = [item for item in smaller.tradeoffs if item.issue == "everyone_travels"]
    assert "יעל" in absent.reason


@pytest.mark.parametrize("travelers", [[], ["ghost"], ["noa", "noa"]])
def test_unknown_or_repeated_travelers_are_rejected(travelers):
    with pytest.raises(ValueError):
        find_feasible_plan(load("s1"), traveler_ids=travelers)


def test_unknown_relaxation_and_string_input_are_rejected():
    with pytest.raises(ValueError):
        find_feasible_plan(load("s1"), ["dietary"])
    with pytest.raises(TypeError):
        find_feasible_plan(load("s1"), "budget")