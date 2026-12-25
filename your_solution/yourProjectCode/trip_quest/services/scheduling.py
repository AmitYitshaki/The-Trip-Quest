"""Calendar and scheduling rules for the supplied travel scenarios."""

import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from trip_quest.models import (
    Activity,
    ActivitySlot,
    ConstraintViolation,
    DayPlan,
    Destination,
    Direction,
    PlanDetails,
    Scenario,
    TimeOfDay,
    Tradeoff,
    TransportBooking,
    TransportOption,
    Traveler,
    WorldRules,
)
from trip_quest.repository import WEEKDAYS, TravelRepository, WorldData
from trip_quest.services.eligibility import check_accessibility, check_dietary

_DEFAULT_REPOSITORY = TravelRepository()


@dataclass(frozen=True)
class DailyWindow:
    """Local activity bounds for one traveler, in minutes from midnight."""

    date: date
    traveler_id: str
    destination: Destination
    start_min: int = 0
    end_min: int = 24 * 60


def _minutes(clock: TimeOfDay) -> int:
    hour, minute = map(int, clock.split(":"))
    return hour * 60 + minute


def _clock(minutes: int) -> str:
    hour, minute = divmod(minutes, 60)
    return f"{hour:02d}:{minute:02d}"


def get_trip_dates(scenario: Scenario) -> tuple[list[date], int]:
    """Return all trip dates, including both travel days, and the number of nights."""
    trip = scenario.trip.validate_dates()
    nights = (trip.end_date - trip.start_date).days
    dates = [trip.start_date + timedelta(days=offset) for offset in range(nights + 1)]
    return dates, nights


def transport_available(
    option: TransportOption,
    travel_date: date,
    *,
    direction: Direction | None = None,
    destination: Destination | None = None,
    scenario: Scenario | None = None,
) -> bool:
    """Check the service day and any requested route or trip-date constraints."""
    if WEEKDAYS[travel_date.weekday()] not in option.days:
        return False
    if direction is not None and option.direction != direction:
        return False
    if destination is not None and option.city != destination:
        return False
    if scenario is None:
        return True
    outbound = option.direction == "outbound"
    required_date = scenario.trip.start_date if outbound else scenario.trip.end_date
    origin = option.from_city if outbound else option.to
    return (
        travel_date == required_date
        and origin == scenario.trip.origin
        and option.city in scenario.destinations_allowed
    )


def active_travelers(plan: PlanDetails, scenario: Scenario) -> dict[str, Traveler]:
    """Return known members of the selected party, in scenario order."""
    selected = set(plan.traveler_ids) if plan.traveler_ids is not None else None
    return {
        traveler.id: traveler for traveler in scenario.travelers
        if selected is None or traveler.id in selected
    }


def check_assignment_travelers(
    traveler_ids: Sequence[str], participants: dict[str, Traveler], item_id: str, day: date | None = None
) -> list[ConstraintViolation]:
    """Check assignment membership independently of whether the item exists."""
    return [
        ConstraintViolation(
            constraint="traveler",
            message=f"השיבוץ לפריט {item_id} כולל את {traveler_id} שאינו בקבוצת הנוסעים.",
            traveler_id=traveler_id,
            item_id=item_id,
            date=day,
            expected="משתתף בטיול",
            actual=traveler_id,
        )
        for traveler_id in traveler_ids if traveler_id not in participants
    ]


