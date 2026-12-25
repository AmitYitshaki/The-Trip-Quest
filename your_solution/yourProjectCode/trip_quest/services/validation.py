"""Collect actionable findings for a typed trip plan or a single alternative."""

from collections import Counter, defaultdict
from collections.abc import Collection
from datetime import date

from trip_quest.models import (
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
