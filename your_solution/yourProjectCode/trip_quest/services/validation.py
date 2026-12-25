"""Collect actionable findings for trip plans and proposed alternatives."""

import json
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from datetime import date, timedelta
from functools import lru_cache

from jsonschema import Draft202012Validator
from pydantic import TypeAdapter, ValidationError

from trip_quest.config import OUTPUT_FORMAT_DIR
from trip_quest.models import (
    AlternativePlan,
    BudgetCategories,
    ConstraintViolation,
    CostSummary,
    DestinationRules,
    Direction,
    PlanDetails,
    Relaxation,
    Scenario,
    Tradeoff,
    TransportOption,
    Traveler,
    TripPlan,
)
from trip_quest.repository import TravelRepository
from trip_quest.services.budget import InvalidCharge, calculate_budget, check_budget
from trip_quest.services.eligibility import check_destination, check_passport
from trip_quest.services.scheduling import (
    DailyWindow,
    WISH_CATEGORIES,
    active_travelers,
    check_activity_slot,
    check_assignment_travelers,
    check_room_assignments,
    check_transport_bookings,
    find_overlaps,
    get_trip_dates,
    transport_available,
    window_from_tickets,
)


_DEFAULT_REPOSITORY = TravelRepository()
_TRIP_PLAN = TypeAdapter(TripPlan)


@lru_cache(maxsize=1)
def _output_schema() -> Draft202012Validator:
    schema = json.loads((OUTPUT_FORMAT_DIR / "trip_plan.schema.json").read_bytes())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _field_path(parts: Collection[str | int]) -> str:
    path = ""
    for part in parts:
        if isinstance(part, int):
            path += f"[{part}]"
        else:
            path += ("." if path else "") + part
    return path or "$"


def validate_output_schema(payload: object) -> list[ConstraintViolation]:
    """Check decoded JSON against the official schema and the status-specific plan models.

    This checks structure only. Catalog, scenario and relaxation checks require
    validate_plan or validate_alternatives with the original scenario.
    """
    findings = []
    checked_objects = set()
    for error in _output_schema().iter_errors(payload):
        path = _field_path(error.absolute_path)
        if error.validator == "required":
            # jsonschema repeats the same parent path for each missing field.
            if path in checked_objects:
                continue
            checked_objects.add(path)
            for key in error.validator_value:
                if key not in error.instance:
                    field = _field_path([*error.absolute_path, key])
                    findings.append(ConstraintViolation(
                        constraint="schema", item_id=field, message=f"חסר שדה חובה: {field}.",
                        expected="שדה חובה", actual="חסר",
                    ))
        else:
            findings.append(ConstraintViolation(
                constraint="schema", item_id=path, message=f"הערך בנתיב {path} אינו תואם לסכמה הרשמית.",
                expected=str(error.validator_value), actual=str(error.validator),
            ))
    if findings:
        return findings

    try:
        _TRIP_PLAN.validate_python(payload)
    except ValidationError as error:
        for detail in error.errors(include_input=False, include_url=False):
            # Pydantic includes the selected union tag, which is not part of the JSON path.
            path = _field_path(detail["loc"][1:])
            findings.append(ConstraintViolation(
                constraint="schema", item_id=path,
                message=f"השדה {path} חסר או אינו תקין עבור סוג התוכנית שנבחר.",
                expected=detail["msg"], actual=detail["type"],
            ))
    return findings


