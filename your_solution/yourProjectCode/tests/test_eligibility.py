from datetime import date, timedelta
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from trip_quest.models import ConstraintViolation
from trip_quest.repository import TravelRepository
from trip_quest.services.eligibility import (
    check_accessibility,
    check_destination,
    check_dietary,
    check_passport,
    required_documents,
)


@pytest.fixture
def repository():
    return TravelRepository()


def test_eligibility_evidence_is_complete_after_json_round_trip(repository):
    scenario = repository.load_scenario("s4")
    by_id = {traveler.id: traveler for traveler in scenario.travelers}
    findings = check_destination(scenario, "ETH", ["noa", "noa", "unknown"], repository=repository)
    findings += check_passport(by_id["yael"], repository.get_destination_rules("ATH"), scenario.trip.end_date)
    findings += check_accessibility(by_id["dana"], repository.get_hotel("H-ATH-1"))
    findings += check_dietary(by_id["itai"], repository.get_activity("A-ETH-05"))
    assert {issue.constraint for issue in findings} == {
        "abroad_only", "traveler", "everyone_travels", "passport", "steps", "dietary",
    }
    for issue in findings:
        restored = ConstraintViolation.model_validate_json(issue.model_dump_json(exclude_none=True))
        assert restored == issue
        assert restored.message and restored.constraint
        assert restored.traveler_id or restored.item_id
        assert restored.expected and restored.expected.strip()
        assert restored.actual and restored.actual.strip()


@pytest.mark.parametrize("party, traveler_id, actual", [
    ([], None, "0"),
    ([""], None, "''"),
    ([" "], None, "' '"),
    (["bad id"], None, "'bad id'"),
    (["run"], "run", "run"),
    (["noa", "noa"], "noa", "2"),
])
def test_party_findings_keep_the_scenario_and_input_evidence(repository, party, traveler_id, actual):
    scenario = repository.load_scenario("s3")
    issue, = check_destination(scenario, "LON", party, ["everyone_travels"], repository=repository)
    assert (issue.constraint, issue.item_id, issue.traveler_id) == ("traveler", "s3", traveler_id)
    assert issue.expected and issue.actual == actual


@pytest.mark.parametrize("destination, item_id, actual", [("XXX", "XXX", "XXX"), ("", "s2", "''"), (" ", "s2", "' '")])
def test_invalid_destination_is_reported_with_usable_evidence(repository, destination, item_id, actual):
    scenario = repository.load_scenario("s2")
    issue, = check_destination(scenario, destination, repository=repository)
    assert (issue.constraint, issue.item_id, issue.actual) == ("destination", item_id, actual)
    assert issue.expected == ", ".join(scenario.destinations_allowed)


@pytest.mark.parametrize("scenario_id", ["s1", "s2", "s3", "s4"])
def test_food_eligibility_for_the_official_group(repository, scenario_id):
    scenario = repository.load_scenario(scenario_id)
    activities = repository.load_world().activities.values()
    rejected = {
        (traveler.id, activity.id)
        for traveler in scenario.travelers
        for activity in activities
        if check_dietary(traveler, activity)
    }
    assert rejected == {
        ("itai", "A-ETH-05"), ("itai", "A-ETH-09"),
        ("itai", "A-ATH-07"), ("itai", "A-LON-06"),
    }


@pytest.mark.parametrize("vegetarian_ok, actual", [(False, "vegetarian_ok=false"), (None, "vegetarian_ok=null")])
def test_vegetarian_requires_explicit_food_compatibility(repository, vegetarian_ok, actual):
    scenario = repository.load_scenario("s2")
    traveler = next(t for t in scenario.travelers if t.dietary == "vegetarian")
    activity = repository.get_activity("A-ETH-06")
    assert check_dietary(traveler, activity) == []
    activity.vegetarian_ok = vegetarian_ok
    issue, = check_dietary(traveler, activity)
    assert (issue.constraint, issue.traveler_id, issue.item_id) == ("dietary", traveler.id, activity.id)
    assert issue.expected == "vegetarian_ok=true" and issue.actual == actual
    assert traveler.name in issue.message and activity.name in issue.message
    assert check_dietary(next(t for t in scenario.travelers if t.dietary is None), activity) == []


def test_non_food_activities_are_unaffected_by_dietary_flags(repository):
    traveler = next(t for t in repository.load_scenario("s3").travelers if t.dietary == "vegetarian")
    activity = repository.get_activity("A-ATH-03")
    activity.vegetarian_ok = False
    assert check_dietary(traveler, activity) == []


