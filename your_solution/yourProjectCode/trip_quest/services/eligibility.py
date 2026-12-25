"""Check travel eligibility against the scenario and supplied destination rules."""

from calendar import monthrange
from collections import Counter
from collections.abc import Collection, Sequence
from datetime import date

from pydantic import TypeAdapter, ValidationError

from trip_quest.models import (
    Activity,
    ConstraintViolation,
    Destination,
    DestinationRules,
    DocumentRequirement,
    Hotel,
    Identifier,
    Relaxation,
    Scenario,
    Traveler,
    TravelerIds,
)
from trip_quest.repository import TravelRepository


_DEFAULT_REPOSITORY = TravelRepository()
_IDENTIFIER = TypeAdapter(Identifier)
_TRAVELER_IDS = TypeAdapter(TravelerIds)


def _identifier_evidence(value: str) -> tuple[str | None, str]:
    """Keep malformed input visible as evidence without using it as a record ID."""
    try:
        identifier = _IDENTIFIER.validate_python(value)
    except ValidationError:
        return None, repr(value)
    return identifier, identifier


def check_dietary(traveler: Traveler, activity: Activity) -> list[ConstraintViolation]:
    """Food activities for a vegetarian must explicitly support vegetarian meals."""
    if traveler.dietary != "vegetarian" or activity.category != "food" or activity.vegetarian_ok is True:
        return []

    reason = "חסר מידע על התאמה לצמחונים" if activity.vegetarian_ok is None else "המקום אינו מתאים לצמחונים"
    return [ConstraintViolation(
        constraint="dietary",
        message=f"{traveler.name} זקוק/ה לארוחה צמחונית. בפעילות {activity.name} {reason}.",
        traveler_id=traveler.id,
        item_id=activity.id,
        expected="vegetarian_ok=true",
        actual="vegetarian_ok=null" if activity.vegetarian_ok is None else "vegetarian_ok=false",
    )]


def check_accessibility(traveler: Traveler, place: Hotel | Activity) -> list[ConstraintViolation]:
    """The package's step count includes the full access route, even at hotels with a lift."""
    if traveler.max_steps is None or place.steps <= traveler.max_steps:
        return []
    return [ConstraintViolation(
        constraint="steps",
        message=(
            f"במקום {place.name} יש {place.steps} מדרגות בדרך. "
            f"המגבלה של {traveler.name} היא {traveler.max_steps} מדרגות."
        ),
        traveler_id=traveler.id,
        item_id=place.id,
        expected=str(traveler.max_steps),
        actual=str(place.steps),
    )]


def required_documents(
    destination: Destination,
    traveler_ids: Sequence[str],
    *,
    repository: TravelRepository | None = None,
) -> list[DocumentRequirement]:
    """Build one entry per required document for the party checked by check_destination."""
    party = _TRAVELER_IDS.validate_python(traveler_ids)
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    rules = catalog.get_destination_rules(destination)
    return [DocumentRequirement(doc_id=doc_id, traveler_ids=party) for doc_id in rules.documents]


def check_passport(
    traveler: Traveler, destination_rules: DestinationRules, end_date: date
) -> list[ConstraintViolation]:
    """Apply the travel package's passport rule to one participating traveler."""
    rule = destination_rules.passport
    if rule is None:
        return []

    required_until = end_date
    if rule.type == "schengen":
        months = rule.min_validity_months_after_departure
        if months is None:
            raise ValueError("Missing Schengen passport validity period")
        year_delta, month_index = divmod(end_date.month - 1 + months, 12)
        year, month = end_date.year + year_delta, month_index + 1
        day = min(end_date.day, monthrange(year, month)[1])
        required_until = date(year, month, day)

    if traveler.passport_expires >= required_until:
        return []
    return [ConstraintViolation(
        constraint="passport",
        message=(
            f"הדרכון של {traveler.name} תקף עד {traveler.passport_expires.isoformat()}. "
            f"לנסיעה ל{destination_rules.name} נדרש תוקף עד {required_until.isoformat()} לפחות."
        ),
        traveler_id=traveler.id,
        date=end_date,
        expected=required_until.isoformat(),
        actual=traveler.passport_expires.isoformat(),
    )]


def check_destination(
    scenario: Scenario,
    destination: Destination,
    traveler_ids: Sequence[str] | None = None,
    relaxes: Collection[Relaxation] = (),
    *,
    repository: TravelRepository | None = None,
) -> list[ConstraintViolation]:
    """Check the destination and party under the caller's authorized relaxations.

    Omitting traveler_ids means the entire group. An explicit list must contain
    at least one known traveler, with each person appearing only once.
    """
    if isinstance(traveler_ids, str) or isinstance(relaxes, str):
        raise TypeError("traveler_ids and relaxes must be collections of identifiers")

    findings = []
    if destination not in scenario.destinations_allowed:
        destination_id, actual = _identifier_evidence(destination)
        findings.append(ConstraintViolation(
            constraint="destination",
            message=f'היעד "{destination}" אינו מורשה בתרחיש {scenario.scenario_id}.',
            item_id=destination_id or scenario.scenario_id,
            expected=", ".join(scenario.destinations_allowed),
            actual=actual,
        ))
    else:
        catalog = repository if repository is not None else _DEFAULT_REPOSITORY
        try:
            rules = catalog.get_destination_rules(destination)
        except KeyError:
            findings.append(ConstraintViolation(
                constraint="destination",
                message=f'ליעד "{destination}" חסרים כללים בחבילת הנתונים.',
                item_id=destination,
                expected="כללי יעד בחבילה",
                actual="חסר",
            ))
        else:
            if scenario.abroad_only and not rules.abroad and "abroad_only" not in relaxes:
                findings.append(ConstraintViolation(
                    constraint="abroad_only",
                    message=f"התרחיש מחייב נסיעה לחו״ל, והיעד שנבחר הוא {rules.name} בישראל.",
                    item_id=destination,
                    expected="חו״ל",
                    actual=rules.name,
                ))

    if traveler_ids is None:
        return findings
    if not traveler_ids:
        findings.append(ConstraintViolation(
            constraint="traveler",
            message="תוכנית טיול חייבת לכלול לפחות מטייל אחד.",
            item_id=scenario.scenario_id,
            expected="1+",
            actual="0",
        ))
        return findings

    travelers = {traveler.id: traveler for traveler in scenario.travelers}
    counts = Counter(traveler_ids)
    for traveler_id, count in counts.items():
        if traveler_id not in travelers:
            reported_id, actual = _identifier_evidence(traveler_id)
            findings.append(ConstraintViolation(
                constraint="traveler",
                message=f'מזהה המטייל "{traveler_id}" אינו מופיע בתרחיש {scenario.scenario_id}.',
                traveler_id=reported_id,
                item_id=scenario.scenario_id,
                expected=", ".join(travelers),
                actual=actual,
            ))
        elif count > 1:
            findings.append(ConstraintViolation(
                constraint="traveler",
                message=f"{travelers[traveler_id].name} מופיע/ה יותר מפעם אחת ברשימת המטיילים.",
                traveler_id=traveler_id,
                item_id=scenario.scenario_id,
                expected="1",
                actual=str(count),
            ))

    if "everyone_travels" not in relaxes:
        for traveler_id, traveler in travelers.items():
            if traveler_id not in counts:
                findings.append(ConstraintViolation(
                    constraint="everyone_travels",
                    message=f"{traveler.name} חסר/ה ברשימת המשתתפים בטיול.",
                    traveler_id=traveler_id,
                    item_id=scenario.scenario_id,
                    expected="נוסע/ת",
                    actual="חסר/ה",
                ))
    return findings
