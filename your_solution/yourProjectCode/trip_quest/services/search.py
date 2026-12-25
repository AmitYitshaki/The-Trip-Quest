"""Search for feasible trip plans, price bounds and validated escalation alternatives."""

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from itertools import combinations
from typing import Literal

from trip_quest.models import (
    AlternativePlan,
    BudgetBreakdown,
    ConstraintViolation,
    CostSummary,
    Destination,
    DocumentRequirement,
    FeasiblePlan,
    Hotel,
    Lodging,
    Money,
    Relaxation,
    RoomBooking,
    Scenario,
    Tradeoff,
    TransportBooking,
    TransportOption,
)
from trip_quest.repository import WEEKDAYS, TravelRepository
from trip_quest.services.budget import calculate_budget, check_budget
from trip_quest.services.eligibility import (
    check_accessibility,
    check_destination,
    check_passport,
    required_documents,
)
from trip_quest.services.scheduling import (
    WISH_CATEGORIES,
    ActivityRequest,
    build_schedule,
    get_daily_window,
    get_trip_dates,
    transport_available,
)
from trip_quest.services.validation import evaluate_wishes, validate_alternatives, validate_plan


_DEFAULT_REPOSITORY = TravelRepository()
_AGORA = Decimal("0.01")
RELAXATIONS: tuple[Relaxation, ...] = ("budget", "passport", "abroad_only", "everyone_travels")
MAX_PLANS = 120
MAX_ROOM_OPTIONS = 120


def _amount(price: Money, units: int = 1) -> Decimal:
    """Round a complete charge to agorot, matching the budget service."""
    return (Decimal(str(price)) * units).quantize(_AGORA, rounding=ROUND_HALF_UP)


def _text(amount: Decimal) -> str:
    """Show a whole amount without decimals and keep agorot visible."""
    if amount == amount.to_integral_value():
        return str(int(amount))
    return str(amount.quantize(_AGORA))


def _minutes(clock: str) -> int:
    hour, minute = map(int, clock.split(":"))
    return hour * 60 + minute


def _relaxations(relaxes: Collection[Relaxation]) -> tuple[Relaxation, ...]:
    """Normalize caller-authorized relaxations into a stable order."""
    if isinstance(relaxes, str):
        raise TypeError("relaxes must be a collection of identifiers")
    selected = set(relaxes)
    unknown = selected - set(RELAXATIONS)
    if unknown:
        raise ValueError(f"Unknown relaxations: {sorted(unknown)}")
    return tuple(relaxation for relaxation in RELAXATIONS if relaxation in selected)


def _party(scenario: Scenario, traveler_ids: Sequence[str] | None) -> tuple[str, ...]:
    """Return the participating traveler IDs in scenario order.

    An explicit list must hold at least one known traveler, each appearing once.
    """
    if traveler_ids is None:
        return tuple(traveler.id for traveler in scenario.travelers)
    if isinstance(traveler_ids, str):
        raise TypeError("traveler_ids must be a collection of identifiers")
    selected = tuple(traveler_ids)
    if not selected or len(selected) != len(set(selected)):
        raise ValueError("Expected a nonempty group of distinct travelers")
    known = [traveler.id for traveler in scenario.travelers]
    unknown = [traveler_id for traveler_id in selected if traveler_id not in known]
    if unknown:
        raise ValueError(f"Unknown traveler IDs: {', '.join(unknown)}")
    return tuple(traveler_id for traveler_id in known if traveler_id in selected)


@dataclass(frozen=True)
class DestinationOption:
    """One scenario destination with the entry findings for the participating party."""

    destination: Destination
    traveler_ids: tuple[str, ...]
    documents: tuple[DocumentRequirement, ...] = ()
    findings: tuple[ConstraintViolation, ...] = ()

    @property
    def admissible(self) -> bool:
        return not self.findings


@dataclass(frozen=True)
class TransportPair:
    """The outbound and return option a party takes on the trip's travel days."""

    outbound: TransportOption
    inbound: TransportOption
    traveler_ids: tuple[str, ...]
    findings: tuple[ConstraintViolation, ...] = ()

    @property
    def admissible(self) -> bool:
        return not self.findings

    @property
    def label(self) -> str:
        return f"{self.outbound.id}+{self.inbound.id}"

    @property
    def price_per_traveler(self) -> Decimal:
        return _amount(self.outbound.price_pp) + _amount(self.inbound.price_pp)

    def bookings(self, scenario: Scenario) -> list[TransportBooking]:
        """Book one leg on each travel day for the whole party."""
        travelers = list(self.traveler_ids)
        return [
            TransportBooking(transport_id=self.outbound.id, date=scenario.trip.start_date, traveler_ids=travelers),
            TransportBooking(transport_id=self.inbound.id, date=scenario.trip.end_date, traveler_ids=travelers),
        ]