def check_transport_bookings(
    plan: PlanDetails, scenario: Scenario, *, repository: TravelRepository | None = None
) -> list[ConstraintViolation]:
    """Require one ticket per participant and direction, including split groups."""
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    participants = active_travelers(plan, scenario)
    tickets: Counter[tuple[str, Direction]] = Counter()
    findings = []
    required = {"outbound": scenario.trip.start_date, "return": scenario.trip.end_date}
    for booking in plan.transport:
        findings.extend(check_assignment_travelers(
            booking.traveler_ids, participants, booking.transport_id, booking.date,
        ))
        ticket_id, travel_date = booking.transport_id, booking.date

        def report(
            message: str, expected: str, actual: str, item_id: str = ticket_id, day: date = travel_date,
        ) -> None:
            findings.append(ConstraintViolation(
                constraint="transport", message=message, item_id=item_id,
                date=day, expected=expected, actual=actual,
            ))

        try:
            option = catalog.get_transport(booking.transport_id)
        except KeyError:
            report("מזהה הנסיעה אינו מופיע בקטלוג.", "נסיעה בקטלוג", booking.transport_id)
            continue
        if option.city != plan.destination:
            report("הנסיעה שייכת ליעד אחר.", plan.destination, option.city)
            continue
        if not transport_available(option, booking.date):
            report("הנסיעה אינה פועלת ביום שנבחר.", ", ".join(option.days), WEEKDAYS[booking.date.weekday()])
        if booking.date != required[option.direction]:
            report("תאריך הנסיעה אינו תואם לכיוון הנסיעה.", str(required[option.direction]), str(booking.date))
        origin = option.from_city if option.direction == "outbound" else option.to
        if origin != scenario.trip.origin:
            report("הנסיעה אינה תואמת למוצא הטיול.", scenario.trip.origin, origin)
        for traveler_id in booking.traveler_ids:
            if traveler_id in participants:
                tickets[traveler_id, option.direction] += 1

    for traveler_id, traveler in participants.items():
        for direction, day in required.items():
            count = tickets[traveler_id, direction]
            if count != 1:
                label = "הלוך" if direction == "outbound" else "חזור"
                findings.append(ConstraintViolation(
                    constraint="transport", traveler_id=traveler_id, date=day,
                    message=f"עבור {traveler.name} נדרש כרטיס {label} אחד בתאריך {day}, נמצאו {count}.",
                    expected="1", actual=str(count),
                ))
    return findings


def check_room_assignments(
    plan: PlanDetails, scenario: Scenario, *, repository: TravelRepository | None = None
) -> list[ConstraintViolation]:
    """Count beds per participant and night, excluding each stay's checkout date."""
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    participants = active_travelers(plan, scenario)
    dates, nights = get_trip_dates(scenario)
    overnight_dates = dates[:nights]
    beds: Counter[tuple[str, date]] = Counter()
    findings = []
    for stay in plan.lodging:
        for room in stay.rooms:
            findings.extend(check_assignment_travelers(
                room.traveler_ids, participants, stay.hotel_id, stay.check_in,
            ))

        hotel_id, check_in = stay.hotel_id, stay.check_in

        def report(
            message: str, expected: str, actual: str, item_id: str = hotel_id, day: date = check_in,
        ) -> None:
            findings.append(ConstraintViolation(
                constraint="lodging", message=message, item_id=item_id,
                date=day, expected=expected, actual=actual,
            ))

        try:
            hotel = catalog.get_hotel(stay.hotel_id)
        except KeyError:
            report("מזהה המלון אינו מופיע בקטלוג.", "מלון בקטלוג", stay.hotel_id)
            continue
        if hotel.city != plan.destination:
            report("המלון נמצא ביעד אחר.", plan.destination, hotel.city)
            continue
        if stay.check_out <= stay.check_in:
            report("העזיבה חייבת להיות אחרי ההגעה.", f"> {stay.check_in}", str(stay.check_out))
            continue
        if stay.check_in < dates[0] or stay.check_out > dates[-1]:
            report("תאריכי הלינה חורגים מהטיול.", f"{dates[0]}–{dates[-1]}", f"{stay.check_in}–{stay.check_out}")
        stay_nights = [day for day in overnight_dates if stay.check_in <= day < stay.check_out]
        for room in stay.rooms:
            if room.room_type not in hotel.room_price_per_night:
                report("סוג החדר אינו זמין במלון.", ", ".join(hotel.room_price_per_night), room.room_type)
                continue
            capacity = catalog.get_room_capacity(room.room_type)
            if len(room.traveler_ids) > capacity:
                report(f"מספר האורחים בחדר {room.room_type} חורג מהקיבולת.",
                       str(capacity), str(len(room.traveler_ids)))
            for traveler_id in room.traveler_ids:
                if traveler_id not in participants:
                    continue
                for issue in check_accessibility(participants[traveler_id], hotel):
                    findings.append(issue.model_copy(update={"date": stay.check_in}))
                for day in stay_nights:
                    beds[traveler_id, day] += 1

    for traveler_id, traveler in participants.items():
        for day in overnight_dates:
            count = beds[traveler_id, day]
            if count != 1:
                findings.append(ConstraintViolation(
                    constraint="lodging", traveler_id=traveler_id, date=day,
                    message=f"עבור {traveler.name} נדרשת מיטה אחת בלילה של {day}, נמצאו {count}.",
                    expected="1", actual=str(count),
                ))
    return findings