def _quiet_stay_gaps(
    plan: PlanDetails, scenario: Scenario, participants: dict[str, Traveler], catalog: TravelRepository
) -> dict[str, str]:
    """Evaluate quiet lodging for each guest, including hotel changes."""
    dates, nights = get_trip_dates(scenario)
    overnight = dates[:nights]
    covered: dict[str, set[date]] = defaultdict(set)
    noisy: dict[str, dict[str, str]] = defaultdict(dict)
    for stay in plan.lodging:
        try:
            hotel = catalog.get_hotel(stay.hotel_id)
        except KeyError:
            continue
        if hotel.city != plan.destination:
            continue
        booked = [day for day in overnight if stay.check_in <= day < stay.check_out]
        if not booked:
            continue
        for room in stay.rooms:
            for traveler_id in room.traveler_ids:
                covered[traveler_id].update(booked)
                if not hotel.quiet:
                    noisy[traveler_id][hotel.id] = f"{hotel.name} ({hotel.id})"

    gaps = {}
    for traveler in participants.values():
        if "שקט" not in traveler.wishes:
            continue
        if noisy[traveler.id]:
            hotels = ", ".join(noisy[traveler.id].values())
            gaps[traveler.id] = f"בשיבוץ של {traveler.name} נכללה לינה במלון שאינו מסומן כשקט בקטלוג: {hotels}."
        elif len(covered[traveler.id]) < nights:
            gaps[traveler.id] = f"עבור {traveler.name} חסר שיבוץ לינה מאומת לחלק מלילות הטיול."
    return gaps


def evaluate_wishes(
    plan: PlanDetails, scenario: Scenario, *, repository: TravelRepository | None = None
) -> list[Tradeoff]:
    """Return one tradeoff per unmet wish, without changing the plan or vetoing it.

    A matching decision is reused when the plan already explains that exact wish.
    Other tradeoffs, such as accessibility decisions, are outside this evaluation.
    """
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    participants = active_travelers(plan, scenario)
    quiet_gaps = _quiet_stay_gaps(plan, scenario, participants, catalog)
    attendees: dict[str, set[str]] = defaultdict(set)
    for day in plan.days:
        if not scenario.trip.start_date <= day.date <= scenario.trip.end_date:
            continue
        for slot in day.items:
            try:
                activity = catalog.get_activity(slot.activity_id)
            except KeyError:
                continue
            if activity.city == plan.destination:
                attendees[activity.category].update(participants.keys() & slot.traveler_ids)

    existing = {(item.traveler_id, item.issue): item for item in plan.tradeoffs}
    tradeoffs = []
    for traveler_id, traveler in participants.items():
        for wish in dict.fromkeys(traveler.wishes):
            if wish == "שקט":
                if traveler_id not in quiet_gaps:
                    continue
                decision = "העדפת הלינה השקטה לא קיבלה מענה בכל הלילות."
                reason = quiet_gaps[traveler_id]
            elif wish in WISH_CATEGORIES:
                guests = attendees[WISH_CATEGORIES[wish]]
                if traveler_id in guests:
                    continue
                decision = f"המסלול של {traveler.name} אינו כולל פעילות מסוג {wish}."
                if guests:
                    reason = f"פעילויות {wish} נבחרו למטיילים אחרים בקבוצה בלבד."
                else:
                    reason = f"בלוח הטיול אין פעילות שהקטלוג מסווג בתור {wish}."
            else:
                decision = f"ההעדפה של {traveler.name} דורשת בדיקה ידנית."
                reason = "אין בקטלוג כלל התאמה מוגדר להעדפה הזאת."
            documented = existing.get((traveler_id, wish))
            if documented is not None:
                tradeoffs.append(documented.model_copy())
                continue
            tradeoffs.append(Tradeoff(
                traveler_id=traveler_id, issue=wish, decision=decision, reason=reason,
            ))
    return tradeoffs


def _check_documents(
    plan: PlanDetails, participants: dict[str, Traveler], rules: DestinationRules | None, catalog: TravelRepository
) -> list[ConstraintViolation]:
    findings = []
    holders: dict[str, set[str]] = defaultdict(set)
    for document in plan.documents:
        doc_id = document.doc_id
        findings.extend(check_assignment_travelers(document.traveler_ids, participants, doc_id))
        try:
            catalog.get_document_rule(doc_id)
        except KeyError:
            findings.append(ConstraintViolation(
                constraint="documents", item_id=doc_id, message=f"המסמך {doc_id} אינו קיים בקטלוג.",
                expected="מסמך בקטלוג", actual=doc_id,
            ))
            continue
        if rules is not None and doc_id not in rules.documents:
            findings.append(ConstraintViolation(
                constraint="documents", item_id=doc_id,
                message=f"המסמך {doc_id} אינו שייך לדרישות הכניסה של {rules.name}.",
                expected=", ".join(rules.documents) or "ללא מסמכים", actual=doc_id,
            ))
            continue
        holders[doc_id].update(document.traveler_ids)

    if rules is None:
        return findings
    for doc_id in rules.documents:
        for traveler_id, traveler in participants.items():
            if traveler_id not in holders[doc_id]:
                findings.append(ConstraintViolation(
                    constraint="documents", item_id=doc_id, traveler_id=traveler_id,
                    message=f"חסר מסמך {doc_id} עבור {traveler.name}.",
                    expected=doc_id, actual="חסר",
                ))
    return findings