@dataclass(frozen=True)
class RoomOption:
    """An admissible room assignment covering every trip night for the whole party."""

    destination: Destination
    stays: tuple[Lodging, ...]
    cost: Decimal
    charges: dict[str, Decimal]

    @property
    def hotel_ids(self) -> tuple[str, ...]:
        return tuple(stay.hotel_id for stay in self.stays)

    @property
    def label(self) -> str:
        return "+".join(self.hotel_ids)


@dataclass(frozen=True)
class MinimumCost:
    """A sound lower bound for the mandatory costs of a candidate before activities."""

    destination: Destination
    traveler_ids: tuple[str, ...]
    transport: Decimal
    lodging: Decimal
    documents: Decimal
    local_transport: Decimal
    per_traveler: dict[str, Decimal]
    findings: tuple[ConstraintViolation, ...] = ()

    @property
    def total(self) -> Decimal:
        return self.transport + self.lodging + self.documents + self.local_transport

    @property
    def within_caps(self) -> bool:
        return not self.findings


@dataclass(frozen=True)
class CandidateEvidence:
    """What was examined in one stage and why it was admitted or rejected."""

    stage: Literal["destination", "transport", "lodging", "cost", "plan"]
    candidate: str
    admitted: bool
    findings: tuple[ConstraintViolation, ...] = ()


@dataclass(frozen=True)
class SearchPreferences:
    """Optional agent proposals that the search tries first without trusting them."""

    destination: Destination | None = None
    transport: tuple[str, str] | None = None
    hotel_id: str | None = None
    requests: tuple[ActivityRequest, ...] | None = None


@dataclass(frozen=True)
class SearchResult:
    """A validated plan, a proven infeasibility or an explicitly limited search."""

    scenario_id: str
    status: Literal["feasible", "infeasible", "incomplete"]
    relaxes: tuple[Relaxation, ...] = ()
    plan: FeasiblePlan | None = None
    costs: CostSummary | None = None
    evidence: tuple[CandidateEvidence, ...] = ()
    violations: tuple[ConstraintViolation, ...] = ()
    limits: tuple[str, ...] = ()

    @property
    def feasible(self) -> bool:
        return self.plan is not None


@dataclass(frozen=True)
class _Candidate:
    destination: Destination
    transport: TransportPair
    room: RoomOption
    lower_bound: Decimal
    potential_unmet: int


@dataclass(frozen=True)
class _Attempt:
    plan: FeasiblePlan
    costs: CostSummary
    score: tuple[int, Money, int]
    findings: tuple[ConstraintViolation, ...]


def enumerate_destination_options(
    scenario: Scenario,
    relaxes: Collection[Relaxation] = (),
    *,
    traveler_ids: Sequence[str] | None = None,
    repository: TravelRepository | None = None,
) -> list[DestinationOption]:
    """Check every destination the scenario allows against the party's entry conditions.

    Each option keeps the findings of the scenario rules, the passport rule for
    every participant and the documents the party would need if it travels there.
    """
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    relaxations = _relaxations(relaxes)
    party = _party(scenario, traveler_ids)
    travelers = {traveler.id: traveler for traveler in scenario.travelers}
    options = []
    for destination in scenario.destinations_allowed:
        findings = list(check_destination(scenario, destination, party, relaxations, repository=catalog))
        documents: tuple[DocumentRequirement, ...] = ()
        try:
            rules = catalog.get_destination_rules(destination)
        except KeyError:
            rules = None  # check_destination already reported the missing rules
        else:
            documents = tuple(required_documents(destination, party, repository=catalog))
            if "passport" not in relaxations:
                for traveler_id in party:
                    findings.extend(check_passport(travelers[traveler_id], rules, scenario.trip.end_date))
        options.append(DestinationOption(
            destination=destination, traveler_ids=party, documents=documents, findings=tuple(findings),
        ))
    return options


