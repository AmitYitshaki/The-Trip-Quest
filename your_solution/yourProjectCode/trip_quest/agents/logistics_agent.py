"""Logistics agent: destination, tickets, rooms and entry documents."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any

from trip_quest.agents.base import (
    Agent,
    amount_text,
    approve,
    carried,
    context_findings,
    finding,
    money,
    revision_action,
    veto,
)
from trip_quest.agents.contracts import LogisticsChoice, LogisticsProposal
from trip_quest.llm import CallContext
from trip_quest.models import (
    AgentDecision,
    ConstraintViolation,
    DestinationRules,
    PlanDetails,
    Relaxation,
    Scenario,
    Traveler,
)
from trip_quest.services import search
from trip_quest.services.eligibility import check_destination, check_passport, required_documents
from trip_quest.services.scheduling import (
    active_travelers,
    check_assignment_travelers,
    check_room_assignments,
    check_transport_bookings,
)

PROPOSE_MAX_TOKENS = 1200
ROOM_MENU_SIZE = 6

LOGISTICS_INSTRUCTIONS = """אתה סוכן הלוגיסטיקה של צוות תכנון טיול. אתה בוחר יעד, כרטיסי הלוך וחזור,
שיבוץ חדרים ומסמכי כניסה עבור קבוצת המטיילים שבתרחיש. כל מזהה חייב להופיע בתפריט המועמדים שקיבלת;
אסור להמציא מזהים, מחירים או שעות.

בחר את היעד, את זוג הנסיעות ואת אפשרות הלינה המתאימים ביותר לאילוצים ולצרכים של המטיילים:
- עמוד בכל האילוצים: יעד מותר, דרכונים, נגישות במדרגות, תקציב הקבוצה והתקרות האישיות.
  המחירים בתפריט כבר מחושבים מהחבילה.
- העדף אפשרות שנותנת מענה לרצונות המטיילים (למשל quiet_ok=true למי שמבקש שקט) ושמחירה נמוך.
- אם קיבלת feedback מהסוכן הראשי, תקן אותו בבחירה החדשה והתייחס אליו ב-summary.
- אם אין אף מועמד אפשרי בתפריט, החזר action=veto עם violations שמסבירים את הפסילה.

