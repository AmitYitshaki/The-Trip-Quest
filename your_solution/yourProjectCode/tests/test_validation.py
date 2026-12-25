from datetime import timedelta

import pytest
from pydantic import ValidationError

from trip_quest.config import OUTPUT_FORMAT_DIR
from trip_quest.models import AlternativePlan, DayPlan, DocumentRequirement, FeasiblePlan, Scenario
from trip_quest.repository import TravelRepository
from trip_quest.services.budget import calculate_budget
from trip_quest.services.eligibility import required_documents
from trip_quest.services.validation import evaluate_wishes, validate_alternatives, validate_output_schema, validate_plan


@pytest.fixture
def plan():
    return FeasiblePlan.model_validate_json((OUTPUT_FORMAT_DIR / "example_trip_plan.json").read_bytes())


@pytest.fixture
def scenario():
    return Scenario.model_validate_json((OUTPUT_FORMAT_DIR / "example_scenario.json").read_bytes())


def test_wishes_in_official_example_are_satisfied_by_personal_assignments(plan, scenario):
    plan.traveler_ids = None
    before = plan.model_dump()
    assert evaluate_wishes(plan, scenario) == []
    assert plan.model_dump() == before


def test_quiet_outing_does_not_replace_a_quiet_hotel_after_a_move(plan, scenario):
    stay = plan.lodging[0]
    change = stay.check_out - timedelta(days=1)
    last = stay.model_copy(deep=True, update={"check_in": change, "hotel_id": plan.lodging[1].hotel_id})
    stay.check_out = change
    plan.lodging.append(last)
    plan.budget = calculate_budget(plan, scenario).budget
    issue, = evaluate_wishes(plan, scenario)
    assert (issue.traveler_id, issue.issue) == (stay.rooms[0].traveler_ids[0], "שקט")
    assert last.hotel_id in issue.reason and stay.hotel_id not in issue.reason
    assert validate_plan(plan, scenario) == []
    last.hotel_id = stay.hotel_id
    assert evaluate_wishes(plan, scenario) == []


def test_wishes_follow_the_input_and_the_people_attending_each_activity(plan, scenario):
    first, second = scenario.travelers[:2]
    first.wishes = []
    second.wishes = ["טבע", "חיי לילה", "טבע"]
    for day in plan.days:
        for item in day.items:
            if second.id in item.traveler_ids:
                item.traveler_ids.remove(second.id)
    issues = evaluate_wishes(plan, scenario)
    assert [(i.traveler_id, i.issue) for i in issues] == [(second.id, "טבע"), (second.id, "חיי לילה")]
    assert all(i.reason and second.name in i.decision for i in issues)
    plan.days[1].items[0].traveler_ids.append(second.id)
    remaining, = evaluate_wishes(plan, scenario)
    assert remaining.issue == "חיי לילה"


def test_excluded_travelers_have_no_wish_findings_even_if_referenced_in_old_bookings(plan, scenario):
    plan.traveler_ids = [t.id for t in scenario.travelers if not t.wishes]
    for day in plan.days:
        day.items = []
    plan.lodging[0].hotel_id = plan.lodging[-1].hotel_id
    assert evaluate_wishes(plan, scenario) == []


def test_missing_or_irrelevant_catalog_items_cannot_satisfy_wishes(plan, scenario):
    plan.lodging[0].hotel_id = "missing-hotel"
    template = plan.days[0].items[0]
    for day in plan.days:
        day.items = []
    plan.days[1].items = [
        template.model_copy(update={"activity_id": "unknown"}),
        template.model_copy(update={"activity_id": "A-ATH-04"}),
    ]
    plan.days[0].date -= timedelta(days=1)
    plan.days[0].items.append(template.model_copy(update={"activity_id": "A-ETH-01"}))
    assert {t.issue for t in evaluate_wishes(plan, scenario)} == {"שקט", "טבע", "חיי לילה"}