def get_daily_window(
    scenario: Scenario,
    traveler_id: str,
    transport: Sequence[TransportBooking],
    rules: WorldRules,
    day: date,
    *,
    repository: TravelRepository | None = None,
) -> DailyWindow:
    """Derive a traveler's activity window from their own outbound and return tickets."""
    if not scenario.trip.start_date <= day <= scenario.trip.end_date:
        raise ValueError(f"Date {day} is outside the trip")
    if not any(traveler.id == traveler_id for traveler in scenario.travelers):
        raise ValueError(f"Unknown traveler: {traveler_id}")

    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    tickets: dict[Direction, TransportOption] = {}
    for booking in transport:
        if traveler_id not in booking.traveler_ids:
            continue
        option = catalog.get_transport(booking.transport_id)
        if not transport_available(option, booking.date, scenario=scenario):
            raise ValueError(f"Invalid travel date or route for {option.id} on {booking.date}")
        if option.direction in tickets:
            raise ValueError(f"Duplicate {option.direction} ticket for {traveler_id}")
        tickets[option.direction] = option
    if "outbound" not in tickets or "return" not in tickets:
        raise ValueError(f"Both outbound and return tickets are required for {traveler_id}")
    outbound, inbound = tickets["outbound"], tickets["return"]
    if outbound.city != inbound.city:
        raise ValueError(f"Mismatched transport destinations for {traveler_id}")

    return window_from_tickets(scenario, traveler_id, outbound.city, rules, day, outbound, inbound)


def window_from_tickets(
    scenario: Scenario,
    traveler_id: str,
    destination: Destination,
    rules: WorldRules,
    day: date,
    outbound: TransportOption | None,
    inbound: TransportOption | None,
) -> DailyWindow:
    """Apply each known travel bound independently while diagnosing incomplete bookings."""
    transfer = rules.destinations[destination].transfer_min
    start_min, end_min = 0, 24 * 60
    if day == scenario.trip.start_date and outbound is not None:
        start_min = _minutes(outbound.arrive) + transfer
    if day == scenario.trip.end_date and inbound is not None:
        buffer = rules.timing.flight_checkin_buffer_min if inbound.mode == "flight" else rules.timing.bus_buffer_min
        end_min = _minutes(inbound.depart) - buffer - transfer
    return DailyWindow(day, traveler_id, destination, start_min, end_min)


def get_opening_hours(activity: Activity, day: date) -> tuple[TimeOfDay, TimeOfDay] | None:
    """Return local hours for this date, or None when the activity is closed."""
    weekday = WEEKDAYS[day.weekday()]
    if weekday not in activity.days:
        return None
    return activity.hours_override.get(weekday, (activity.open, activity.close))


def _fixed_start(activity: Activity) -> str | None:
    """The catalog records a single daily departure in the activity notes."""
    match = re.search(r"יציאה אחת ביום,\s*((?:[01]\d|2[0-3]):[0-5]\d)\b", activity.notes)
    return match[1] if match else None