def _check_dates(plan: PlanDetails, scenario: Scenario) -> list[ConstraintViolation]:
    dates, _ = get_trip_dates(scenario)
    expected_dates = set(dates)
    counts = Counter(day.date for day in plan.days)
    findings = []
    for day in sorted(expected_dates | counts.keys()):
        expected = 1 if day in expected_dates else 0
        if counts[day] == expected:
            continue
        if not expected:
            message = f"התאריך {day} נמצא מחוץ לטווח הטיול."
        elif not counts[day]:
            message = f"חסר יום בתוכנית לתאריך {day}."
        else:
            message = f"התאריך {day} מופיע בתוכנית יותר מפעם אחת."
        findings.append(ConstraintViolation(
            constraint="days", date=day, message=message, expected=str(expected), actual=str(counts[day]),
        ))

    return findings


def _check_activities(
    plan: PlanDetails, scenario: Scenario, participants: dict[str, Traveler], catalog: TravelRepository
) -> list[ConstraintViolation]:
    """Apply only unambiguous travel bounds. Ticket errors are reported by the booking check."""
    rules = catalog.get_world_rules()
    tickets: dict[tuple[str, Direction], list[TransportOption]] = defaultdict(list)
    for booking in plan.transport:
        try:
            option = catalog.get_transport(booking.transport_id)
        except KeyError:
            continue
        if transport_available(option, booking.date, destination=plan.destination, scenario=scenario):
            for traveler_id in booking.traveler_ids:
                tickets[traveler_id, option.direction].append(option)

    def ticket(traveler_id: str, direction: Direction) -> TransportOption | None:
        options = tickets[traveler_id, direction]
        return options[0] if len(options) == 1 else None

    findings = []
    for day_plan in plan.days:
        findings.extend(find_overlaps(day_plan))
        windows = {}
        for traveler_id in participants:
            if plan.destination in rules.destinations:
                windows[traveler_id] = window_from_tickets(
                    scenario, traveler_id, plan.destination, rules, day_plan.date,
                    ticket(traveler_id, "outbound"), ticket(traveler_id, "return"),
                )
            else:
                windows[traveler_id] = DailyWindow(day_plan.date, traveler_id, plan.destination)
        for slot in day_plan.items:
            findings.extend(check_assignment_travelers(
                slot.traveler_ids, participants, slot.activity_id, day_plan.date,
            ))
            try:
                activity = catalog.get_activity(slot.activity_id)
            except KeyError:
                findings.append(ConstraintViolation(
                    constraint="grounding", item_id=slot.activity_id, date=day_plan.date,
                    message=f"הפעילות {slot.activity_id} אינה מופיעה בקטלוג.",
                    expected="פעילות בקטלוג", actual=slot.activity_id,
                ))
                continue
            if activity.city != plan.destination:
                findings.append(ConstraintViolation(
                    constraint="activity", item_id=slot.activity_id, date=day_plan.date,
                    message=f"הפעילות {activity.name} שייכת ליעד אחר.",
                    expected=plan.destination, actual=activity.city,
                ))
                continue
            for traveler_id in slot.traveler_ids:
                if traveler_id in participants:
                    findings.extend(check_activity_slot(
                        slot, activity, participants[traveler_id], windows[traveler_id],
                    ))
    return findings


