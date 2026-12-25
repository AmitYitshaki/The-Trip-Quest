"""Budget agent: independent cost review and savings advice."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from trip_quest.agents.base import Agent, amount_text, context_findings, finding, money, veto
from trip_quest.agents.contracts import BudgetAdvice, SavingsChoice
from trip_quest.llm import CallContext
from trip_quest.models import AgentDecision, ConstraintViolation, CostSummary, PlanDetails, Relaxation, Scenario
from trip_quest.services import search
from trip_quest.services.budget import (
    InvalidCharge,
    calculate_budget,
    calculate_lodging_cost,
    calculate_transport_cost,
    check_budget,
)
from trip_quest.services.eligibility import check_accessibility, check_dietary


REVIEW_MAX_TOKENS = 600
MAX_TRANSPORT_CANDIDATES = 4
MAX_LODGING_CANDIDATES = 4
MAX_ACTIVITY_CANDIDATES = 2

BUDGET_INSTRUCTIONS = """אתה סוכן התקציב של צוות תכנון טיול. המספרים שחושבו בקוד הם המדויקים:
קיבלת את סך העלות, פירוט לפי קטגוריות, העלות לכל מטייל והתקרות. תפקידך לבדוק את ההצעה מול התקציב הקבוצתי
ומול התקרות האישיות, ולהציע חיסכון במקרה של חריגה.

כללים:
- אם יש findings של חריגה, החזר action=veto עם violations (השתמש בממצאים שקיבלת) והצע ב-payload.suggestions
  החלפות מהרשימה שקיבלת (kind, current_id, replacement_id ו-reason קצר בעברית).