def check_activity_slot(
    slot: ActivitySlot, activity: Activity, traveler: Traveler, daily_window: DailyWindow
) -> list[ConstraintViolation]:
    """Validate one participant's scheduled activity against the catalog and travel times."""
    if traveler.id not in slot.traveler_ids:
        return []
    if daily_window.traveler_id != traveler.id:
        raise ValueError("The daily window belongs to a different traveler")

    findings = []

    def report(constraint: str, message: str, expected: str, actual: str) -> None:
        findings.append(ConstraintViolation(
            constraint=constraint,
            message=message,
            traveler_id=traveler.id,
            item_id=slot.activity_id,
            date=daily_window.date,
            expected=expected,
            actual=actual,
        ))

    if slot.activity_id != activity.id:
        report("grounding", "מזהה הפעילות בשיבוץ שונה מהרשומה שנבדקה.", activity.id, slot.activity_id)
        return findings
    if activity.city != daily_window.destination:
        report("activity", f"הפעילות {activity.name} נמצאת ביעד אחר.", daily_window.destination, activity.city)
        return findings
    hours = get_opening_hours(activity, daily_window.date)
    if hours is None:
        report("activity", f"הפעילות {activity.name} סגורה בתאריך שנבחר.", "פתוח", "סגור")
        return findings

    opening, closing = hours
    fixed = _fixed_start(activity)
    if fixed and slot.start != fixed:
        report("timing", f"לפעילות {activity.name} יש יציאה אחת ביום בשעה {fixed}.", fixed, slot.start)
    if slot.start < opening or slot.end > closing:
        report("activity", f"השיבוץ של {activity.name} חורג משעות הפתיחה.",
               f"{opening}–{closing}", f"{slot.start}–{slot.end}")
    start, end = _minutes(slot.start), _minutes(slot.end)
    if end - start < activity.duration_min:
        report("activity", f"הזמן שהוקצה לפעילות {activity.name} קצר מדי.",
               str(activity.duration_min), str(end - start))
    if start < daily_window.start_min:
        report("timing", f"הפעילות מתחילה לפני ההגעה של {traveler.name} ליעד לאחר ההעברה.",
               _clock(daily_window.start_min), slot.start)
    if end > daily_window.end_min:
        report("timing", f"הפעילות מסתיימת אחרי שעת היציאה הנדרשת של {traveler.name} לתחנת החזרה.",
               _clock(daily_window.end_min), slot.end)
    for issue in check_accessibility(traveler, activity) + check_dietary(traveler, activity):
        findings.append(issue.model_copy(update={"date": daily_window.date}))
    return findings


@dataclass(frozen=True)
class ActivityRequest:
    """A proposed outing for a group, optionally tied to a specific day."""

    activity_id: str
    traveler_ids: Sequence[str]
    day: date | None = None


@dataclass
class ScheduleResult:
    days: list[DayPlan]
    tradeoffs: list[Tradeoff]


# Planning defaults, not hard constraints for externally submitted plans.
_REST_MIN = 30
_MEAL_MIN = 60
_MEAL_WINDOWS = ((12 * 60, 15 * 60), (18 * 60, 21 * 60))
WISH_CATEGORIES = {"טבע": "nature", "חיי לילה": "nightlife"}


def _matches_wish(activity: Activity, wish: str) -> bool:
    if wish == "שקט":
        return activity.quiet
    return activity.category == WISH_CATEGORIES.get(wish)


def _meal_time_available(
    window: DailyWindow, slots: Sequence[ActivitySlot], world: WorldData
) -> bool:
    """Reserve a continuous hour or count a catalog meal for this traveler."""
    for start, end in _MEAL_WINDOWS:
        start, end = max(start, window.start_min), min(end, window.end_min)
        if end - start < _MEAL_MIN:
            continue
        cursor = start
        for slot in sorted(slots, key=lambda item: item.start):
            left, right = _minutes(slot.start), _minutes(slot.end)
            if right <= start or left >= end:
                continue
            if left - cursor >= _MEAL_MIN:
                break
            meal = world.activities[slot.activity_id].category == "food"
            if meal and min(right, end) - max(left, start) >= _MEAL_MIN:
                break
            cursor = max(cursor, right)
        else:
            if end - cursor < _MEAL_MIN:
                return False
    return True