def enumerate_transport_options(
    scenario: Scenario,
    destination: Destination,
    traveler_ids: Sequence[str] | None = None,
    *,
    repository: TravelRepository | None = None,
) -> list[TransportPair]:
    """Pair every outbound and return option of a destination for the trip's travel days.

    Options that do not operate on the outbound or return date stay in the list
    with the service-day evidence, so the caller sees the whole candidate space.
    """
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    party = _party(scenario, traveler_ids)
    world = catalog.load_world()
    names = world.rules.days
    outbound = sorted(
        (item for item in world.transport.values() if item.city == destination and item.direction == "outbound"),
        key=lambda item: item.id,
    )
    inbound = sorted(
        (item for item in world.transport.values() if item.city == destination and item.direction == "return"),
        key=lambda item: item.id,
    )
    pairs = []
    for leaving in outbound:
        for coming in inbound:
            findings = []
            for option, travel_date in ((leaving, scenario.trip.start_date), (coming, scenario.trip.end_date)):
                if transport_available(
                    option, travel_date, direction=option.direction, destination=destination, scenario=scenario,
                ):
                    continue
                own_day = WEEKDAYS[travel_date.weekday()]
                findings.append(ConstraintViolation(
                    constraint="transport",
                    item_id=option.id,
                    date=travel_date,
                    message=f"הנסיעה {option.name} ({option.id}) אינה פועלת ביום {names[own_day]} ({travel_date}).",
                    expected=", ".join(option.days),
                    actual=own_day,
                ))
            pairs.append(TransportPair(outbound=leaving, inbound=coming, traveler_ids=party, findings=tuple(findings)))
    pairs.sort(key=lambda pair: (pair.price_per_traveler, pair.outbound.id, pair.inbound.id))
    return pairs


def enumerate_room_options(
    scenario: Scenario,
    destination: Destination,
    traveler_ids: Sequence[str] | None = None,
    *,
    repository: TravelRepository | None = None,
) -> list[RoomOption]:
    """List the admissible room assignments for the whole party over the trip's nights.

    Every way to split the party into single and double rooms is considered. Each
    split contributes the cheapest accessible hotel per room and every hotel that
    can host the entire party, so a quiet hotel stays available to the search.
    Options with the same hotels, room types and per-guest charges appear once,
    because who shares a double room changes neither price nor constraints. The
    cheapest per-room hotels form a valid split across hotels; a preferred hotel
    that cannot host the whole party is not combined with a second hotel.
    """
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    party = _party(scenario, traveler_ids)
    dates, nights = get_trip_dates(scenario)
    if nights <= 0:
        return []
    hotels = sorted(catalog.list_hotels(destination), key=lambda hotel: hotel.id)
    travelers = {traveler.id: traveler for traveler in scenario.travelers}
    capacities = {room_type: catalog.get_room_capacity(room_type) for room_type in ("single", "double")}

    def accessible(guests: tuple[str, ...], hotel: Hotel) -> bool:
        return all(not check_accessibility(travelers[guest], hotel) for guest in guests)

    options: dict[tuple, RoomOption] = {}
    for grouping in _room_groupings(party):
        hosting = []
        for guests in grouping:
            hosts = [hotel for hotel in hotels if accessible(guests, hotel) and _room_offer(hotel, guests, capacities)]
            if not hosts:
                break
            hosting.append((guests, hosts))
        else:
            _store_room_option(
                options, destination, dates, nights,
                [_select_room(guests, hosts, capacities, price_first=True) for guests, hosts in hosting],
            )
            for hotel in hotels:
                if all(accessible(guests, hotel) and _room_offer(hotel, guests, capacities) for guests in grouping):
                    _store_room_option(
                        options, destination, dates, nights,
                        [_select_room(guests, [hotel], capacities, price_first=False) for guests in grouping],
                    )
    return sorted(options.values(), key=lambda option: (option.cost, option.label, sorted(option.charges.items())))


def _room_groupings(party: tuple[str, ...]) -> list[tuple[tuple[str, ...], ...]]:
    """Split the party into rooms of one or two guests, in a stable order."""
    if not party:
        return [()]
    first, rest = party[0], party[1:]
    groupings = [((first,), *smaller) for smaller in _room_groupings(rest)]
    for index, partner in enumerate(rest):
        others = rest[:index] + rest[index + 1:]
        groupings.extend(((first, partner), *smaller) for smaller in _room_groupings(others))
    return groupings


def _room_offer(hotel: Hotel, guests: tuple[str, ...], capacities: dict[str, int]) -> tuple[Decimal, str] | None:
    """The cheapest room type of a hotel that can hold the guests."""
    offers = [
        (hotel.room_price_per_night[room_type], room_type)
        for room_type in hotel.room_price_per_night
        if capacities[room_type] >= len(guests)
    ]
    return min(offers) if offers else None


def _select_room(
    guests: tuple[str, ...], hosts: Sequence[Hotel], capacities: dict[str, int], *, price_first: bool
) -> tuple[tuple[str, ...], Hotel, str, Decimal]:
    """Pick the hotel and room type for one room, keeping a deterministic tie-break."""
    offers = []
    for hotel in hosts:
        offer = _room_offer(hotel, guests, capacities)
        if offer is None:
            continue
        price, room_type = offer
        order = (price, hotel.id) if price_first else (hotel.id, price)
        offers.append((order, (guests, hotel, room_type, price)))
    return min(offers, key=lambda item: item[0])[1]