@pytest.mark.parametrize("scenario_id", ["s1", "s2", "s3", "s4"])
def test_accessibility_for_every_traveler_and_place(repository, scenario_id):
    scenario = repository.load_scenario(scenario_id)
    world = repository.load_world()
    for traveler in scenario.travelers:
        for place in (*world.hotels.values(), *world.activities.values()):
            findings = check_accessibility(traveler, place)
            if traveler.max_steps is None or place.steps <= traveler.max_steps:
                assert findings == []
            else:
                assert len(findings) == 1
                issue = findings[0]
                assert (issue.constraint, issue.traveler_id, issue.item_id) == ("steps", traveler.id, place.id)
                assert (issue.expected, issue.actual) == (str(traveler.max_steps), str(place.steps))


@pytest.mark.parametrize("limit", [0, 10])
@pytest.mark.parametrize("kind", ["hotel", "activity"])
def test_step_limit_is_inclusive_even_with_an_elevator(repository, limit, kind):
    dana = next(t for t in repository.load_scenario("s2").travelers if t.id == "dana")
    dana.max_steps = limit
    place = repository.get_hotel("H-ATH-2") if kind == "hotel" else repository.get_activity("A-ATH-03")
    place.steps = limit
    assert check_accessibility(dana, place) == []
    place.steps = limit + 1
    assert len(check_accessibility(dana, place)) == 1


def test_accessibility_catches_single_agent_stairs_failure_for_dana(repository):
    scenario = repository.load_scenario("s2")
    dana = next(t for t in scenario.travelers if t.id == "dana")
    activity = repository.get_activity("A-ATH-03")
    issue, = check_accessibility(dana, activity)
    assert (issue.expected, issue.actual) == ("10", "14")
    assert dana.name in issue.message and activity.name in issue.message
    assert check_accessibility(next(t for t in scenario.travelers if t.id == "noa"), activity) == []


@pytest.mark.parametrize("destination", ["ETH", "ATH"])
def test_destinations_without_entry_documents(repository, destination):
    assert required_documents(destination, ["noa", "yael"], repository=repository) == []


@pytest.mark.parametrize("scenario_id", ["s1", "s2", "s3", "s4"])
def test_london_requires_one_eta_per_participant(repository, scenario_id):
    scenario = repository.load_scenario(scenario_id)
    party = [traveler.id for traveler in scenario.travelers]
    documents = required_documents("LON", party, repository=repository)
    assert [doc.model_dump(mode="json") for doc in documents] == [
        {"doc_id": "DOC-UK-ETA", "traveler_ids": party}
    ]


def test_entry_documents_use_only_the_active_party_and_keep_a_snapshot(repository):
    scenario = repository.load_scenario("s4")
    party = ["yael", "noa"]
    assert check_destination(scenario, "LON", party, ["everyone_travels"]) == []
    documents = required_documents("LON", party)
    party.append("dana")
    assert documents[0].traveler_ids == ["yael", "noa"]


@pytest.mark.parametrize("party", [[], ["noa", "noa"], [" "], "noa"])
def test_document_requests_require_a_valid_list_of_traveler_ids(repository, party):
    with pytest.raises(ValidationError):
        required_documents("LON", party, repository=repository)


def test_document_requirements_follow_the_supplied_catalog(repository):
    rules = repository.get_destination_rules("LON")
    rules.documents = ["DOC-1", "DOC-2"]
    catalog = Mock(spec=TravelRepository)
    catalog.get_destination_rules.return_value = rules
    documents = required_documents("LON", ["noa", "ran"], repository=catalog)
    assert [doc.doc_id for doc in documents] == ["DOC-1", "DOC-2"]
    documents[0].traveler_ids.clear()
    assert documents[1].traveler_ids == ["noa", "ran"]


@pytest.mark.parametrize("scenario_id", ["s1", "s2", "s3", "s4"])
def test_passports_for_all_travelers_and_destinations(repository, scenario_id):
    scenario = repository.load_scenario(scenario_id)
    for destination in scenario.destinations_allowed:
        rules = repository.get_destination_rules(destination)
        findings = [
            issue for traveler in scenario.travelers
            for issue in check_passport(traveler, rules, scenario.trip.end_date)
        ]
        if destination == "ATH":
            assert [(issue.constraint, issue.traveler_id) for issue in findings] == [("passport", "yael")]
            assert findings[0].date == scenario.trip.end_date
            assert findings[0].expected == scenario.trip.end_date.replace(month=6).isoformat()
            assert findings[0].actual == "2027-05-20"
        else:
            assert findings == []


@pytest.mark.parametrize("end_date, months, cutoff", [
    (date(2027, 3, 25), 3, date(2027, 6, 25)),
    (date(2026, 11, 30), 3, date(2027, 2, 28)),
    (date(2027, 11, 30), 3, date(2028, 2, 29)),
    (date(2027, 12, 31), 3, date(2028, 3, 31)),
    (date(2027, 1, 31), 1, date(2027, 2, 28)),
])
def test_schengen_uses_calendar_months_and_inclusive_cutoff(repository, end_date, months, cutoff):
    rules = repository.get_destination_rules("ATH")
    rules.passport.min_validity_months_after_departure = months
    traveler = repository.load_scenario("s3").travelers[0]
    traveler.passport_expires = cutoff - timedelta(days=1)
    findings = check_passport(traveler, rules, end_date)
    assert len(findings) == 1 and findings[0].expected == cutoff.isoformat()
    assert findings[0].actual == traveler.passport_expires.isoformat()
    assert traveler.name in findings[0].message and rules.name in findings[0].message
    traveler.passport_expires = cutoff
    assert check_passport(traveler, rules, end_date) == []