def test_matching_tradeoff_keeps_its_explanation_and_does_not_duplicate(plan, scenario):
    guest = scenario.travelers[0]
    guest.wishes = ["טבע"]
    for day in plan.days:
        day.items = []
    before = plan.model_dump()
    proposed = evaluate_wishes(plan, scenario)
    assert plan.model_dump() == before
    assert len(proposed) == 2
    proposed[0].reason = "נבחר יום מנוחה לבקשת הקבוצה."
    plan.tradeoffs.extend(proposed)
    repeated = evaluate_wishes(plan, scenario)
    assert repeated == proposed
    repeated[0].reason = "ניסוח חדש"
    assert plan.tradeoffs[-2].reason == proposed[0].reason
    assert len(plan.tradeoffs) == len(before["tradeoffs"]) + 2


def test_unknown_preference_requires_human_review_and_stays_soft(plan, scenario):
    guest = scenario.travelers[-1]
    guest.wishes = ["סדנת צילום"]
    issue, = evaluate_wishes(plan, scenario)
    assert (issue.traveler_id, issue.issue) == (guest.id, guest.wishes[0])
    assert "בדיקה ידנית" in issue.decision
    assert validate_plan(plan, scenario) == []


def test_example_references_and_unordered_days_with_free_time(plan, scenario):
    plan.traveler_ids = None
    plan.days.reverse()
    plan.days[1].items = []
    plan.budget = calculate_budget(plan, scenario).budget
    before = plan.model_dump()
    assert validate_plan(plan, scenario) == []
    assert plan.model_dump() == before


def test_scenario_reference_is_optional_only_for_nested_alternatives(plan, scenario):
    plan.scenario_id = "another"
    issue, = validate_plan(plan, scenario)
    assert (issue.constraint, issue.expected, issue.actual) == ("schema", scenario.scenario_id, "another")
    alt = AlternativePlan(**plan.model_dump(exclude={"scenario_id"}), relaxes=["budget"])
    assert validate_plan(alt, scenario) == []


def test_missing_duplicate_and_extra_dates_are_reported_together_after_edits(plan, scenario):
    first, last = scenario.trip.start_date, scenario.trip.end_date
    extra = last + timedelta(days=1)
    plan.days = plan.days[1:-1]
    repeated = plan.days[0].date
    plan.days.extend([DayPlan(date=repeated, items=[]), DayPlan(date=extra, items=[])])
    with pytest.raises(ValidationError, match="date"):
        FeasiblePlan.model_validate(plan.model_dump())
    findings = validate_plan(plan, scenario)
    assert [(i.date, i.expected, i.actual) for i in findings if i.constraint == "days"] == [
        (first, "1", "0"), (repeated, "1", "2"), (last, "1", "0"), (extra, "0", "1"),
    ]


def test_invalid_catalog_entries_do_not_hide_invalid_assignments(plan, scenario):
    plan.transport[0].transport_id = "unknown-ticket"
    plan.transport[0].traveler_ids.append("outsider")
    stay = plan.lodging[0]
    stay.hotel_id = "unknown-hotel"
    stay.rooms[0].traveler_ids[0] = "outsider"
    slot = plan.days[0].items[0]
    slot.activity_id = "unknown-activity"
    slot.traveler_ids.append("outsider")
    plan.documents = [DocumentRequirement(doc_id="unknown-document", traveler_ids=["outsider"])]
    findings = validate_plan(plan, scenario)
    assert {(i.constraint, i.item_id) for i in findings if i.item_id and i.constraint != "traveler"} == {
        ("transport", "unknown-ticket"), ("lodging", "unknown-hotel"),
        ("grounding", "unknown-activity"), ("documents", "unknown-document"),
    }
    travelers = [i for i in findings if i.constraint == "traveler"]
    assert len(travelers) == 4
    assert all(i.traveler_id == "outsider" for i in travelers)
    assert {(i.item_id, i.date) for i in travelers} == {
        ("unknown-ticket", plan.transport[0].date), ("unknown-hotel", stay.check_in),
        ("unknown-activity", plan.days[0].date), ("unknown-document", None),
    }