def _store_room_option(
    options: dict[tuple, RoomOption],
    destination: Destination,
    dates: Sequence[date],
    nights: int,
    chosen: Sequence[tuple[tuple[str, ...], Hotel, str, Decimal]],
) -> None:
    """Keep the option once, keyed by hotels, room types and the exact charges."""
    grouped: dict[str, list[RoomBooking]] = {}
    cost = Decimal(0)
    charges: dict[str, Decimal] = {}
    for guests, hotel, room_type, price in chosen:
        occupants = sorted(guests)
        grouped.setdefault(hotel.id, []).append(RoomBooking(room_type=room_type, traveler_ids=occupants))
        amount = _amount(price, nights)
        cost += amount
        share, remainder = divmod(int(amount / _AGORA), len(occupants))
        for index, traveler_id in enumerate(occupants):
            agorot = share + (1 if index < remainder else 0)
            charges[traveler_id] = charges.get(traveler_id, Decimal(0)) + agorot * _AGORA
    stays = tuple(
        Lodging(hotel_id=hotel_id, check_in=dates[0], check_out=dates[-1], rooms=rooms)
        for hotel_id, rooms in sorted(grouped.items())
    )
    key = (
        tuple(sorted((stay.hotel_id, room.room_type, len(room.traveler_ids)) for stay in stays for room in stay.rooms)),
        tuple(sorted(charges.items())),
    )
    options.setdefault(key, RoomOption(destination=destination, stays=stays, cost=cost, charges=charges))


def estimate_minimum_cost(
    scenario: Scenario,
    destination: Destination,
    traveler_ids: Sequence[str] | None = None,
    *,
    transport: TransportPair | None = None,
    relaxes: Collection[Relaxation] = (),
    repository: TravelRepository | None = None,
) -> MinimumCost:
    """Bound the mandatory cost of a trip before activities and compare it with the caps.

    Transport is priced per participant from the chosen pair, or from the cheapest
    services that operate on the trip's travel days. Lodging uses the cheapest
    rooms that can cover the party, documents their exact fees and local transport
    its daily rate. Accessibility is ignored on purpose: a restriction can only
    raise the real price, so the bound holds for every complete plan.
    """
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    relaxations = _relaxations(relaxes)
    party = _party(scenario, traveler_ids)
    dates, nights = get_trip_dates(scenario)
    world = catalog.load_world()
    rules = world.rules.destinations[destination]
    findings: list[ConstraintViolation] = []

    if transport is None:
        directions = (("outbound", "הלוך", scenario.trip.start_date), ("return", "חזור", scenario.trip.end_date))
        fares = []
        for direction, label, travel_date in directions:
            prices = [
                _amount(option.price_pp) for option in world.transport.values()
                if option.city == destination and option.direction == direction
                and transport_available(
                    option, travel_date, direction=direction, destination=destination, scenario=scenario,
                )
            ]
            if not prices:
                findings.append(ConstraintViolation(
                    constraint="transport",
                    date=travel_date,
                    message=f"אין נסיעה זמינה בכיוון {label} ל{rules.name} בתאריך {travel_date}.",
                    expected="נסיעה זמינה",
                    actual="אין",
                ))
            fares.append(min(prices, default=Decimal(0)))
        fare = sum(fares, Decimal(0))
    else:
        fare = transport.price_per_traveler

    offers = [
        (_amount(price), catalog.get_room_capacity(room_type))
        for hotel in world.hotels.values() if hotel.city == destination
        for room_type, price in hotel.room_price_per_night.items()
    ]
    one_guest = min((price for price, _ in offers), default=Decimal(0))
    two_guests = min((price for price, capacity in offers if capacity >= 2), default=one_guest)
    nightly = [Decimal(0)]
    for guests in range(1, len(party) + 1):
        best = one_guest + nightly[guests - 1]
        if guests >= 2:
            best = min(best, two_guests + nightly[guests - 2])
        nightly.append(best)
    lodging_total = nightly[len(party)] * nights
    bed_share = min((price / capacity for price, capacity in offers if capacity), default=Decimal(0)) * nights

    documents_total = Decimal(0)
    documents_share = Decimal(0)
    for requirement in required_documents(destination, party, repository=catalog):
        fee = _amount(catalog.get_document_rule(requirement.doc_id).fee_pp_ils)
        documents_total += fee * len(requirement.traveler_ids)
        documents_share += fee
    local_share = _amount(rules.local_transport_pp_per_day, len(dates))

    total = fare * len(party) + lodging_total + documents_total + local_share * len(party)
    per_traveler = {
        traveler_id: fare + bed_share + documents_share + local_share for traveler_id in party
    }
    travelers = {traveler.id: traveler for traveler in scenario.travelers}
    if "budget" not in relaxations:
        def report(label: str, amount: Decimal, cap: Money, traveler_id: str | None = None) -> None:
            excess = amount - _amount(cap)
            if excess <= 0:
                return
            ceiling = _text(_amount(cap))
            findings.append(ConstraintViolation(
                constraint="budget",
                traveler_id=traveler_id,
                expected=ceiling,
                actual=_text(amount),
                message=(
                    f"{label} היא לפחות {_text(amount)} ₪ (חסם תחתון לפני פעילויות), והתקרה היא {ceiling} ₪. "
                    f"כדי לעמוד בתקרה יש להפחית לפחות {_text(excess)} ₪."
                ),
            ))
        report("עלות הטיול לקבוצה", total, scenario.group_budget_ils)
        for traveler_id in party:
            cap = travelers[traveler_id].personal_budget_ils
            if cap is not None:
                report(f"העלות האישית של {travelers[traveler_id].name}", per_traveler[traveler_id], cap, traveler_id)

    return MinimumCost(
        destination=destination,
        traveler_ids=party,
        transport=fare * len(party),
        lodging=lodging_total,
        documents=documents_total,
        local_transport=local_share * len(party),
        per_traveler=per_traveler,
        findings=tuple(findings),
    )