def test_london_requires_validity_through_last_day_of_stay(repository):
    scenario = repository.load_scenario("s3")
    traveler = scenario.travelers[0]
    rules = repository.get_destination_rules("LON")
    traveler.passport_expires = scenario.trip.end_date
    assert check_passport(traveler, rules, scenario.trip.end_date) == []
    traveler.passport_expires -= timedelta(days=1)
    findings = check_passport(traveler, rules, scenario.trip.end_date)
    assert len(findings) == 1 and findings[0].expected == scenario.trip.end_date.isoformat()


def test_domestic_destination_has_no_passport_requirement(repository):
    scenario = repository.load_scenario("s1")
    traveler = scenario.travelers[0]
    traveler.passport_expires = scenario.today - timedelta(days=1)
    assert check_passport(traveler, repository.get_destination_rules("ETH"), scenario.trip.end_date) == []


@pytest.mark.parametrize("scenario_id", ["s1", "s2", "s3", "s4"])
def test_destination_and_participants_for_all_official_scenarios(repository, scenario_id):
    scenario = repository.load_scenario(scenario_id)
    all_ids = [traveler.id for traveler in scenario.travelers]
    for destination in scenario.destinations_allowed:
        findings = check_destination(scenario, destination, repository=repository)
        expected = ["abroad_only"] if scenario_id == "s4" and destination == "ETH" else []
        assert [finding.constraint for finding in findings] == expected
        assert check_destination(scenario, destination, list(reversed(all_ids)), repository=repository) == findings


def test_destination_must_be_allowed_even_when_abroad_only_is_relaxed(repository):
    scenario = repository.load_scenario("s4").model_copy(update={"destinations_allowed": ["ATH"]})
    findings = check_destination(scenario, "ETH", relaxes=["abroad_only"])
    assert len(findings) == 1
    assert findings[0].constraint == "destination"
    assert (findings[0].item_id, findings[0].expected, findings[0].actual) == ("ETH", "ATH", "ETH")


def test_destination_requires_catalog_rules(repository):
    missing = Mock(spec=TravelRepository)
    missing.get_destination_rules.side_effect = KeyError("ATH")
    findings = check_destination(repository.load_scenario("s2"), "ATH", repository=missing)
    assert [(issue.constraint, issue.item_id) for issue in findings] == [("destination", "ATH")]
    assert findings[0].expected and findings[0].actual


def test_relaxations_are_independent(repository):
    scenario = repository.load_scenario("s4")
    party = [traveler.id for traveler in scenario.travelers if traveler.id != "yael"]
    both = check_destination(scenario, "ETH", party, ["passport", "budget"])
    assert [issue.constraint for issue in both] == ["abroad_only", "everyone_travels"]
    assert both[0].item_id == "ETH" and both[1].traveler_id == "yael"
    assert all(issue.expected and issue.actual for issue in both)
    assert check_destination(scenario, "ETH", party, ["abroad_only"]) == [both[1]]
    assert check_destination(scenario, "ETH", party, ["everyone_travels"]) == [both[0]]
    assert check_destination(scenario, "ETH", party, ["abroad_only", "everyone_travels"]) == []
    assert scenario.abroad_only and len(scenario.travelers) == 5


def test_missing_travelers_are_reported_in_scenario_order(repository):
    scenario = repository.load_scenario("s2")
    findings = check_destination(scenario, "ETH", ["yael", "noa", "ran"])
    assert [issue.traveler_id for issue in findings] == ["dana", "itai"]
    assert all(issue.constraint == "everyone_travels" for issue in findings)


@pytest.mark.parametrize("party", [[], ["unknown"], ["dana", "dana"], ["run", "noa"], [" "]])
def test_invalid_party_remains_invalid_when_partial_group_is_allowed(repository, party):
    scenario = repository.load_scenario("s2")
    findings = check_destination(scenario, "LON", party, ["everyone_travels"])
    assert len(findings) == 1 and findings[0].constraint == "traveler"


def test_string_cannot_be_used_as_a_list_of_relaxations_or_travelers(repository):
    scenario = repository.load_scenario("s4")
    with pytest.raises(TypeError):
        check_destination(scenario, "ETH", relaxes="abroad_only")
    with pytest.raises(TypeError):
        check_destination(scenario, "ATH", traveler_ids="noa")