def test_catalog_entries_must_apply_to_the_selected_destination(plan, scenario):
    plan.transport[0].transport_id = "T-ATH-F1"
    plan.lodging[0].hotel_id = "H-ATH-1"
    plan.days[0].items[0].activity_id = "A-ATH-01"
    plan.documents = [DocumentRequirement(doc_id="DOC-UK-ETA", traveler_ids=plan.traveler_ids)]
    findings = validate_plan(plan, scenario)
    assert {(i.constraint, i.actual) for i in findings if i.expected == plan.destination} == {
        ("transport", "ATH"), ("lodging", "ATH"), ("activity", "ATH"),
    }
    document, = [i for i in findings if i.constraint == "documents"]
    assert document.item_id == "DOC-UK-ETA"


def test_only_caller_can_authorize_reduced_group_and_assignments_still_use_that_group(plan, scenario):
    alternative = AlternativePlan(**plan.model_dump(), relaxes=["everyone_travels"])
    excluded = alternative.traveler_ids.pop()
    strict = validate_plan(alternative, scenario)
    assert any(i.constraint == "everyone_travels" and i.traveler_id == excluded for i in strict)
    findings = validate_plan(alternative, scenario, relaxes=("everyone_travels",))
    assert findings and all(i.constraint == "traveler" and i.traveler_id == excluded for i in findings)
    assert {i.item_id for i in findings} == {
        *(booking.transport_id for booking in alternative.transport),
        alternative.lodging[-1].hotel_id,
        *(item.activity_id for day in alternative.days for item in day.items if excluded in item.traveler_ids),
    }
    for booking in alternative.transport:
        booking.traveler_ids.remove(excluded)
    alternative.lodging[-1].rooms.pop()
    for day in alternative.days:
        day.items = [item for item in day.items if item.traveler_ids != [excluded]]
        for item in day.items:
            item.traveler_ids = [i for i in item.traveler_ids if i != excluded]
    assert any(i.item_id == "budget.total" for i in validate_plan(alternative, scenario, ("everyone_travels",)))
    alternative.budget = calculate_budget(alternative, scenario).budget
    assert validate_plan(alternative, scenario, relaxes=("everyone_travels",)) == []


def test_document_coverage_combines_entries_and_checks_each_active_holder(plan, scenario):
    plan.destination = "LON"
    excluded = plan.traveler_ids.pop()
    doc_id = "DOC-UK-ETA"
    plan.documents = [
        DocumentRequirement(doc_id=doc_id, traveler_ids=plan.traveler_ids[:2]),
        DocumentRequirement(doc_id=doc_id, traveler_ids=[*plan.traveler_ids[1:-1], excluded]),
    ]
    issues = validate_plan(plan, scenario, relaxes=("everyone_travels", "passport"))
    assert {(i.constraint, i.traveler_id) for i in issues if i.item_id == doc_id} == {
        ("documents", plan.traveler_ids[-1]), ("traveler", excluded),
    }
    plan.documents[1].traveler_ids[-1] = plan.traveler_ids[-1]
    assert not any(i.item_id == doc_id for i in validate_plan(plan, scenario, relaxes=("everyone_travels",)))


def test_booking_dates_are_checked_alongside_daily_coverage(plan, scenario):
    plan.transport[1].date -= timedelta(days=1)
    plan.lodging[0].check_in -= timedelta(days=1)
    plan.days.pop()
    issues = validate_plan(plan, scenario)
    assert {i.constraint for i in issues} >= {"days", "transport", "lodging"}
    assert any(i.item_id == plan.transport[1].transport_id and i.date == plan.transport[1].date for i in issues)
    assert any(i.item_id == plan.lodging[0].hotel_id and i.date == plan.lodging[0].check_in for i in issues)


