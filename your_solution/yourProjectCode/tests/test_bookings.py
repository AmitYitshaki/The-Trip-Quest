from datetime import date, timedelta

import pytest

from trip_quest.config import OUTPUT_FORMAT_DIR
from trip_quest.models import AlternativePlan, FeasiblePlan, Scenario
from trip_quest.services.scheduling import check_room_assignments, check_transport_bookings


@pytest.fixture
def scenario():
    return Scenario.model_validate_json((OUTPUT_FORMAT_DIR / "example_scenario.json").read_bytes())


@pytest.fixture
def plan():
    return FeasiblePlan.model_validate_json((OUTPUT_FORMAT_DIR / "example_trip_plan.json").read_bytes())


def test_example_allows_different_hotels_and_split_transport(plan, scenario):
    plan.traveler_ids = None
    flight = plan.transport[0].model_copy(update={
        "transport_id": "T-ETH-F1", "traveler_ids": [plan.transport[0].traveler_ids.pop()],
    })
    plan.transport.append(flight)
    assert check_transport_bookings(plan, scenario) == []
    assert check_room_assignments(plan, scenario) == []


def test_alternative_counts_only_participants_and_flags_excluded_people(plan, scenario):
    alternative = AlternativePlan(**plan.model_dump(), relaxes=["everyone_travels"])
    excluded = alternative.traveler_ids.pop()
    for check in (check_transport_bookings, check_room_assignments):
        issues = check(alternative, scenario)
        assert issues and all(issue.constraint == "traveler" and issue.traveler_id == excluded for issue in issues)
    for booking in alternative.transport:
        booking.traveler_ids.remove(excluded)
    alternative.lodging[-1].rooms.pop()
    assert check_transport_bookings(alternative, scenario) == []
    assert check_room_assignments(alternative, scenario) == []


def test_missing_and_duplicate_tickets_are_personal_and_directional(plan, scenario):
    outbound, inbound = plan.transport
    missing = outbound.traveler_ids.pop()
    duplicate = inbound.traveler_ids[0]
    plan.transport.append(inbound.model_copy(update={"traveler_ids": [duplicate], "transport_id": "T-ETH-B2"}))
    issues = check_transport_bookings(plan, scenario)
    assert {(i.traveler_id, i.date, i.expected, i.actual) for i in issues} == {
        (missing, scenario.trip.start_date, "1", "0"), (duplicate, scenario.trip.end_date, "1", "2"),
    }


@pytest.mark.parametrize("index, bad_date", [(0, date(2027, 3, 15)), (1, date(2027, 3, 17))])
def test_ticket_on_operating_day_but_wrong_trip_date(plan, scenario, index, bad_date):
    ticket = plan.transport[index]
    required = ticket.date
    ticket.date = bad_date
    issue, = check_transport_bookings(plan, scenario)
    assert (issue.item_id, issue.date, issue.expected, issue.actual) == (
        ticket.transport_id, bad_date, str(required), str(bad_date),
    )


def test_service_closed_on_trip_start(plan, scenario):
    scenario.trip.start_date = plan.transport[0].date = date(2027, 3, 13)
    plan.transport[0].transport_id = "T-ETH-F1"
    issue, = check_transport_bookings(plan, scenario)
    assert issue.actual == "sat" and "sat" not in issue.expected


@pytest.mark.parametrize("bad_id", ["T-ATH-F1", "unknown"])
def test_wrong_destination_or_unknown_ticket_cannot_cover_outbound(plan, scenario, bad_id):
    plan.transport[0].transport_id = bad_id
    issues = check_transport_bookings(plan, scenario)
    assert issues[0].item_id == bad_id
    assert [i.traveler_id for i in issues[1:] if i.actual == "0"] == plan.traveler_ids


@pytest.mark.parametrize("offset, count", [(-1, "2"), (0, None), (1, "0")])
def test_hotel_change_counts_only_the_affected_night(plan, scenario, offset, count):
    first = plan.lodging[0]
    switch = first.check_in + timedelta(days=2)
    second = first.model_copy(update={"hotel_id": "H-ETH-2", "check_in": switch + timedelta(days=offset)})
    first.check_out = switch
    plan.lodging.append(second)
    issues = check_room_assignments(plan, scenario)
    if count is None:
        assert issues == []
    else:
        night = min(first.check_out, second.check_in)
        assert [(i.traveler_id, i.date, i.actual) for i in issues] == [
            (person, night, count) for person in first.rooms[0].traveler_ids
        ]


@pytest.mark.parametrize("bad_id", ["H-ATH-1", "unknown"])
def test_wrong_destination_or_unknown_hotel_does_not_supply_beds(plan, scenario, bad_id):
    plan.lodging[0].hotel_id = bad_id
    issues = check_room_assignments(plan, scenario)
    assert issues[0].item_id == bad_id
    assert len(issues[1:]) == 2 * 4
    assert all(i.actual == "0" for i in issues[1:])


def test_stay_outside_trip_is_invalid_even_if_all_nights_are_covered(plan, scenario):
    plan.lodging[0].check_out += timedelta(days=1)
    issue, = check_room_assignments(plan, scenario)
    assert issue.item_id == plan.lodging[0].hotel_id
    assert str(scenario.trip.end_date) in issue.expected


def test_empty_stay_after_edit_supplies_no_beds(plan, scenario):
    stay = plan.lodging[0]
    stay.check_out = stay.check_in
    issues = check_room_assignments(plan, scenario)
    assert issues[0].item_id == stay.hotel_id
    assert len(issues[1:]) == 8


@pytest.mark.parametrize("room_type, capacity", [("single", 1), ("double", 2)])
def test_capacity_is_rechecked_after_edit(plan, scenario, room_type, capacity):
    double, single = plan.lodging[1].rooms
    if room_type == "single":
        single.traveler_ids.append(double.traveler_ids.pop())
    else:
        double.traveler_ids.extend(single.traveler_ids)
        plan.lodging[1].rooms.pop()
    issue, = check_room_assignments(plan, scenario)
    assert (issue.expected, issue.actual) == (str(capacity), str(capacity + 1))


def test_hotel_steps_are_checked_only_for_its_guests(plan, scenario):
    plan.lodging[0].hotel_id = "H-ETH-3"
    issue, = check_room_assignments(plan, scenario)
    assert (issue.constraint, issue.traveler_id, issue.date) == ("steps", "dana", scenario.trip.start_date)
    first = plan.lodging[0].rooms[0].traveler_ids
    second = plan.lodging[1].rooms[1].traveler_ids
    first[1], second[0] = second[0], first[1]
    assert check_room_assignments(plan, scenario) == []


def test_day_trip_requires_both_directions_but_no_beds(plan, scenario):
    scenario.trip.end_date = plan.transport[1].date = scenario.trip.start_date
    plan.lodging.clear()
    assert check_transport_bookings(plan, scenario) == []
    assert check_room_assignments(plan, scenario) == []


def test_unknown_traveler_cannot_replace_a_participant(plan, scenario):
    missing = plan.transport[0].traveler_ids[0]
    plan.transport[0].traveler_ids[0] = "unknown"
    plan.lodging[0].rooms[0].traveler_ids[0] = "unknown"
    for check in (check_transport_bookings, check_room_assignments):
        issues = check(plan, scenario)
        assert (issues[0].constraint, issues[0].traveler_id) == ("traveler", "unknown")
        assert issues[1:] and all(i.traveler_id == missing and i.actual == "0" for i in issues[1:])