def find_feasible_plan(
    scenario: Scenario,
    constraints: Collection[Relaxation] = (),
    preferences: SearchPreferences | None = None,
    *,
    traveler_ids: Sequence[str] | None = None,
    repository: TravelRepository | None = None,
) -> SearchResult:
    """Search for the best plan that passes every check under the authorized relaxations.

    The candidate space is destinations, transport pairs and room options, each
    filtered by the shared services and priced with a lower bound before a plan is
    built. Among validated plans the search prefers more answered wishes, then a
    lower total price and then more free time. ``constraints`` are the relaxations
    the caller authorizes, and ``preferences`` are agent proposals that are tried
    first but still have to pass the same checks. Every examined stage stays in
    ``evidence``. A search that stops before covering its space reports
    ``incomplete``; ``infeasible`` means the rules eliminated every destination,
    transport pair, room option or price bound.
    """
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    relaxations = _relaxations(constraints)
    party = _party(scenario, traveler_ids)
    hints = preferences if preferences is not None else SearchPreferences()
    travelers = {traveler.id: traveler for traveler in scenario.travelers}
    max_wishes = sum(len(dict.fromkeys(travelers[traveler_id].wishes)) for traveler_id in party)
    evidence: list[CandidateEvidence] = []
    limits: list[str] = []

    options = enumerate_destination_options(scenario, relaxations, traveler_ids=party, repository=catalog)
    evidence.extend(
        CandidateEvidence("destination", option.destination, option.admissible, option.findings)
        for option in options
    )
    destinations = sorted(
        (option for option in options if option.admissible),
        key=lambda option: option.destination != hints.destination,
    )
    candidates: list[_Candidate] = []
    for option in destinations:
        candidates.extend(_search_destination(scenario, option, party, relaxations, catalog, evidence, limits))
    candidates.sort(key=lambda candidate: _order(candidate, hints))

    best: _Attempt | None = None
    attempts = 0
    for candidate in candidates:
        if best is not None:
            # A candidate cannot answer more wishes than it still allows, and a
            # bound above the best price only matters when it could tie the wishes.
            if candidate.potential_unmet > best.score[0]:
                continue
            if candidate.potential_unmet == best.score[0] and candidate.lower_bound > _amount(best.plan.budget.total):
                continue
        if attempts >= MAX_PLANS:
            limits.append(f"החיפוש נבדק עד {MAX_PLANS} הצעות ולכן אינו ממצה את כל האפשרויות.")
            break
        attempt = _attempt(scenario, candidate, party, relaxations, hints.requests, catalog, max_wishes)
        attempts += 1
        evidence.append(CandidateEvidence(
            "plan",
            f"{candidate.destination}:{candidate.transport.label}:{candidate.room.label}",
            not attempt.findings,
            attempt.findings,
        ))
        if not attempt.findings and (best is None or attempt.score < best.score):
            best = attempt

    if best is not None:
        return SearchResult(
            scenario_id=scenario.scenario_id,
            status="feasible",
            relaxes=relaxations,
            plan=best.plan,
            costs=best.costs,
            evidence=tuple(evidence),
            limits=tuple(limits),
        )
    violations = tuple(finding for entry in evidence if not entry.admitted for finding in entry.findings)
    if candidates and not limits:
        limits.append(
            f"נבדקו {attempts} הצעות אפשריות ואף אחת מהן לא עברה את כל הבדיקות; החיפוש אינו מוכיח שאין פתרון."
        )
    return SearchResult(
        scenario_id=scenario.scenario_id,
        status="infeasible" if not candidates and not limits else "incomplete",
        relaxes=relaxations,
        evidence=tuple(evidence),
        violations=violations,
        limits=tuple(limits),
    )