def test_injected_catalog_applies_to_all_services(plan, scenario, monkeypatch):
    repository = TravelRepository()
    item = plan.days[0].items[0]
    get_activity = repository.get_activity

    def unavailable(activity_id):
        if activity_id == item.activity_id:
            raise KeyError(activity_id)
        return get_activity(activity_id)

    monkeypatch.setattr(repository, "get_activity", unavailable)
    findings = validate_plan(plan, scenario, repository=repository)
    assert findings and all(i.constraint == "grounding" and i.item_id == item.activity_id for i in findings)
    assert validate_plan(plan, scenario) == []


def test_example_survives_all_constraints_and_json_round_trip(plan, scenario):
    restored = FeasiblePlan.model_validate_json(plan.model_dump_json(exclude_none=True))
    assert calculate_budget(restored, scenario).budget.total == restored.budget.total == 17475
    assert validate_plan(restored, scenario) == []
    restored.budget.by_category = None
    assert validate_plan(restored, scenario) == []


def test_passport_relaxation_does_not_waive_entry_documents(plan, scenario):
    plan.destination = "LON"
    plan.transport[0].transport_id = "T-LON-F1"
    plan.transport[1].transport_id = "T-LON-R2"
    for stay in plan.lodging:
        stay.hotel_id = "H-LON-1"
    for day in plan.days:
        day.items = []
    plan.documents = required_documents(plan.destination, plan.traveler_ids)
    plan.budget = calculate_budget(plan, scenario).budget
    traveler = scenario.travelers[-1]
    traveler.passport_expires = scenario.trip.end_date - timedelta(days=1)
    issues = validate_plan(plan, scenario, relaxes=("budget",))
    assert [(i.constraint, i.traveler_id, i.date) for i in issues] == [
        ("passport", traveler.id, scenario.trip.end_date),
    ]
    assert validate_plan(plan, scenario, relaxes=("passport", "budget")) == []
    plan.documents[0].traveler_ids.remove(traveler.id)
    plan.budget = calculate_budget(plan, scenario).budget
    missing, = validate_plan(plan, scenario, relaxes=("passport", "budget"))
    assert (missing.constraint, missing.item_id, missing.traveler_id) == (
        "documents", plan.documents[0].doc_id, traveler.id,
    )


def test_check_only_the_active_travelers_passports(plan, scenario):
    plan.destination = "ATH"
    traveler = scenario.travelers[-1]
    traveler.passport_expires = scenario.trip.end_date
    assert any(i.constraint == "passport" and i.traveler_id == traveler.id for i in validate_plan(plan, scenario))
    plan.traveler_ids.remove(traveler.id)
    issues = validate_plan(plan, scenario, relaxes=("everyone_travels",))
    assert not any(i.constraint == "passport" for i in issues)
    assert any(i.constraint == "traveler" and i.traveler_id == traveler.id for i in issues)


def test_activity_checks_report_personal_access_diet_and_true_overlaps(plan, scenario):
    day = plan.days[1]
    restricted = next(t for t in scenario.travelers if t.max_steps is not None)
    vegetarian = next(t for t in scenario.travelers if t.dietary == "vegetarian")
    day.items[0].activity_id = "A-ETH-03"
    day.items[0].traveler_ids = [restricted.id]
    day.items[1].activity_id = "A-ETH-05"
    day.items[1].traveler_ids = [vegetarian.id]
    day.items[2].traveler_ids = [restricted.id, vegetarian.id]
    day.items[2].start = "13:30"
    plan.budget = calculate_budget(plan, scenario).budget
    issues = validate_plan(plan, scenario)
    assert {(i.constraint, i.traveler_id, i.item_id, i.date) for i in issues} == {
        ("steps", restricted.id, day.items[0].activity_id, day.date),
        ("dietary", vegetarian.id, day.items[1].activity_id, day.date),
        ("overlap", vegetarian.id, day.items[2].activity_id, day.date),
    }