- אם אין חריגה, החזר action=approve עם summary קצר. אפשר להציע החלפות זולות יותר שמופיעות ב-candidates.
- השתמש רק במזהים שמופיעים ב-candidates; אל תמציא מחירים או מזהים. הסכומים ייבדקו בקוד.
- אל תשחרר תקרה בעצמך ואל תתעלם מחריגה; שחרור אילוץ מופיע ב-relaxes שקיבלת."""


@dataclass(frozen=True)
class _Saving:
    """One concrete replacement the code priced, ready to be recommended."""

    kind: str
    current_id: str
    replacement_id: str
    saving: Decimal


def _relaxations(relaxes: Collection[Relaxation]) -> tuple[Relaxation, ...]:
    return tuple(item for item in search.RELAXATIONS if item in set(relaxes))


class BudgetAgent(Agent):
    """Reviews costs independently of the proposing agents and suggests savings."""

    role = "budget"

    def build_context(
        self,
        plan: PlanDetails,
        scenario: Scenario,
        costs: CostSummary,
        findings: Sequence[ConstraintViolation] = (),
        *,
        relaxes: Collection[Relaxation] = (),
    ) -> dict[str, Any]:
        """The exact context the model receives: totals, caps, findings and priced replacements."""
        travelers = {traveler.id: traveler for traveler in scenario.travelers}
        party = list(plan.traveler_ids) if plan.traveler_ids is not None else [t.id for t in scenario.travelers]
        candidates = self._saving_candidates(plan, scenario)
        return {
            "scenario_id": scenario.scenario_id,
            "destination": plan.destination,
            "currency": scenario.currency,
            "group_budget_ils": scenario.group_budget_ils,
            "relaxes": list(_relaxations(relaxes)),
            "total": money(Decimal(str(costs.budget.total))),
            "by_category": costs.budget.by_category.model_dump(mode="json", exclude_none=True),
            "per_traveler": [
                {
                    "id": traveler_id,
                    "name": travelers[traveler_id].name,
                    "cap_ils": travelers[traveler_id].personal_budget_ils,
                    "total": costs.per_traveler[traveler_id],
                }
                for traveler_id in party if traveler_id in costs.per_traveler
            ],
            "findings": context_findings(findings),
            "candidates": [
                {
                    "kind": item.kind,
                    "current_id": item.current_id,
                    "replacement_id": item.replacement_id,
                    "saving": money(item.saving),
                }
                for item in candidates
            ],
        }

    def review(
        self,
        plan: PlanDetails,
        scenario: Scenario,
        *,
        relaxes: Collection[Relaxation] = (),
        call_context: CallContext | None = None,
    ) -> AgentDecision[Any]:
        """Price the plan in code, ask the model for its assessment, and decide by the evidence."""
        relaxations = _relaxations(relaxes)
        try:
            costs = calculate_budget(plan, scenario, repository=self.repository)
        except (InvalidCharge, KeyError) as error:
            return veto("לא ניתן לתמחר את ההצעה לפי הקטלוג.", [finding(
                "budget", f"חישוב העלות נכשל: {error}",
                expected="פריטים מהקטלוג", actual=str(error),
            )])
        findings = check_budget(costs, scenario, relaxations)
        context = self.build_context(plan, scenario, costs, findings, relaxes=relaxations)
        decision = self._ask(
            BUDGET_INSTRUCTIONS, context, AgentDecision[SavingsChoice],
            scenario_id=scenario.scenario_id, max_tokens=REVIEW_MAX_TOKENS, call_context=call_context,
        )
        savings = list(decision.payload.suggestions) if decision.payload is not None else []
        advice = BudgetAdvice(costs=costs, savings=savings)
        if findings:
            return AgentDecision(
                action="veto", summary=decision.summary, payload=advice,
                violations=tuple(findings), suggestions=decision.suggestions,
            )
        return AgentDecision(
            action="approve", summary=decision.summary, payload=advice,
            violations=(), suggestions=decision.suggestions,
        )

    def suggest_savings(
        self,
        plan: PlanDetails,
        scenario: Scenario,
        findings: Sequence[ConstraintViolation] = (),
        *,
        relaxes: Collection[Relaxation] = (),
        call_context: CallContext | None = None,
    ) -> AgentDecision[Any]:
        """Recommend priced replacements from the catalog that lower the cost."""
        relaxations = _relaxations(relaxes)
        try:
            costs = calculate_budget(plan, scenario, repository=self.repository)
        except (InvalidCharge, KeyError) as error:
            return veto("לא ניתן לתמחר את ההצעה לפי הקטלוג.", [finding(
                "budget", f"חישוב העלות נכשל: {error}",
                expected="פריטים מהקטלוג", actual=str(error),
            )])
        context = self.build_context(plan, scenario, costs, findings, relaxes=relaxations)
        decision = self._ask(
            BUDGET_INSTRUCTIONS, context, AgentDecision[SavingsChoice],
            scenario_id=scenario.scenario_id, max_tokens=REVIEW_MAX_TOKENS, call_context=call_context,
        )
        if decision.action == "veto" and decision.violations:
            return veto(decision.summary, decision.violations)
        priced = {
            (item["kind"], item["current_id"], item["replacement_id"]): Decimal(str(item["saving"]))
            for item in context["candidates"]
        }
        savings = [
            item for item in (decision.payload.suggestions if decision.payload is not None else [])
            if (item.kind, item.current_id, item.replacement_id) in priced
        ]
        if not savings:
            return AgentDecision(
                action="approve", summary=decision.summary, payload=SavingsChoice(suggestions=[]),
                violations=(), suggestions=decision.suggestions,
            )
        total = sum(
            (priced[(item.kind, item.current_id, item.replacement_id)] for item in savings), Decimal(0),
        )
        return AgentDecision(
            action="revise",
            summary=f"{decision.summary} (חיסכון פוטנציאלי: {amount_text(total)} ₪)",
            payload=SavingsChoice(suggestions=savings),
            violations=decision.violations,
            suggestions=decision.suggestions,
        )

    def _saving_candidates(self, plan: PlanDetails, scenario: Scenario) -> list[_Saving]:
        """Price cheaper tickets, rooms and activities for the current plan."""
        world = self.repository.load_world()
        party = list(plan.traveler_ids) if plan.traveler_ids is not None else [t.id for t in scenario.travelers]
        candidates: list[_Saving] = []

        tickets = "+".join(sorted({booking.transport_id for booking in plan.transport}))
        transport_cost = calculate_transport_cost(plan, repository=self.repository).total
        pairs = [
            pair for pair in search.enumerate_transport_options(
                scenario, plan.destination, traveler_ids=party, repository=self.repository,
            ) if pair.admissible
        ]
        cheaper_pairs = sorted(
            (pair for pair in pairs if pair.price_per_traveler * len(party) < transport_cost),
            key=lambda pair: (pair.price_per_traveler, pair.label),
        )
        for pair in cheaper_pairs[:MAX_TRANSPORT_CANDIDATES]:
            candidates.append(_Saving(
                "transport", tickets, pair.label, transport_cost - pair.price_per_traveler * len(party),
            ))

        hotels = "+".join(sorted({stay.hotel_id for stay in plan.lodging}))
        lodging_cost = calculate_lodging_cost(plan, repository=self.repository).total
        rooms = search.enumerate_room_options(scenario, plan.destination, party, repository=self.repository)
        seen_labels = set()
        for room in rooms:
            if room.cost >= lodging_cost or room.label in seen_labels:
                continue
            seen_labels.add(room.label)
            candidates.append(_Saving("lodging", hotels, room.label, lodging_cost - room.cost))
            if len(seen_labels) >= MAX_LODGING_CANDIDATES:
                break

        used: dict[str, tuple] = {}
        for day in plan.days:
            for slot in day.items:
                activity = world.activities.get(slot.activity_id)
                if activity is not None and activity.city == plan.destination:
                    used.setdefault(activity.id, (activity, slot))
        for activity in sorted(used.values(), key=lambda item: item[0].id):
            current, slot = activity
            price = Decimal(str(current.price_pp))
            if price <= 0:
                continue
            alternatives = sorted(
                (
                    other for other in world.activities.values()
                    if other.city == plan.destination and other.category == current.category
                    and other.id != current.id and Decimal(str(other.price_pp)) < price
                ),
                key=lambda other: (Decimal(str(other.price_pp)), other.id),
            )
            guests = [traveler for traveler in scenario.travelers if traveler.id in slot.traveler_ids]
            picked = 0
            for other in alternatives:
                if any(check_accessibility(guest, other) or check_dietary(guest, other) for guest in guests):
                    continue
                candidates.append(_Saving(
                    "activity", current.id, other.id,
                    (price - Decimal(str(other.price_pp))) * len(slot.traveler_ids),
                ))
                picked += 1
                if picked >= MAX_ACTIVITY_CANDIDATES:
                    break
        return candidates