def _place_activity(
    day: DayPlan,
    activity: Activity,
    guests: Sequence[Traveler],
    windows: dict[str, DailyWindow],
    world: WorldData,
) -> bool:
    """Find a shared start while allowing disjoint groups to run in parallel."""
    hours = get_opening_hours(activity, day.date)
    if hours is None or any(check_accessibility(t, activity) or check_dietary(t, activity) for t in guests):
        return False
    ids = [t.id for t in guests]
    earliest = max(_minutes(hours[0]), *(windows[i].start_min for i in ids))
    latest = min(_minutes(hours[1]), *(windows[i].end_min for i in ids)) - activity.duration_min
    fixed = _fixed_start(activity)
    if fixed:
        earliest = max(earliest, _minutes(fixed))
        latest = min(latest, _minutes(fixed))
    else:
        earliest = max(earliest, 8 * 60)
    if earliest > latest:
        return False

    busy = {i: [slot for slot in day.items if i in slot.traveler_ids] for i in ids}
    # Try exact boundaries even when transfers or opening hours are off the quarter-hour.
    starts = {earliest, latest}
    for i, slots in busy.items():
        starts.update(max(start, windows[i].start_min) + _MEAL_MIN for start, _ in _MEAL_WINDOWS)
        starts.update(_minutes(slot.end) + _REST_MIN for slot in slots)
    for start in sorted(starts):
        if not earliest <= start <= latest:
            continue
        end = start + activity.duration_min
        if any(start < _minutes(slot.end) + _REST_MIN and end + _REST_MIN > _minutes(slot.start)
               for slots in busy.values() for slot in slots):
            continue
        slot = ActivitySlot(activity_id=activity.id, start=_clock(start), end=_clock(end), traveler_ids=ids)
        if any(check_activity_slot(slot, activity, t, windows[t.id]) for t in guests):
            continue
        if all(_meal_time_available(windows[i], [*busy[i], slot], world) for i in ids):
            day.items.append(slot)
            day.items.sort(key=lambda item: item.start)
            return True
    return False


def _request_tradeoffs(
    request: ActivityRequest, activity: Activity, travelers: dict[str, Traveler]
) -> list[Tradeoff]:
    """Explain the group decision even to guests who could attend individually."""
    reason = "לא נמצא מועד משותף לקבוצה בשעות הפעילות ובחלונות הנסיעה והמנוחה."
    if request.day and not get_opening_hours(activity, request.day):
        reason = f"הפעילות סגורה בתאריך {request.day}."
    elif fixed := _fixed_start(activity):
        reason = f"היציאה היחידה בשעה {fixed} אינה מתאימה ללו״ז הקבוצה."
    for i in request.traveler_ids:
        issues = check_accessibility(travelers[i], activity) + check_dietary(travelers[i], activity)
        if issues:
            reason = issues[0].message
            break
    return [
        Tradeoff(
            traveler_id=i, issue=f"{activity.name} ({activity.id})",
            decision="הפעילות לא שובצה לקבוצה המבוקשת.", reason=reason,
        )
        for i in request.traveler_ids
    ]