def test_each_traveler_uses_their_own_arrival_and_check_in_buffer(plan, scenario):
    late, early = plan.traveler_ids[:2]
    outbound, inbound = plan.transport
    outbound.traveler_ids.remove(late)
    inbound.traveler_ids.remove(early)
    plan.transport.extend([
        outbound.model_copy(update={"transport_id": "T-ETH-F2", "traveler_ids": [late]}),
        inbound.model_copy(update={"transport_id": "T-ETH-R1", "traveler_ids": [early]}),
    ])
    plan.budget = calculate_budget(plan, scenario).budget
    findings = validate_plan(plan, scenario)
    assert {(i.constraint, i.traveler_id, i.date) for i in findings} == {
        ("timing", late, scenario.trip.start_date), ("timing", early, scenario.trip.end_date),
    }
    assert all(i.item_id and i.expected and i.actual for i in findings)


def test_unpriced_return_does_not_hide_arrival_or_dietary_issues(plan, scenario):
    guest = next(t for t in scenario.travelers if t.dietary == "vegetarian")
    plan.transport[1].transport_id = "unknown"
    first = plan.days[0].items[0]
    first.traveler_ids = [guest.id]
    first.activity_id = "A-ETH-05"
    first.start = "12:00"
    findings = validate_plan(plan, scenario)
    assert {i.constraint for i in findings} == {"transport", "timing", "dietary"}
    assert any(i.item_id == "unknown" for i in findings)
    assert any(i.constraint == "timing" and i.traveler_id == guest.id and i.expected == "13:30" for i in findings)


def test_opening_hours_duration_and_fixed_start_are_checked_in_complete_plan(plan, scenario):
    morning = plan.days[2].items[0]
    morning.start, morning.end = "09:00", "13:00"
    morning.traveler_ids = plan.traveler_ids[:1]
    evening = plan.days[0].items[1]
    evening.end = "19:10"
    evening.traveler_ids = plan.traveler_ids[:1]
    plan.budget = calculate_budget(plan, scenario).budget
    findings = validate_plan(plan, scenario)
    assert {(i.constraint, i.item_id, i.expected) for i in findings} == {
        ("timing", morning.activity_id, "08:00"), ("activity", morning.activity_id, "300"),
        ("activity", evening.activity_id, "17:00–19:00"),
    }


def test_inaccurate_total_remains_an_error_when_budget_caps_are_relaxed(plan, scenario):
    scenario.group_budget_ils = 17000
    scenario.travelers[0].personal_budget_ils = 3000
    plan.budget.total = 17474.99
    plan.budget.by_category.transport += 1
    plan.budget.by_category.lodging -= 1
    before = plan.model_dump()
    findings = validate_plan(plan, scenario)
    assert all(i.constraint == "budget" for i in findings)
    assert [(i.traveler_id, i.actual) for i in findings if i.item_id is None] == [
        (None, "17475"), (scenario.travelers[0].id, "3490"),
    ]
    mismatches = validate_plan(plan, scenario, relaxes=("budget",))
    assert {i.item_id: (i.expected, i.actual) for i in mismatches} == {
        "budget.total": ("17475", "17474.99"),
        "budget.by_category.transport": ("2000", "2001"),
        "budget.by_category.lodging": ("8400", "8399"),
    }
    assert plan.model_dump() == before


def test_unpriceable_assignment_does_not_hide_unrelated_failures(plan, scenario):
    guest = scenario.travelers[0]
    plan.documents = [DocumentRequirement(doc_id="unknown", traveler_ids=[guest.id])]
    plan.transport[0].traveler_ids.append("unknown-guest")
    plan.lodging[0].check_out = plan.lodging[0].check_in
    plan.days[1].items[0].end = "09:15"
    findings = validate_plan(plan, scenario, relaxes=("budget",))
    assert {i.constraint for i in findings} >= {"documents", "traveler", "lodging", "activity"}
    assert not any(i.item_id == "budget.total" for i in findings)


