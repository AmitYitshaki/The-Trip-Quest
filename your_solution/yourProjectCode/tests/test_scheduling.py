from datetime import date, timedelta

import pytest

from trip_quest.models import ActivitySlot, DayPlan, TransportBooking
from trip_quest.repository import TravelRepository
from trip_quest.services.scheduling import (
    ActivityRequest,
    DailyWindow,
    build_schedule,
    check_activity_slot,
    find_overlaps,
    get_daily_window,
    get_opening_hours,
    get_trip_dates,
    transport_available,
)


@pytest.fixture
def repository():
    return TravelRepository()


def tickets(scenario, outbound, inbound, travelers):
    return [
        TransportBooking(transport_id=outbound, date=scenario.trip.start_date, traveler_ids=travelers),
        TransportBooking(transport_id=inbound, date=scenario.trip.end_date, traveler_ids=travelers),
    ]


def slot(activity_id, start, end, *travelers):
    return ActivitySlot(activity_id=activity_id, start=start, end=end, traveler_ids=list(travelers))


@pytest.mark.parametrize("scenario_id", ["s1", "s2", "s3", "s4"])
def test_default_schedule_for_all_destinations_and_travelers(repository, scenario_id):
    scenario = repository.load_scenario(scenario_id)
    world = repository.load_world()
    ids = [t.id for t in scenario.travelers]
    for city in scenario.destinations_allowed:
        outbound = repository.list_transport(city, "outbound", scenario.trip.start_date)[0]
        inbound = repository.list_transport(city, "return", scenario.trip.end_date)[0]
        trip = tickets(scenario, outbound.id, inbound.id, ids)
        result = build_schedule(scenario, trip, repository=repository)
        assert [day.date for day in result.days] == get_trip_dates(scenario)[0]
        assert all(day.items for day in result.days[1:-1])
        assert not result.tradeoffs
        for day in result.days:
            assert not find_overlaps(day)
            assert day.items == sorted(day.items, key=lambda item: item.start)
            for item in day.items:
                activity = world.activities[item.activity_id]
                for traveler in scenario.travelers:
                    if traveler.id in item.traveler_ids:
                        window = get_daily_window(scenario, traveler.id, trip, world.rules, day.date, repository=repository)
                        assert check_activity_slot(item, activity, traveler, window) == []
        outings = [item for day in result.days for item in day.items]
        assert any("noa" in item.traveler_ids and world.activities[item.activity_id].quiet
                   and world.activities[item.activity_id].category == "nature" for item in outings)
        assert any(item.traveler_ids == ["itai"] and world.activities[item.activity_id].category == "nightlife"
                   for item in outings)


def test_day_trip_with_no_activity_window_keeps_one_day_and_explains_unmet_wishes(repository):
    scenario = repository.load_scenario("s1")
    scenario.trip.end_date = scenario.trip.start_date
    trip = tickets(scenario, "T-ETH-B1", "T-ETH-R2", ["noa"])
    result = build_schedule(scenario, trip, traveler_ids=["noa"])
    assert result.days == [DayPlan(date=scenario.trip.start_date, items=[])]
    assert {t.issue for t in result.tradeoffs} == set(scenario.travelers[0].wishes)


def test_daily_departure_is_stricter_than_opening_hours(repository):
    scenario = repository.load_scenario("s2")
    activity = repository.get_activity("A-ETH-02")
    window = DailyWindow(scenario.trip.start_date, "noa", "ETH")
    issue, = check_activity_slot(slot(activity.id, "09:00", "14:00", "noa"), activity, scenario.travelers[0], window)
    assert (issue.constraint, issue.expected, issue.actual) == ("timing", "08:00", "09:00")
    trip = tickets(scenario, "T-ETH-F1", "T-ETH-R2", ["noa"])
    request = ActivityRequest(activity.id, ["noa"])
    result = build_schedule(scenario, trip, traveler_ids=["noa"], requests=[request])
    assert result.days[0].items == []
    assert result.days[1].items == [slot(activity.id, "08:00", "13:00", "noa")]
    assert all(not day.items for day in result.days[2:])