def build_schedule(
    scenario: Scenario,
    transport: Sequence[TransportBooking],
    *,
    traveler_ids: Sequence[str] | None = None,
    requests: Sequence[ActivityRequest] | None = None,
    repository: TravelRepository | None = None,
) -> ScheduleResult:
    """Schedule selected outings, or propose a first itinerary when requests are omitted.

    Transport determines the city and each participant's local time bounds. Explicit
    requests restrict the schedule to those activities. Free time uses no catalog IDs.
    """
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    world = catalog.load_world()
    travelers = {t.id: t for t in scenario.travelers}
    ids = list(travelers) if traveler_ids is None else list(traveler_ids)
    if not ids or len(ids) != len(set(ids)) or not set(ids) <= travelers.keys():
        raise ValueError("Expected a nonempty group of distinct scenario travelers")
    dates, _ = get_trip_dates(scenario)
    days = {day: DayPlan(date=day, items=[]) for day in dates}
    windows = {
        day: {i: get_daily_window(scenario, i, transport, world.rules, day, repository=catalog) for i in ids}
        for day in dates
    }
    cities = {window.destination for window in windows[dates[0]].values()}
    if len(cities) != 1:
        raise ValueError("All travelers must visit the same destination")
    destination = cities.pop()
    activities = sorted(
        (a for a in world.activities.values() if a.city == destination),
        key=lambda a: (a.price_pp, a.id),
    )
    tradeoffs: list[Tradeoff] = []

    def scheduled(traveler_id: str, wish: str) -> bool:
        return any(
            traveler_id in slot.traveler_ids and _matches_wish(world.activities[slot.activity_id], wish)
            for day in days.values() for slot in day.items
        )

    # Prefer full days, reserving flexible dates for venues with limited opening days.
    availability = {d: sum(get_opening_hours(a, d) is not None for a in activities) for d in dates}
    travel_days = {dates[0], dates[-1]}

    def day_priority(day: DayPlan) -> tuple[int, bool, int]:
        return len(day.items), day.date in travel_days, availability[day.date]

    def place(activity: Activity, group: Sequence[str], day: date | None = None) -> bool:
        guests = [travelers[i] for i in group]
        choices = [days[day]] if day else sorted(days.values(), key=day_priority)
        return any(_place_activity(choice, activity, guests, windows[choice.date], world) for choice in choices)

    if requests is not None:
        # Reserve dated requests first, then single departures, then flexible outings.
        def priority(request: ActivityRequest) -> tuple[bool, bool]:
            if request.activity_id not in world.activities:
                raise ValueError(f"Unknown activity: {request.activity_id}")
            return request.day is None, _fixed_start(world.activities[request.activity_id]) is None

        for request in sorted(requests, key=priority):
            group = list(request.traveler_ids)
            if not group or len(group) != len(set(group)) or not set(group) <= set(ids):
                raise ValueError(f"Invalid participant group for {request.activity_id}")
            if request.day is not None and request.day not in days:
                raise ValueError(f"Requested day {request.day} is outside the trip")
            activity = world.activities[request.activity_id]
            if activity.city != destination:
                raise ValueError(f"{activity.id} is outside the selected destination")
            if not place(activity, group, request.day):
                tradeoffs.extend(_request_tradeoffs(request, activity, travelers))
    else:
        for i in ids:
            for wish in travelers[i].wishes:
                if scheduled(i, wish):
                    continue
                matches = [a for a in activities if _matches_wish(a, wish)]
                # Prefer a shared outing. Nightlife is opt-in.
                group = [j for j in ids if wish in travelers[j].wishes] if wish == "חיי לילה" else ids
                if any(place(a, group) for a in matches) or len(group) == 1:
                    continue
                for activity in matches:
                    if place(activity, [i]):
                        break

        used = {slot.activity_id for day in days.values() for slot in day.items}
        for day in days.values():
            if day.items:
                continue
            for activity in activities:
                if activity.id in used or activity.category in ("food", "nightlife"):
                    continue
                if place(activity, ids, day.date):
                    used.add(activity.id)
                    break
    for i in ids:
        for wish in travelers[i].wishes:
            if scheduled(i, wish):
                continue
            if not any(_matches_wish(a, wish) for a in activities):
                reason = "אין פעילות תואמת ביעד."
            elif requests is not None:
                reason = "הפעילויות שנבחרו למטייל אינן עונות להעדפה."
            else:
                reason = "לא נמצא שיבוץ מתאים במגבלות הזמן, הנגישות והתזונה."
            tradeoffs.append(Tradeoff(
                traveler_id=i, issue=wish, decision="ההעדפה לא קיבלה מענה בפעילויות הטיול.", reason=reason,
            ))
    return ScheduleResult(days=list(days.values()), tradeoffs=tradeoffs)


def find_overlaps(day_plan: DayPlan) -> list[ConstraintViolation]:
    """Report each pair of overlapping slots once per affected traveler."""
    bookings: dict[str, list[ActivitySlot]] = defaultdict(list)
    findings = []
    for slot in sorted(day_plan.items, key=lambda item: item.start):
        for traveler_id in slot.traveler_ids:
            for previous in bookings[traveler_id]:
                if slot.start < previous.end:
                    findings.append(ConstraintViolation(
                        constraint="overlap",
                        message=f"הפעילויות {previous.activity_id} ו־{slot.activity_id} חופפות עבור {traveler_id}.",
                        traveler_id=traveler_id,
                        item_id=slot.activity_id,
                        date=day_plan.date,
                        expected=f"start >= {previous.end}",
                        actual=slot.start,
                    ))
            bookings[traveler_id].append(slot)
    return findings