def test_alternative_cannot_apply_its_own_budget_relaxation(plan, scenario):
    scenario.group_budget_ils = 17000
    alternative = AlternativePlan(**plan.model_dump(), relaxes=["budget"])
    issue, = validate_plan(alternative, scenario)
    assert (issue.constraint, issue.expected, issue.actual) == ("budget", "17000", "17475")
    assert validate_plan(alternative, scenario, relaxes=("budget",)) == []


@pytest.fixture
def alternatives(plan, scenario):
    """One expensive proposal and one smaller party within the original cap."""
    scenario.group_budget_ils = 15000
    full = AlternativePlan(**plan.model_dump(), relaxes=["budget"])
    smaller = AlternativePlan(**plan.model_dump(exclude={"scenario_id"}), relaxes=["everyone_travels"])
    absent = smaller.traveler_ids.pop()
    for booking in smaller.transport:
        booking.traveler_ids.remove(absent)
    smaller.lodging[-1].rooms.pop()
    for day in smaller.days:
        day.items = [item for item in day.items if item.traveler_ids != [absent]]
        for item in day.items:
            item.traveler_ids = [t for t in item.traveler_ids if t != absent]
    smaller.budget = calculate_budget(smaller, scenario).budget
    return full, smaller


def test_alternatives_are_independent_and_do_not_change_original_limits(alternatives, scenario):
    full, smaller = alternatives
    before = [scenario.model_dump(), full.model_dump(), smaller.model_dump()]
    assert validate_alternatives(alternatives, scenario) == []
    assert validate_alternatives([full.model_dump(mode="json"), smaller], scenario,
                                 authorized_relaxes=[{"budget"}, {"everyone_travels"}]) == []
    assert before == [scenario.model_dump(), full.model_dump(), smaller.model_dump()]
    assert [i.constraint for i in validate_plan(full, scenario)] == ["budget"]
    assert [i.constraint for i in validate_plan(smaller, scenario)] == ["everyone_travels"]


def test_permissions_are_checked_by_position_without_leaking_between_options(alternatives, scenario):
    issues = validate_alternatives(alternatives, scenario, authorized_relaxes=[{"everyone_travels"}, {"budget"}])
    assert {i.constraint for i in issues} == {"relaxes", "budget", "everyone_travels", "alternatives"}
    assert {i.item_id for i in issues if i.constraint == "relaxes"} == {"budget", "everyone_travels"}
    assert issues[-1].actual == "0"
    with pytest.raises(ValueError, match="per alternative"):
        validate_alternatives(alternatives, scenario, authorized_relaxes=[{"budget"}])


@pytest.mark.parametrize("unused", ["passport", "everyone_travels", "abroad_only"])
def test_each_declared_relaxation_must_address_a_real_constraint(alternatives, scenario, unused):
    alternatives[0].relaxes.append(unused)
    issues = validate_alternatives(alternatives, scenario)
    assert [(i.constraint, i.item_id) for i in issues] == [("relaxes", unused), ("alternatives", None)]
    assert issues[-1].actual == "1"


def test_false_price_is_not_evidence_for_a_budget_relaxation(alternatives, scenario):
    full, smaller = alternatives
    scenario.group_budget_ils = 20000
    full.budget.total += 10000
    issues = validate_alternatives([full, smaller], scenario)
    assert {(i.constraint, i.item_id) for i in issues} >= {("relaxes", "budget"), ("budget", "budget.total")}
    assert issues[-1].actual == "1"


def test_approved_budget_relaxation_still_checks_prices_and_hard_constraints(alternatives, scenario):
    full, smaller = alternatives
    full.budget.total = 1
    full.transport.pop()
    issues = validate_alternatives([full, smaller], scenario, authorized_relaxes=[{"budget"}, {"everyone_travels"}])
    assert any(i.constraint == "budget" and i.item_id == "budget.total" for i in issues)
    assert any(i.constraint == "transport" and i.traveler_id == full.traveler_ids[0] for i in issues)
    assert issues[-1].actual == "1"