def test_infeasible_requests_keep_their_date_and_explain_the_decision(repository):
    scenario = repository.load_scenario("s2")
    trip = tickets(scenario, "T-ETH-B1", "T-ETH-B2", ["noa"])
    requests = [
        ActivityRequest("A-ETH-02", ["noa"], scenario.trip.start_date),
        ActivityRequest("A-ETH-06", ["noa"], date(2027, 3, 13)),
    ]
    result = build_schedule(scenario, trip, traveler_ids=["noa"], requests=requests)
    assert len(result.days) == 5 and all(not day.items for day in result.days)
    assert all(t.traveler_id == "noa" for t in result.tradeoffs)
    assert any("08:00" in t.reason for t in result.tradeoffs)
    assert any("2027-03-13" in t.reason for t in result.tradeoffs)
    assert {"שקט", "טבע"} <= {t.issue for t in result.tradeoffs}


def test_rest_and_lunch_after_fixed_outing_even_when_requested_in_reverse(repository):
    scenario = repository.load_scenario("s2")
    trip = tickets(scenario, "T-ETH-F1", "T-ETH-R2", ["noa"])
    friday = date(2027, 3, 12)
    requests = [ActivityRequest(a, ["noa"], friday) for a in ("A-ETH-06", "A-ETH-02")]
    result = build_schedule(scenario, trip, traveler_ids=["noa"], requests=requests)
    assert result.days[1].items == [
        slot("A-ETH-02", "08:00", "13:00", "noa"), slot("A-ETH-06", "13:30", "15:00", "noa"),
    ]


def test_unbooked_meal_and_evening_breaks_use_free_time(repository):
    scenario = repository.load_scenario("s1")
    trip = tickets(scenario, "T-ETH-B1", "T-ETH-R2", ["noa"])
    requests = [ActivityRequest(a, ["noa"], scenario.trip.start_date) for a in ("A-ETH-08", "A-ETH-04", "A-ETH-07")]
    result = build_schedule(scenario, trip, traveler_ids=["noa"], requests=requests)
    assert result.days[0].items == [
        slot("A-ETH-08", "14:30", "16:30", "noa"),
        slot("A-ETH-04", "17:00", "19:00", "noa"),
        slot("A-ETH-07", "20:30", "23:30", "noa"),
    ]


def test_parallel_outings_and_individual_arrivals(repository):
    scenario = repository.load_scenario("s1")
    trip = tickets(scenario, "T-ETH-F1", "T-ETH-R2", ["noa"])
    trip += tickets(scenario, "T-ETH-B1", "T-ETH-B2", ["ran"])
    first = scenario.trip.start_date
    requests = [
        ActivityRequest("A-ETH-01", ["noa"], first),
        ActivityRequest("A-ETH-08", ["ran"], first),
        ActivityRequest("A-ETH-04", ["noa", "ran"], first),
        ActivityRequest("A-ETH-04", ["noa", "ran"], first + timedelta(days=1)),
        ActivityRequest("A-ETH-08", ["noa"], first + timedelta(days=1)),
        ActivityRequest("A-ETH-01", ["ran"], first + timedelta(days=1)),
    ]
    result = build_schedule(scenario, trip, traveler_ids=["noa", "ran"], requests=requests)
    assert result.days[0].items[1].start >= "13:30"
    assert result.days[0].items[-1].traveler_ids == ["noa", "ran"]
    assert result.days[1].items[0].end > result.days[1].items[1].start
    assert not any(find_overlaps(day) for day in result.days)
    assert not result.tradeoffs