החזר action=propose עם payload שמכיל destination, outbound_id, inbound_id ו-room_option_id מהתפריט.
ב-summary כתוב במשפט אחד בעברית למה בחרת בפשרת השיקולים. אפשר להוסיף suggestions לסוכן הראשי.
המסמכים, חלונות הזמן וההזמנות ייגזרו בקוד מהבחירה שלך."""


@dataclass(frozen=True)
class DestinationAssessment:
    """A destination with its entry findings and the lowest price it can cost."""

    option: search.DestinationOption
    bound: search.MinimumCost

    @property
    def admissible(self) -> bool:
        return self.option.admissible


@dataclass(frozen=True)
class _Menu:
    """The compact menu sent to the model and the objects its IDs point to."""

    context: dict[str, Any]
    pairs: dict[tuple[str, str], search.TransportPair]
    rooms: dict[str, search.RoomOption]


class LogisticsAgent(Agent):
    """Chooses the logistics of a trip and answers for their eligibility."""

    role = "logistics"

    def evaluate_destinations(
        self,
        scenario: Scenario,
        *,
        relaxes: Collection[Relaxation] = (),
        traveler_ids: Sequence[str] | None = None,
    ) -> list[DestinationAssessment]:
        """Report every allowed destination with its entry findings and price bound."""
        options = search.enumerate_destination_options(
            scenario, relaxes, traveler_ids=traveler_ids, repository=self.repository,
        )
        return [
            DestinationAssessment(
                option,
                search.estimate_minimum_cost(
                    scenario, option.destination, traveler_ids, relaxes=relaxes, repository=self.repository,
                ),
            )
            for option in options
        ]

    def prepare(
        self,
        scenario: Scenario,
        constraints: Collection[Relaxation] = (),
        feedback: Sequence[ConstraintViolation] = (),
        *,
        traveler_ids: Sequence[str] | None = None,
    ) -> _Menu:
        """Build the candidate menu: admissible destinations, ticket pairs and rooms."""
        relaxes = tuple(item for item in search.RELAXATIONS if item in set(constraints))
        party = tuple(traveler_ids) if traveler_ids is not None else tuple(t.id for t in scenario.travelers)
        assessments = self.evaluate_destinations(scenario, relaxes=relaxes, traveler_ids=party)
        travelers = {traveler.id: traveler for traveler in scenario.travelers}
        quiet_ids = [traveler_id for traveler_id in party if "שקט" in travelers[traveler_id].wishes]
        pairs_index: dict[tuple[str, str], search.TransportPair] = {}
        rooms_index: dict[str, search.RoomOption] = {}
        destinations = []
        rejected = []
        for assessment in assessments:
            destination = assessment.option.destination
            if not assessment.admissible:
                rejected.append({
                    "destination": destination,
                    "findings": [item.message for item in assessment.option.findings],
                })
                continue
            rules = self.repository.get_destination_rules(destination)
            pairs = [
                pair for pair in search.enumerate_transport_options(
                    scenario, destination, traveler_ids=party, repository=self.repository,
                ) if pair.admissible
            ]
            rooms = self._eligible_rooms(scenario, destination, pairs, relaxes, party) if pairs else []
            if not pairs or not rooms:
                reason = "אין זוג נסיעות זמין בתאריכי הטיול." if not pairs else "אין שיבוץ לינה בתקציב ובנגישות."
                rejected.append({"destination": destination, "findings": [reason]})
                continue
            entries = []
            for index, room in enumerate(rooms, 1):
                room_id = f"{destination}-R{index}"
                rooms_index[room_id] = room
                entries.append({
                    "id": room_id,
                    "hotels": list(room.hotel_ids),
                    "layout": self._layout_text(room),
                    "total": money(room.cost),
                    "charges": {
                        traveler_id: money(charge) for traveler_id, charge in sorted(room.charges.items())
                    },
                    "quiet_ok": self._quiet_ok(room, quiet_ids),
                })
            destinations.append({
                "destination": destination,
                "name": rules.name,
                "documents": list(rules.documents),
                "hotels": [
                    {"id": hotel.id, "name": hotel.name, "steps": hotel.steps, "quiet": hotel.quiet}
                    for hotel in sorted(self.repository.list_hotels(destination), key=lambda item: item.id)
                ],
                "minimum_cost_before_activities": money(assessment.bound.total),
                "transport_options": [
                    {
                        "outbound_id": pair.outbound.id,
                        "inbound_id": pair.inbound.id,
                        "outbound": f"{pair.outbound.name} {pair.outbound.depart}-{pair.outbound.arrive}",
                        "inbound": f"{pair.inbound.name} {pair.inbound.depart}-{pair.inbound.arrive}",
                        "price_per_traveler": money(pair.price_per_traveler),
                    }
                    for pair in pairs
                ],
                "room_options": entries,
            })
            for pair in pairs:
                pairs_index[(destination, pair.label)] = pair
        context = {
            "scenario": {
                "id": scenario.scenario_id,
                "start_date": str(scenario.trip.start_date),
                "end_date": str(scenario.trip.end_date),
                "group_budget_ils": scenario.group_budget_ils,
                "abroad_only": scenario.abroad_only,
                "travelers": [
                    {
                        "id": traveler_id,
                        "name": travelers[traveler_id].name,
                        "wishes": list(travelers[traveler_id].wishes),
                        "max_steps": travelers[traveler_id].max_steps,
                        "dietary": travelers[traveler_id].dietary,
                        "personal_budget_ils": travelers[traveler_id].personal_budget_ils,
                    }
                    for traveler_id in party
                ],
            },
            "relaxes": list(relaxes),
            "destinations": destinations,
            "rejected_destinations": rejected,
            "feedback": context_findings(feedback),
        }
        return _Menu(context=context, pairs=pairs_index, rooms=rooms_index)

    def build_context(
        self,
        scenario: Scenario,
        constraints: Collection[Relaxation] = (),
        feedback: Sequence[ConstraintViolation] = (),
        *,
        traveler_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """The exact context the model receives for a proposal."""
        return self.prepare(scenario, constraints, feedback, traveler_ids=traveler_ids).context

    def propose(
        self,
        scenario: Scenario,
        constraints: Collection[Relaxation] = (),
        feedback: Sequence[ConstraintViolation] = (),
        *,
        traveler_ids: Sequence[str] | None = None,
        call_context: CallContext | None = None,
    ) -> AgentDecision[Any]:
        """Ask the model for a logistics choice and derive the full logistics payload."""
        return self._propose(
            scenario, constraints, feedback, previous=None, traveler_ids=traveler_ids, call_context=call_context,
        )

    def revise(
        self,
        scenario: Scenario,
        previous_proposal: LogisticsProposal,
        feedback: Sequence[ConstraintViolation],
        *,
        constraints: Collection[Relaxation] = (),
        traveler_ids: Sequence[str] | None = None,
        call_context: CallContext | None = None,
    ) -> AgentDecision[Any]:
        """Offer a corrected choice after the lead agent forwarded veto findings."""
        return self._propose(
            scenario, constraints, feedback, previous=previous_proposal, traveler_ids=traveler_ids,
            call_context=call_context,
        )

    def _propose(
        self,
        scenario: Scenario,
        constraints: Collection[Relaxation],
        feedback: Sequence[ConstraintViolation],
        *,
        previous: LogisticsProposal | None,
        traveler_ids: Sequence[str] | None,
        call_context: CallContext | None,
    ) -> AgentDecision[Any]:
        relaxes = tuple(item for item in search.RELAXATIONS if item in set(constraints))
        party = tuple(traveler_ids) if traveler_ids is not None else tuple(t.id for t in scenario.travelers)
        menu = self.prepare(scenario, relaxes, feedback, traveler_ids=party)
        if not menu.context["destinations"]:
            return self._nothing_offered(scenario, relaxes, party)
        if previous is not None:
            menu.context["previous"] = {
                "destination": previous.destination,
                "transport_ids": [booking.transport_id for booking in previous.transport],
                "hotel_ids": [stay.hotel_id for stay in previous.lodging],
            }
        decision = self._ask(
            LOGISTICS_INSTRUCTIONS, menu.context, AgentDecision[LogisticsChoice],
            scenario_id=scenario.scenario_id, max_tokens=PROPOSE_MAX_TOKENS, call_context=call_context,
        )
        decision = revision_action(decision, revising=previous is not None)
        if decision.action == "veto":
            return AgentDecision(
                action="veto", summary=decision.summary, payload=None,
                violations=decision.violations, suggestions=decision.suggestions,
            )
        choice = decision.payload
        label = f"{choice.outbound_id}+{choice.inbound_id}"
        pair = menu.pairs.get((choice.destination, label))
        room = menu.rooms.get(choice.room_option_id)
        problems = []
        if pair is None:
            problems.append(finding(
                "transport", f"הזוג {label} אינו אפשרות נסיעה שהוצעה ל{choice.destination}.",
                item_id=choice.inbound_id, expected="זוג מהתפריט", actual=label,
            ))
        if room is None:
            problems.append(finding(
                "lodging", f"אפשרות הלינה {choice.room_option_id} אינה בתפריט המועמדים.",
                item_id=choice.room_option_id, expected="מזהה מהתפריט", actual=choice.room_option_id,
            ))
        elif room.destination != choice.destination:
            problems.append(finding(
                "lodging", f"אפשרות הלינה {choice.room_option_id} שייכת ליעד {room.destination}.",
                item_id=choice.room_option_id, expected=choice.destination, actual=room.destination,
            ))
        if problems:
            return veto("הבחירה של המודל אינה מופיעה בתפריט המועמדים.", problems)
        overruns = self._cap_findings(scenario, choice.destination, pair, room, party, relaxes)
        if overruns:
            return veto("השילוב שבחר המודל חורג מהתקרות הפעילות.", overruns)
        proposal = LogisticsProposal(
            destination=choice.destination,
            traveler_ids=list(party),
            transport=pair.bookings(scenario),
            lodging=list(room.stays),
            documents=required_documents(choice.destination, party, repository=self.repository),
        )
        return carried(decision, proposal)

    def review(
        self,
        plan: PlanDetails,
        scenario: Scenario,
        *,
        relaxes: Collection[Relaxation] = (),
    ) -> AgentDecision[Any]:
        """Approve or veto the logistics parts of a plan using the shared checks."""
        relaxations = tuple(item for item in search.RELAXATIONS if item in set(relaxes))
        participants = active_travelers(plan, scenario)
        findings = list(check_destination(
            scenario, plan.destination, plan.traveler_ids, relaxations, repository=self.repository,
        ))
        findings += check_transport_bookings(plan, scenario, repository=self.repository)
        findings += check_room_assignments(plan, scenario, repository=self.repository)
        try:
            rules = self.repository.get_destination_rules(plan.destination)
        except KeyError:
            rules = None  # check_destination already reported the missing rules
        if rules is not None:
            if "passport" not in relaxations:
                for traveler in participants.values():
                    findings += check_passport(traveler, rules, scenario.trip.end_date)
            findings += self._document_findings(plan, participants, rules)
        if findings:
            return veto(f"נמצאו {len(findings)} ממצאים לוגיסטיים בהצעה.", findings)
        return approve(f"הלוגיסטיקה של {plan.destination} תקינה: יעד, נסיעות, לינה ומסמכים עומדים בכללים.")

    def _eligible_rooms(
        self,
        scenario: Scenario,
        destination: str,
        pairs: Sequence[search.TransportPair],
        relaxes: tuple[Relaxation, ...],
        party: tuple[str, ...],
    ) -> list[search.RoomOption]:
        """Keep the cheap rooms that fit the caps, plus the cheapest quiet option."""
        rooms = search.enumerate_room_options(scenario, destination, party, repository=self.repository)
        if not rooms:
            return []
        cheapest = min(pairs, key=lambda pair: pair.price_per_traveler)
        bound = search.estimate_minimum_cost(
            scenario, destination, party, transport=cheapest, relaxes=relaxes, repository=self.repository,
        )
        documents_share = bound.documents / len(party)
        local_share = bound.local_transport / len(party)
        travelers = {traveler.id: traveler for traveler in scenario.travelers}
        selected: list[search.RoomOption] = []
        seen = set()
        for room in rooms:
            if "budget" not in relaxes:
                total = bound.transport + room.cost + bound.documents + bound.local_transport
                if total > scenario.group_budget_ils:
                    continue
                if any(
                    travelers[traveler_id].personal_budget_ils is not None and (
                        cheapest.price_per_traveler + room.charges[traveler_id] + documents_share + local_share
                        > travelers[traveler_id].personal_budget_ils
                    )
                    for traveler_id in party
                ):
                    continue
            signature = (room.hotel_ids, room.cost)
            if signature in seen:
                continue
            seen.add(signature)
            selected.append(room)
        quiet_ids = [item for item in party if "שקט" in travelers[item].wishes]
        chosen = selected[:ROOM_MENU_SIZE]
        quiet = next((room for room in selected if self._quiet_ok(room, quiet_ids)), None)
        if quiet is not None and quiet not in chosen:
            chosen.append(quiet)
        return chosen

    def _layout_text(self, room: search.RoomOption) -> str:
        parts = []
        for stay in room.stays:
            rooms = ", ".join(
                f"{booking.room_type}({'/'.join(booking.traveler_ids)})" for booking in stay.rooms
            )
            parts.append(f"{stay.hotel_id}: {rooms}")
        return "; ".join(parts)

    def _quiet_ok(self, room: search.RoomOption, quiet_ids: Sequence[str]) -> bool:
        if not quiet_ids:
            return True
        hotels = {hotel.id: hotel for hotel in self.repository.list_hotels(room.destination)}
        for traveler_id in quiet_ids:
            stayed = [
                hotels[stay.hotel_id] for stay in room.stays
                if any(traveler_id in booking.traveler_ids for booking in stay.rooms)
            ]
            if not stayed or any(not hotel.quiet for hotel in stayed):
                return False
        return True

    def _cap_findings(
        self,
        scenario: Scenario,
        destination: str,
        pair: search.TransportPair,
        room: search.RoomOption,
        party: tuple[str, ...],
        relaxes: tuple[Relaxation, ...],
    ) -> list[ConstraintViolation]:
        """Check the exact price of the chosen combination against active caps."""
        if "budget" in relaxes:
            return []
        bound = search.estimate_minimum_cost(
            scenario, destination, party, transport=pair, relaxes=relaxes, repository=self.repository,
        )
        total = bound.transport + room.cost + bound.documents + bound.local_transport
        findings = []
        if total > scenario.group_budget_ils:
            findings.append(finding(
                "budget",
                f"עלות השילוב היא {amount_text(total)} ₪ והתקציב הקבוצתי הוא {scenario.group_budget_ils} ₪.",
                expected=str(scenario.group_budget_ils), actual=amount_text(total),
            ))
        documents_share = bound.documents / len(party)
        local_share = bound.local_transport / len(party)
        travelers = {traveler.id: traveler for traveler in scenario.travelers}
        for traveler_id in party:
            cap = travelers[traveler_id].personal_budget_ils
            if cap is None:
                continue
            personal = pair.price_per_traveler + room.charges[traveler_id] + documents_share + local_share
            if personal > cap:
                findings.append(finding(
                    "budget",
                    f"העלות האישית של {travelers[traveler_id].name} היא {amount_text(personal)} ₪ "
                    f"והתקרה היא {cap} ₪.",
                    traveler_id=traveler_id, expected=str(cap), actual=amount_text(personal),
                ))
        return findings

    def _nothing_offered(
        self, scenario: Scenario, relaxes: tuple[Relaxation, ...], party: tuple[str, ...]
    ) -> AgentDecision[Any]:
        result = search.find_feasible_plan(scenario, relaxes, traveler_ids=party, repository=self.repository)
        violations = result.violations or (finding(
            "destination", "אין יעד, זוג נסיעות ואפשרות לינה שעומדים באילוצים הפעילים.",
            expected="מועמד לוגיסטי", actual="אין",
        ),)
        summary = (
            "אין מועמד לוגיסטי שעומד בתקרות ובאילוצים." if result.status == "infeasible"
            else "החיפוש אחר מועמד לוגיסטי לא הושלם ולכן אין הצעה."
        )
        return veto(summary, violations)

    def _document_findings(
        self, plan: PlanDetails, participants: dict[str, Traveler], rules: DestinationRules
    ) -> list[ConstraintViolation]:
        findings = []
        holders: dict[str, set[str]] = {}
        for document in plan.documents:
            findings += check_assignment_travelers(document.traveler_ids, participants, document.doc_id)
            try:
                self.repository.get_document_rule(document.doc_id)
            except KeyError:
                findings.append(finding(
                    "documents", f"המסמך {document.doc_id} אינו קיים בקטלוג.",
                    item_id=document.doc_id, expected="מסמך בקטלוג", actual=document.doc_id,
                ))
                continue
            if document.doc_id not in rules.documents:
                findings.append(finding(
                    "documents", f"המסמך {document.doc_id} אינו נדרש בכניסה ל{rules.name}.",
                    item_id=document.doc_id, expected=", ".join(rules.documents) or "ללא מסמכים",
                    actual=document.doc_id,
                ))
                continue
            holders.setdefault(document.doc_id, set()).update(document.traveler_ids)
        for doc_id in rules.documents:
            for traveler_id, traveler in participants.items():
                if traveler_id not in holders.get(doc_id, set()):
                    findings.append(finding(
                        "documents", f"חסר מסמך {doc_id} עבור {traveler.name}.",
                        traveler_id=traveler_id, item_id=doc_id, expected=doc_id, actual="חסר",
                    ))
        return findings