def _check_costs(
    plan: PlanDetails, costs: CostSummary, scenario: Scenario, relaxes: Collection[Relaxation]
) -> list[ConstraintViolation]:
    """Relaxing a cap never authorizes an inaccurate price."""
    findings = check_budget(costs, scenario, relaxes)
    if plan.budget.total != costs.budget.total:
        findings.append(ConstraintViolation(
            constraint="budget", item_id="budget.total",
            message=f"הסכום המדווח הוא {plan.budget.total} ₪. לפי מחירי הקטלוג העלות היא {costs.budget.total} ₪.",
            expected=str(costs.budget.total), actual=str(plan.budget.total),
        ))
    if plan.budget.by_category is not None and costs.budget.by_category is not None:
        calculated = costs.budget.by_category.model_dump()
        for category, reported in plan.budget.by_category.model_dump(exclude_unset=True).items():
            if reported != calculated[category]:
                findings.append(ConstraintViolation(
                    constraint="budget", item_id=f"budget.by_category.{category}",
                    message=f"בסעיף {category} דווחו {reported} ₪, ולפי הקטלוג העלות היא {calculated[category]} ₪.",
                    expected=str(calculated[category]), actual=str(reported),
                ))
    return findings


def validate_plan(
    plan: PlanDetails,
    scenario: Scenario,
    relaxes: Collection[Relaxation] = (),
    *,
    repository: TravelRepository | None = None,
) -> list[ConstraintViolation]:
    """Check a complete trip against the scenario using only caller-authorized relaxations."""
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    findings = []
    scenario_id = getattr(plan, "scenario_id", None)
    if scenario_id is not None and scenario_id != scenario.scenario_id:
        findings.append(ConstraintViolation(
            constraint="schema", item_id=scenario_id, message="מזהה התוכנית אינו תואם לתרחיש שנבדק.",
            expected=scenario.scenario_id, actual=scenario_id,
        ))
    findings.extend(check_destination(
        scenario, plan.destination, plan.traveler_ids, relaxes, repository=catalog,
    ))
    participants = active_travelers(plan, scenario)
    try:
        rules = catalog.get_destination_rules(plan.destination)
    except KeyError:
        # check_destination already reports missing rules.
        rules = None
    if rules is not None and "passport" not in relaxes:
        for traveler in participants.values():
            findings.extend(check_passport(traveler, rules, scenario.trip.end_date))
    findings.extend(check_transport_bookings(plan, scenario, repository=catalog))
    findings.extend(check_room_assignments(plan, scenario, repository=catalog))
    findings.extend(_check_documents(plan, participants, rules, catalog))
    findings.extend(_check_dates(plan, scenario))
    findings.extend(_check_activities(plan, scenario, participants, catalog))
    try:
        costs = calculate_budget(plan, scenario, repository=catalog)
    except (KeyError, InvalidCharge) as error:
        # Do not compare a partial price. Keep the specific item or assignment errors.
        if not any(i.constraint in {"grounding", "traveler", "transport", "lodging", "documents", "destination"}
                   for i in findings):
            findings.append(ConstraintViolation(
                constraint="budget", message="לא ניתן לאמת את מלוא העלות לפי נתוני ההזמנות והקטלוג.",
                expected="מחיר מאומת לכל חיוב", actual=str(error),
            ))
    else:
        findings.extend(_check_costs(plan, costs, scenario, relaxes))
    return findings


def _alternative_key(plan: AlternativePlan, scenario: Scenario) -> tuple:
    """Identify actual choices, independent of display order and booking splits.

    A time change alone does not offer a new choice of activities to a traveler.
    Compare each room by night so splitting the same stay cannot create a second trip.
    """
    travelers = frozenset(active_travelers(plan, scenario))
    tickets = sorted(
        (traveler, booking.transport_id, booking.date)
        for booking in plan.transport for traveler in booking.traveler_ids
    )
    rooms = sorted(
        (stay.check_in + timedelta(days=offset), stay.hotel_id, room.room_type, tuple(sorted(room.traveler_ids)))
        for stay in plan.lodging for offset in range((stay.check_out - stay.check_in).days)
        for room in stay.rooms
    )
    activities = sorted(
        (traveler, slot.activity_id)
        for day in plan.days for slot in day.items for traveler in slot.traveler_ids
    )
    return plan.destination, travelers, tuple(tickets), tuple(rooms), tuple(activities)