def test_rejected_activities_explain_accessibility_and_diet(repository):
    scenario = repository.load_scenario("s1")
    trip = tickets(scenario, "T-ATH-F1", "T-ATH-R2", ["dana", "itai"])
    requests = [ActivityRequest("A-ATH-03", ["dana"]), ActivityRequest("A-ATH-07", ["itai"])]
    result = build_schedule(scenario, trip, traveler_ids=["dana", "itai"], requests=requests)
    assert all(not day.items for day in result.days)
    assert any(t.traveler_id == "dana" and "14" in t.reason for t in result.tradeoffs)
    assert any(t.traveler_id == "itai" and "צמחונ" in t.reason for t in result.tradeoffs)


@pytest.mark.parametrize("request_id, guests", [
    ("unknown", ["noa"]), ("A-ATH-01", ["noa"]), ("A-ETH-01", ["ran"]), ("A-ETH-01", []),
])
def test_invalid_requests_cannot_invent_activities_or_participants(repository, request_id, guests):
    scenario = repository.load_scenario("s1")
    trip = tickets(scenario, "T-ETH-F1", "T-ETH-R2", ["noa"])
    with pytest.raises(ValueError):
        build_schedule(scenario, trip, traveler_ids=["noa"], requests=[ActivityRequest(request_id, guests)])


@pytest.mark.parametrize("scenario_id, first_day", [("s1", 7), ("s2", 11), ("s3", 21), ("s4", 7)])
def test_official_trip_dates_include_departure_and_return(scenario_id, first_day):
    scenario = TravelRepository().load_scenario(scenario_id)
    dates, nights = get_trip_dates(scenario)
    assert dates == [date(2027, 3, day) for day in range(first_day, first_day + 5)]
    assert nights == 4


@pytest.mark.parametrize("expected_dates", [
    [date(2027, 3, 7)],
    [date(2027, 4, 30), date(2027, 5, 1)],
    [date(2027, 12, 31), date(2028, 1, 1), date(2028, 1, 2)],
    [date(2027, 2, 28), date(2027, 3, 1)],
    [date(2028, 2, 28), date(2028, 2, 29), date(2028, 3, 1)],
])
def test_trip_dates_at_calendar_boundaries(expected_dates):
    scenario = TravelRepository().load_scenario("s1")
    scenario.trip.start_date = expected_dates[0]
    scenario.trip.end_date = expected_dates[-1]
    dates, nights = get_trip_dates(scenario)
    assert dates == expected_dates
    assert nights == len(expected_dates) - 1


def test_trip_dates_reject_reversed_dates_after_a_scenario_change():
    scenario = TravelRepository().load_scenario("s1")
    scenario.trip.end_date = date(2027, 3, 6)
    with pytest.raises(ValueError, match="end date precedes"):
        get_trip_dates(scenario)


def test_transport_service_days_match_the_catalog_for_a_full_week(repository):
    world = repository.load_world()
    for offset in range(7):
        day = date(2027, 3, 7) + timedelta(days=offset)
        for destination in world.rules.destinations:
            for direction in ("outbound", "return"):
                expected = {option.id for option in repository.list_transport(destination, direction, day)}
                available = {
                    option.id for option in world.transport.values()
                    if transport_available(option, day, direction=direction, destination=destination)
                }
                assert available == expected
                if day == date(2027, 3, 13):
                    assert not available


def test_transport_matches_trip_boundaries_route_and_direction(repository):
    scenario = repository.load_scenario("s2")
    first, last = scenario.trip.start_date, scenario.trip.end_date
    outbound = repository.get_transport("T-ETH-F1")
    inbound = repository.get_transport("T-ETH-R1")
    assert transport_available(outbound, first, direction="outbound", destination="ETH", scenario=scenario)
    assert transport_available(inbound, last, direction="return", destination="ETH", scenario=scenario)
    assert not transport_available(outbound, last, scenario=scenario)
    assert not transport_available(inbound, first, scenario=scenario)
    assert not transport_available(outbound, first, direction="return")
    assert not transport_available(inbound, last, destination="ATH")
    scenario.destinations_allowed = ["ATH"]
    assert not transport_available(outbound, first, scenario=scenario)