def _order(candidate: _Candidate, hints: SearchPreferences) -> tuple:
    """Try proposals first, then candidates that can still answer more wishes, then price."""
    pair = candidate.transport
    return (
        candidate.destination != hints.destination,
        hints.transport != (pair.outbound.id, pair.inbound.id),
        hints.hotel_id is None or hints.hotel_id not in candidate.room.hotel_ids,
        candidate.potential_unmet,
        candidate.lower_bound,
        pair.label,
        candidate.room.label,
    )


def _wish_potential(
    scenario: Scenario,
    party: tuple[str, ...],
    room: RoomOption,
    hotels: dict[str, Hotel],
    categories: set[str],
) -> int:
    """Count the wishes a candidate can no longer answer, so it is not built in vain.

    Quiet wishes follow the hotels of the room option. Nature and nightlife can
    only be answered when the destination offers such an activity, and a wish
    without any matching rule always ends up waiting in a tradeoff.
    """
    travelers = {traveler.id: traveler for traveler in scenario.travelers}
    muted = 0
    for traveler_id in party:
        for wish in dict.fromkeys(travelers[traveler_id].wishes):
            if wish == "שקט":
                stayed = [
                    hotels[stay.hotel_id] for stay in room.stays
                    if any(traveler_id in booking.traveler_ids for booking in stay.rooms)
                ]
                if not stayed or any(not hotel.quiet for hotel in stayed):
                    muted += 1
            elif wish in WISH_CATEGORIES:
                muted += WISH_CATEGORIES[wish] not in categories
            else:
                muted += 1
    return muted


def _search_destination(
    scenario: Scenario,
    option: DestinationOption,
    party: tuple[str, ...],
    relaxations: tuple[Relaxation, ...],
    catalog: TravelRepository,
    evidence: list[CandidateEvidence],
    limits: list[str],
) -> list[_Candidate]:
    """Examine one admissible destination and return its priced candidates."""
    destination = option.destination
    rules = catalog.get_destination_rules(destination)
    travelers = {traveler.id: traveler for traveler in scenario.travelers}
    pairs = enumerate_transport_options(scenario, destination, traveler_ids=party, repository=catalog)
    evidence.extend(
        CandidateEvidence("transport", f"{destination}:{pair.label}", pair.admissible, pair.findings)
        for pair in pairs
    )
    available = [pair for pair in pairs if pair.admissible]
    if not available:
        evidence.append(CandidateEvidence("transport", destination, False, (ConstraintViolation(
            constraint="transport",
            item_id=destination,
            message=f"אין אפשרות תחבורה זמינה להלוך ולחזור ל{rules.name} בתאריכי הטיול.",
            expected="נסיעה זמינה בשני הכיוונים",
            actual="אין",
        ),)))
        return []
    for hotel in sorted(catalog.list_hotels(destination), key=lambda hotel: hotel.id):
        findings = tuple(
            finding for traveler_id in party for finding in check_accessibility(travelers[traveler_id], hotel)
        )
        evidence.append(CandidateEvidence("lodging", f"{destination}:{hotel.id}", not findings, findings))
    rooms = enumerate_room_options(scenario, destination, party, repository=catalog)
    if not rooms:
        evidence.append(CandidateEvidence("lodging", destination, False, (ConstraintViolation(
            constraint="lodging",
            item_id=destination,
            message=f"אין שיבוץ לינה כשיר לכל המשתתפים ב{rules.name}.",
            expected="מלון כשיר לכל משתתף",
            actual="אין",
        ),)))
        return []
    if len(rooms) > MAX_ROOM_OPTIONS:
        rooms = rooms[:MAX_ROOM_OPTIONS]
        limits.append(f"נבדקו {MAX_ROOM_OPTIONS} אפשרויות הלינה הזולות ל{rules.name}; אפשרויות יקרות יותר לא נבדקו.")
    world = catalog.load_world()
    hotels = {hotel.id: hotel for hotel in world.hotels.values()}
    categories = {activity.category for activity in world.activities.values() if activity.city == destination}
    ranked = [(room, _wish_potential(scenario, party, room, hotels, categories)) for room in rooms]
    candidates = []
    for pair in available:
        bound = estimate_minimum_cost(
            scenario, destination, party, transport=pair, relaxes=relaxations, repository=catalog,
        )
        evidence.append(CandidateEvidence("cost", f"{destination}:{pair.label}", bound.within_caps, bound.findings))
        if not bound.within_caps:
            continue
        base = bound.total - bound.lodging
        candidates.extend(_Candidate(destination, pair, room, base + room.cost, muted) for room, muted in ranked)
    return candidates