def _check_alternative(
    plan: AlternativePlan,
    scenario: Scenario,
    authorized: Collection[Relaxation] | None,
    catalog: TravelRepository,
) -> list[ConstraintViolation]:
    """Verify each requested exception independently against the unmodified scenario."""
    strict = validate_plan(plan, scenario, repository=catalog)
    active = {issue.constraint for issue in strict}
    requested = set(plan.relaxes)
    if authorized is not None:
        requested.intersection_update(authorized)
    approved = requested & active
    # Re-run the actual checks. A budget exception lifts caps but never hides
    # an incorrect catalog price, even though both findings are named "budget".
    remaining = validate_plan(plan, scenario, approved, repository=catalog) if approved else strict
    lifted = Counter(i.constraint for i in strict) - Counter(i.constraint for i in remaining)
    findings = []
    for key in plan.relaxes:
        if authorized is not None and key not in authorized:
            message = f"הסוכן הראשי לא אישר לשחרר את האילוץ {key} בחלופה זו."
        elif key not in lifted:
            message = f"החלופה אינה מפרה את האילוץ {key} בתרחיש המקורי ולכן אין הצדקה לשחררו."
        else:
            continue
        findings.append(ConstraintViolation(
            constraint="relaxes", item_id=key, message=message,
            expected="אילוץ פעיל ומאושר לשחרור", actual=key,
        ))
    return findings + remaining


def validate_alternatives(
    alternatives: Sequence[AlternativePlan | Mapping[str, object]],
    scenario: Scenario,
    *,
    authorized_relaxes: Sequence[Collection[Relaxation]] | None = None,
    repository: TravelRepository | None = None,
) -> list[ConstraintViolation]:
    """Verify proposed alternatives for escalation, without changing the original trip.

    Only a violation verified against the original scenario can be relaxed. The
    lead agent may further restrict each proposal with a grant at the same index.
    An alternative's own relaxes never affect validation of a regular plan.
    """
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    findings = []
    distinct: dict[tuple, int] = {}
    if authorized_relaxes is not None and (
        len(authorized_relaxes) != len(alternatives)
        or any(not isinstance(grant, Collection) or isinstance(grant, str) for grant in authorized_relaxes)
    ):
        raise ValueError("Expected one collection of authorized relaxations per alternative")
    for index, candidate in enumerate(alternatives):
        number = index + 1
        # Revalidate mutable nested lists, even when the input already has a model type.
        data = candidate
        if isinstance(candidate, AlternativePlan):
            data = candidate.model_dump(warnings=False)
            categories = getattr(candidate.budget, "by_category", None)
            if isinstance(categories, BudgetCategories):
                # Preserve the distinction between omitted and explicitly reported zeroes.
                data["budget"]["by_category"] = categories.model_dump(exclude_unset=True)
        try:
            plan = AlternativePlan.model_validate(data)
        except ValidationError as error:
            for detail in error.errors(include_input=False, include_url=False):
                path = ".".join(str(part) for part in detail["loc"]) or "plan"
                findings.append(ConstraintViolation(
                    constraint="schema", item_id=f"alternatives[{index}].{path}",
                    message=f"חלופה {number}: השדה {path} חסר או אינו תקין.",
                    expected="תוכנית חלופית מלאה", actual=detail["type"],
                ))
            continue

        grant = authorized_relaxes[index] if authorized_relaxes is not None else None
        issues = _check_alternative(plan, scenario, grant, catalog)
        if issues:
            findings.extend(issue.model_copy(update={"message": f"חלופה {number}: {issue.message}"}) for issue in issues)
            continue
        key = _alternative_key(plan, scenario)
        if key in distinct:
            findings.append(ConstraintViolation(
                constraint="alternatives", item_id=f"alternatives[{index}]",
                message=f"חלופה {number} חוזרת על הבחירות של חלופה {distinct[key]}.",
                expected="חלופה שונה מהותית", actual=str(distinct[key]),
            ))
        else:
            distinct[key] = number

    if len(distinct) < 2:
        findings.append(ConstraintViolation(
            constraint="alternatives", message=f"נדרשות לפחות שתי חלופות תקינות ושונות מהותית. נמצאו {len(distinct)}.",
            expected="2+", actual=str(len(distinct)),
        ))
    return findings