def test_flight_and_bus_have_individual_arrival_and_departure_windows(repository):
    scenario = repository.load_scenario("s2")
    rules = repository.load_world().rules
    transport = tickets(scenario, "T-ETH-F1", "T-ETH-R2", ["noa"])
    transport += tickets(scenario, "T-ETH-B1", "T-ETH-B2", ["ran"])
    for traveler_id, earliest, latest in [("noa", 8 * 60 + 55, 16 * 60), ("ran", 13 * 60 + 30, 8 * 60)]:
        first, middle, last = scenario.trip.start_date, date(2027, 3, 13), scenario.trip.end_date
        assert get_daily_window(scenario, traveler_id, transport, rules, first, repository=repository) == DailyWindow(
            first, traveler_id, "ETH", earliest, 1440
        )
        assert get_daily_window(scenario, traveler_id, transport, rules, middle, repository=repository) == DailyWindow(
            middle, traveler_id, "ETH", 0, 1440
        )
        assert get_daily_window(scenario, traveler_id, transport, rules, last, repository=repository) == DailyWindow(
            last, traveler_id, "ETH", 0, latest
        )


def test_day_trip_applies_both_arrival_and_departure_constraints(repository):
    scenario = repository.load_scenario("s1")
    scenario.trip.end_date = scenario.trip.start_date
    transport = tickets(scenario, "T-LON-F1", "T-LON-R2", ["noa"])
    window = get_daily_window(scenario, "noa", transport, repository.load_world().rules, scenario.trip.start_date)
    assert (window.start_min, window.end_min) == (11 * 60 + 45, 13 * 60 + 15)


def test_daily_window_rejects_inconsistent_bookings_and_context(repository):
    scenario = repository.load_scenario("s2")
    first = scenario.trip.start_date
    rules = repository.load_world().rules
    transport = tickets(scenario, "T-ETH-F1", "T-ETH-R1", ["noa"])
    with pytest.raises(ValueError, match="outside the trip"):
        get_daily_window(scenario, "noa", transport, rules, first - timedelta(days=1))
    with pytest.raises(ValueError, match="Unknown traveler"):
        get_daily_window(scenario, "missing", transport, rules, first)
    with pytest.raises(ValueError, match="Both outbound and return"):
        get_daily_window(scenario, "noa", transport[:1], rules, first)
    with pytest.raises(ValueError, match="Duplicate"):
        get_daily_window(scenario, "noa", transport + [transport[0]], rules, first)
    with pytest.raises(ValueError, match="Mismatched"):
        get_daily_window(scenario, "noa", tickets(scenario, "T-ETH-F1", "T-ATH-R1", ["noa"]), rules, first)
    transport[0].date += timedelta(days=1)
    with pytest.raises(ValueError, match="Invalid travel date"):
        get_daily_window(scenario, "noa", transport, rules, first)


def test_opening_hours_follow_the_calendar_and_local_overrides(repository):
    activity = repository.get_activity("A-ETH-02")
    assert get_opening_hours(activity, date(2027, 3, 11)) == ("08:00", "17:00")
    assert get_opening_hours(activity, date(2027, 3, 12)) == ("08:00", "14:00")
    assert get_opening_hours(activity, date(2027, 3, 13)) is None
    assert get_opening_hours(repository.get_activity("A-ETH-01"), date(2027, 3, 13)) == ("08:30", "17:00")
    assert get_opening_hours(repository.get_activity("A-ATH-02"), date(2027, 3, 22)) is None


def test_activity_slot_accepts_exact_boundaries_and_detects_one_minute_errors(repository):
    traveler = repository.load_scenario("s2").travelers[0]
    activity = repository.get_activity("A-ETH-06")
    window = DailyWindow(date(2027, 3, 12), traveler.id, "ETH", 12 * 60, 15 * 60)
    for start, end in [("12:00", "13:30"), ("13:30", "15:00")]:
        assert check_activity_slot(slot(activity.id, start, end, traveler.id), activity, traveler, window) == []
    short, = check_activity_slot(slot(activity.id, "12:00", "13:29", traveler.id), activity, traveler, window)
    assert (short.expected, short.actual) == ("90", "89")
    late = check_activity_slot(slot(activity.id, "13:30", "15:01", traveler.id), activity, traveler, window)
    assert [v.constraint for v in late] == ["activity", "timing"]
    assert late[1].expected == "15:00" and late[1].actual == "15:01"