def test_two_different_transport_choices_may_use_the_same_combination_of_relaxations(alternatives, scenario):
    full, _ = alternatives
    scenario.abroad_only = True
    full.relaxes.append("abroad_only")
    flight = full.model_copy(deep=True)
    flight.relaxes.reverse()
    flight.transport[0].transport_id = "T-ETH-F1"
    flight.budget = calculate_budget(flight, scenario).budget
    assert validate_alternatives([full, flight], scenario) == []
    flight.relaxes.remove("abroad_only")
    findings = validate_alternatives([full, flight], scenario)
    assert any(i.constraint == "abroad_only" and "2" in i.message for i in findings)


def test_cosmetic_changes_and_booking_splits_are_not_material(alternatives, scenario):
    full, smaller = alternatives
    copy = full.model_copy(deep=True)
    copy.tradeoffs.clear()
    copy.traveler_ids = None
    copy.days.reverse()
    copy.days[1].items.reverse()
    copy.days[1].items[0].traveler_ids.reverse()
    copy.transport.reverse()
    booking = copy.transport[0]
    copy.transport.append(booking.model_copy(update={"traveler_ids": [booking.traveler_ids.pop()]}))
    stay = copy.lodging[0]
    change = stay.check_in + timedelta(days=2)
    copy.lodging.append(stay.model_copy(deep=True, update={"check_in": change}))
    stay.check_out = change
    stay.rooms[0].traveler_ids.reverse()
    copy.lodging.reverse()
    assert validate_plan(copy, scenario, relaxes=["budget"]) == []
    findings = validate_alternatives([full, copy], scenario)
    assert {i.item_id for i in findings} == {"alternatives[1]", None}
    assert findings[-1].actual == "1"
    duplicate, = validate_alternatives([full, smaller, copy], scenario)
    assert duplicate.item_id == "alternatives[2]"


def test_only_complete_distinct_valid_options_count(alternatives, scenario):
    full, smaller = alternatives
    for choices in ([], [full]):
        finding, = validate_alternatives(choices, scenario)
        assert finding.constraint == "alternatives" and finding.actual == str(len(choices))
    assert validate_alternatives([full, smaller], scenario) == []
    smaller.scenario_id = "unrelated"
    smaller.days.pop()
    issues = validate_alternatives([full, smaller], scenario)
    assert {i.constraint for i in issues} >= {"schema", "days", "alternatives"}
    assert issues[-1].actual == "1"


@pytest.mark.parametrize("bad", [
    {"relaxes": []}, {"relaxes": ["budget", "budget"]}, {"budget": None},
    {"relaxes": ["dietary"]}, {"status": "infeasible"}, {"days": []},
])
def test_corrupt_alternative_is_located_and_other_candidates_are_still_checked(alternatives, scenario, bad):
    full, smaller = alternatives
    candidate = {**full.model_dump(), **bad}
    issues = validate_alternatives([candidate, full, smaller], scenario)
    assert issues and all(i.constraint == "schema" and i.item_id.startswith("alternatives[0].") for i in issues)


def test_declaring_a_relaxation_alone_is_not_a_complete_trip(alternatives, scenario):
    findings = validate_alternatives([*alternatives, {"relaxes": ["budget"]}], scenario)
    assert {i.item_id for i in findings} >= {"alternatives[2].transport", "alternatives[2].lodging",
                                            "alternatives[2].days", "alternatives[2].budget"}
    assert all(i.constraint == "schema" for i in findings)