def _attempt(
    scenario: Scenario,
    candidate: _Candidate,
    party: tuple[str, ...],
    relaxations: tuple[Relaxation, ...],
    requests: Sequence[ActivityRequest] | None,
    catalog: TravelRepository,
    max_wishes: int,
) -> _Attempt:
    """Assemble one complete plan from a candidate, price it and run every check."""
    bookings = candidate.transport.bookings(scenario)
    schedule = build_schedule(
        scenario,
        bookings,
        traveler_ids=party,
        requests=_requests_for(scenario, candidate.destination, party, requests, catalog),
        repository=catalog,
    )
    draft = FeasiblePlan(
        scenario_id=scenario.scenario_id,
        status="feasible",
        destination=candidate.destination,
        traveler_ids=list(party),
        transport=bookings,
        lodging=list(candidate.room.stays),
        days=schedule.days,
        documents=required_documents(candidate.destination, party, repository=catalog),
        budget=BudgetBreakdown(total=0),
        tradeoffs=list(schedule.tradeoffs),
    )
    costs = calculate_budget(draft, scenario, repository=catalog)
    unmet = evaluate_wishes(draft, scenario, repository=catalog)
    unmet_wishes = {(item.traveler_id, item.issue) for item in unmet}
    tradeoffs = [item for item in schedule.tradeoffs if (item.traveler_id, item.issue) not in unmet_wishes] + unmet
    plan = draft.model_copy(update={"budget": costs.budget, "tradeoffs": tradeoffs})
    findings = tuple(validate_plan(plan, scenario, relaxations, repository=catalog))
    free = _free_minutes(scenario, plan, party, bookings, catalog)
    return _Attempt(
        plan=plan,
        costs=costs,
        score=(len(unmet), costs.budget.total, -free),
        findings=findings,
    )


def _free_minutes(
    scenario: Scenario,
    plan: FeasiblePlan,
    party: tuple[str, ...],
    bookings: Sequence[TransportBooking],
    catalog: TravelRepository,
) -> int:
    """Count the unscheduled minutes participants keep inside their daily windows."""
    rules = catalog.get_world_rules()
    free = 0
    for day in plan.days:
        windows = {
            traveler_id: get_daily_window(scenario, traveler_id, bookings, rules, day.date, repository=catalog)
            for traveler_id in party
        }
        for traveler_id, window in windows.items():
            busy = sum(
                _minutes(slot.end) - _minutes(slot.start)
                for slot in day.items if traveler_id in slot.traveler_ids
            )
            free += max(window.end_min - window.start_min - busy, 0)
    return free


def _requests_for(
    scenario: Scenario,
    destination: Destination,
    party: tuple[str, ...],
    requests: Sequence[ActivityRequest] | None,
    catalog: TravelRepository,
) -> list[ActivityRequest] | None:
    """Keep the agent's requests that match the destination and the participating party."""
    if requests is None:
        return None
    dates, _ = get_trip_dates(scenario)
    selected = []
    for request in requests:
        try:
            activity = catalog.get_activity(request.activity_id)
        except KeyError:
            continue
        chosen = tuple(request.traveler_ids)
        if activity.city != destination or not chosen or len(chosen) != len(set(chosen)):
            continue
        if not set(chosen) <= set(party) or (request.day is not None and request.day not in dates):
            continue
        selected.append(ActivityRequest(request.activity_id, chosen, request.day))
    return selected


def generate_alternatives(
    scenario: Scenario,
    violations: Sequence[ConstraintViolation] = (),
    *,
    max_alternatives: int = 4,
    repository: TravelRepository | None = None,
) -> list[AlternativePlan]:
    """Build complete validated alternatives that each release explicit constraints.

    Single relaxations are tried first, then the combinations of two and more. A
    plan is kept only when it fails the original scenario exactly on the declared
    constraints, so every alternative is justified. Releasing ``budget`` prices the
    overrun, ``passport`` names the holder and the validity date needed before
    departure, and ``everyone_travels`` lists the reduced party in ``traveler_ids``;
    travelers blamed by ``violations`` are the first to be left out. The returned
    list passes ``validate_alternatives``.
    """
    catalog = repository if repository is not None else _DEFAULT_REPOSITORY
    travelers = [traveler.id for traveler in scenario.travelers]
    blamed = [item.traveler_id for item in violations if item.traveler_id in travelers]
    exclusions = list(dict.fromkeys(blamed))
    exclusions.extend(traveler_id for traveler_id in travelers if traveler_id not in exclusions)
    alternatives: list[AlternativePlan] = []
    for size in range(1, len(RELAXATIONS) + 1):
        for relaxes in combinations(RELAXATIONS, size):
            if len(alternatives) >= max_alternatives:
                return _validated_alternatives(alternatives, scenario, catalog)
            parties: list[tuple[str, ...] | None] = [None]
            if "everyone_travels" in relaxes:
                parties = [
                    tuple(traveler_id for traveler_id in travelers if traveler_id != excluded)
                    for excluded in exclusions
                ]
                parties = [party for party in parties if party]
            for party in parties:
                result = find_feasible_plan(scenario, relaxes, traveler_ids=party, repository=catalog)
                if result.plan is None or result.costs is None:
                    continue
                alternative = _as_alternative(scenario, result.plan, result.costs, relaxes, party, catalog)
                if _justified(alternative, scenario, catalog):
                    alternatives.append(alternative)
                    if len(alternatives) >= max_alternatives:
                        return _validated_alternatives(alternatives, scenario, catalog)
    return _validated_alternatives(alternatives, scenario, catalog)