def test_detects_baseline_activity_before_arrival(repository):
    scenario = repository.load_scenario("s3")
    traveler = scenario.travelers[0]
    trip = tickets(scenario, "T-ETH-B1", "T-ETH-B2", [traveler.id])
    window = get_daily_window(scenario, traveler.id, trip, repository.load_world().rules, scenario.trip.start_date)
    activity = repository.get_activity("A-ETH-01")
    issue, = check_activity_slot(slot(activity.id, "08:30", "11:30", traveler.id), activity, traveler, window)
    assert (issue.constraint, issue.expected, issue.actual) == ("timing", "13:30", "08:30")
    assert (issue.date, issue.item_id, issue.traveler_id) == (scenario.trip.start_date, activity.id, traveler.id)


@pytest.mark.parametrize("traveler_id, activity_id, start, end, constraint", [
    ("dana", "A-ATH-03", "10:00", "12:30", "steps"),
    ("itai", "A-ATH-07", "12:00", "13:00", "dietary"),
    ("noa", "A-ATH-02", "09:00", "11:00", "activity"),
])
def test_activity_eligibility_only_for_participants(repository, traveler_id, activity_id, start, end, constraint):
    travelers = {t.id: t for t in repository.load_scenario("s3").travelers}
    activity = repository.get_activity(activity_id)
    window = DailyWindow(date(2027, 3, 22), traveler_id, "ATH")
    booking = slot(activity.id, start, end, traveler_id)
    issue, = check_activity_slot(booking, activity, travelers[traveler_id], window)
    assert (issue.constraint, issue.date, issue.traveler_id) == (constraint, window.date, traveler_id)
    assert check_activity_slot(booking, activity, travelers["ran"], window) == []


def test_slot_rejects_wrong_city_activity_or_traveler_window(repository):
    traveler = repository.load_scenario("s1").travelers[0]
    activity = repository.get_activity("A-ATH-03")
    window = DailyWindow(date(2027, 3, 8), traveler.id, "ETH")
    booking = slot(activity.id, "10:00", "12:30", traveler.id)
    city_issue, = check_activity_slot(booking, activity, traveler, window)
    assert (city_issue.expected, city_issue.actual) == ("ETH", "ATH")
    booking.activity_id = "unknown"
    id_issue, = check_activity_slot(booking, activity, traveler, window)
    assert id_issue.constraint == "grounding"
    with pytest.raises(ValueError, match="different traveler"):
        check_activity_slot(booking, activity, traveler, DailyWindow(window.date, "dana", "ETH"))


def test_parallel_groups_and_touching_intervals_are_allowed():
    day = DayPlan(date=date(2027, 3, 12), items=[
        slot("A-ETH-03", "11:00", "13:00", "noa"),
        slot("A-ETH-06", "10:30", "12:00", "itai"),
        slot("A-ETH-01", "08:00", "11:00", "noa"),
    ])
    assert find_overlaps(day) == []


def test_overlaps_are_reported_per_traveler_including_nested_intervals():
    day = DayPlan(date=date(2027, 3, 12), items=[
        slot("third", "11:00", "12:00", "noa"),
        slot("first", "09:00", "14:00", "noa", "ran"),
        slot("second", "10:30", "11:30", "noa", "ran"),
    ])
    issues = find_overlaps(day)
    assert [(v.traveler_id, v.item_id) for v in issues] == [
        ("noa", "second"), ("ran", "second"), ("noa", "third"), ("noa", "third"),
    ]
    assert all(v.constraint == "overlap" and v.date == day.date and v.expected and v.actual for v in issues)