def test_passport_relaxation_requires_an_actual_expiry_and_does_not_waive_other_rules(alternatives, scenario):
    full, _ = alternatives
    athens = full.model_copy(deep=True)
    athens.destination = "ATH"
    athens.relaxes = ["passport"]
    athens.transport[0].transport_id = "T-ATH-F1"
    athens.transport[1].transport_id = "T-ATH-R2"
    for stay in athens.lodging:
        stay.hotel_id = "H-ATH-2"
    for day in athens.days:
        day.items = []
    athens.budget = calculate_budget(athens, scenario).budget
    assert validate_alternatives([full, athens], scenario, authorized_relaxes=[("budget",), ("passport",)]) == []
    scenario.travelers[-1].passport_expires += timedelta(days=365)
    issues = validate_alternatives([full, athens], scenario)
    assert any(i.constraint == "relaxes" and i.item_id == "passport" for i in issues)
    assert issues[-1].actual == "1"


def test_alternative_is_revalidated_after_nested_edits(alternatives, scenario):
    full, smaller = alternatives
    full.relaxes.append("unknown")
    smaller.transport.clear()
    findings = validate_alternatives([full, smaller], scenario)
    assert {i.item_id for i in findings if i.constraint == "schema"} == {
        "alternatives[0].relaxes.1", "alternatives[1].transport",
    }
    assert findings[-1].actual == "0"


def test_official_example_and_complete_escalation_pass_output_schema(plan, alternatives):
    payload = plan.model_dump(mode="json", exclude_none=True)
    assert validate_output_schema(payload) == []
    record = {
        "scenario_id": plan.scenario_id,
        "status": "infeasible",
        "violated_constraints": ["תקציב הקבוצה אינו מספיק להרכב המלא."],
        "question_for_human": "האם להגדיל את התקציב או לצמצם את הקבוצה?",
        "alternatives": [alt.model_dump(mode="json", exclude_none=True) for alt in alternatives],
    }
    assert validate_output_schema(record) == []
    record["alternatives"][1]["transport"][0].pop("date")
    issue, = validate_output_schema(record)
    assert issue.item_id == "alternatives[1].transport[0].date"


@pytest.mark.parametrize("payload, fields", [
    (None, {"$"}), ([], {"$"}), ({}, {"scenario_id", "status"}),
    ({"scenario_id": "s0", "status": "unknown"}, {"status"}),
    ({"scenario_id": "s0", "status": "feasible"}, {"destination", "transport", "lodging", "days", "budget"}),
    ({"scenario_id": "s0", "status": "infeasible"}, {"violated_constraints", "question_for_human", "alternatives"}),
])
def test_schema_reports_missing_fields_for_each_status(payload, fields):
    findings = validate_output_schema(payload)
    assert all(i.constraint == "schema" for i in findings)
    assert {i.item_id for i in findings} == fields


def test_schema_rejects_blank_escalation_and_incomplete_alternatives(plan):
    report = {
        "scenario_id": plan.scenario_id,
        "status": "infeasible",
        "violated_constraints": [" "],
        "question_for_human": "  ",
        "alternatives": [{"relaxes": ["budget"]}, {"relaxes": []}],
    }
    fields = {i.item_id for i in validate_output_schema(report)}
    assert fields >= {"question_for_human", "violated_constraints[0]", "alternatives[0].days",
                      "alternatives[1].relaxes", "alternatives[1].budget"}
    report["alternatives"] = [{**plan.model_dump(mode="json"), "relaxes": ["budget"]}]
    assert any(i.item_id == "alternatives" for i in validate_output_schema(report))


def test_schema_checks_nested_fields_and_prevents_self_relaxation(plan):
    data = plan.model_dump(mode="json", exclude_none=True)
    data["transport"][0].pop("date")
    data["days"][1]["items"][0].pop("end")
    assert {i.item_id for i in validate_output_schema(data)} == {"transport[0].date", "days[1].items[0].end"}
    data = plan.model_dump(mode="json", exclude_none=True)
    data["relaxes"] = ["budget"]
    data["budget"]["total"] = -1
    data["transport"][0]["date"] = "2027-02-30"
    assert {i.item_id for i in validate_output_schema(data)} >= {"relaxes", "budget.total", "transport[0].date"}