def _as_alternative(
    scenario: Scenario,
    plan: FeasiblePlan,
    costs: CostSummary,
    relaxes: tuple[Relaxation, ...],
    party: Sequence[str] | None,
    catalog: TravelRepository,
) -> AlternativePlan:
    """Attach the released constraints and their written price to a validated plan."""
    members = tuple(party) if party is not None else tuple(traveler.id for traveler in scenario.travelers)
    data = plan.model_dump()
    data["relaxes"] = list(relaxes)
    data["tradeoffs"] = [
        item.model_dump() for item in _relaxation_tradeoffs(scenario, plan, costs, relaxes, members, catalog)
    ]
    return AlternativePlan.model_validate(data)


def _relaxation_tradeoffs(
    scenario: Scenario,
    plan: FeasiblePlan,
    costs: CostSummary,
    relaxes: tuple[Relaxation, ...],
    members: tuple[str, ...],
    catalog: TravelRepository,
) -> list[Tradeoff]:
    """Document what each released constraint costs or requires from the traveler."""
    existing = list(plan.tradeoffs)
    issues = {(item.traveler_id, item.issue) for item in existing}
    rules = catalog.get_destination_rules(plan.destination)
    selected = set(members)
    additions: list[Tradeoff] = []
    if "budget" in relaxes:
        for finding in check_budget(costs, scenario):
            if (finding.traveler_id, "budget") not in issues:
                additions.append(Tradeoff(
                    traveler_id=finding.traveler_id,
                    issue="budget",
                    decision="החלופה חורגת מהתקרה שאותה היא משחררת.",
                    reason=finding.message,
                ))
    if "passport" in relaxes:
        for traveler in scenario.travelers:
            if traveler.id not in selected:
                continue
            for finding in check_passport(traveler, rules, scenario.trip.end_date):
                if (traveler.id, "passport") not in issues:
                    additions.append(Tradeoff(
                        traveler_id=traveler.id,
                        issue="passport",
                        decision=f"החלופה משחררת את כלל הדרכון עבור {rules.name}.",
                        reason=(
                            f"{finding.message} כדי לטוס, יש לחדש את הדרכון כך שיהיה תקף עד "
                            f"{finding.expected} לפחות לפני היציאה."
                        ),
                    ))
    if "abroad_only" in relaxes and not rules.abroad and (None, "abroad_only") not in issues:
        additions.append(Tradeoff(
            issue="abroad_only",
            decision=f"היעד {rules.name} אינו בחו״ל.",
            reason="התרחיש מחייב נסיעה לחו״ל, והחלופה משחררת את הדרישה הזו.",
        ))
    if "everyone_travels" in relaxes:
        absent = [traveler.name for traveler in scenario.travelers if traveler.id not in selected]
        if absent and (None, "everyone_travels") not in issues:
            additions.append(Tradeoff(
                issue="everyone_travels",
                decision=f"בחלופה זו נוסעים {len(selected)} מתוך {len(scenario.travelers)} מטיילים.",
                reason=f"{', '.join(absent)} אינו/ה נוסע/ת בחלופה הזו, ואילוץ ההשתתפות של כל המטיילים שוחרר.",
            ))
    return existing + additions


def _justified(plan: AlternativePlan, scenario: Scenario, catalog: TravelRepository) -> bool:
    """The alternative passes under its relaxations and fails the original exactly on them."""
    strict = validate_plan(plan, scenario, repository=catalog)
    active = {finding.constraint for finding in strict}
    if not set(plan.relaxes) <= active:
        return False
    return not validate_plan(plan, scenario, plan.relaxes, repository=catalog)


def _validated_alternatives(
    alternatives: list[AlternativePlan], scenario: Scenario, catalog: TravelRepository
) -> list[AlternativePlan]:
    """Drop any alternative the shared validator rejects or does not need."""
    while alternatives:
        findings = validate_alternatives(alternatives, scenario, repository=catalog)
        indices = [
            int(match[1]) for finding in findings
            if (match := re.match(r"alternatives\[(\d+)\]", finding.item_id or ""))
        ]
        if not indices:
            break
        alternatives.pop(max(indices))
    return alternatives