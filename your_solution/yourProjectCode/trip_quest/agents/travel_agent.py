"""Lead travel agent: decides the next orchestration step from findings."""

from collections.abc import Sequence
from typing import Any

from pydantic import ValidationError

from trip_quest.agents.base import Agent, context_findings, finding
from trip_quest.agents.budget_agent import BudgetAgent
from trip_quest.agents.contracts import DecisionBoard, NextStep
from trip_quest.agents.itinerary_agent import ItineraryAgent
from trip_quest.agents.logistics_agent import LogisticsAgent
from trip_quest.llm import CallContext, InvalidModelResponse, LLMClient
from trip_quest.models import (
    AgentDecision,
    AgentResult,
    AlternativePlan,
    ConstraintViolation,
    FeasiblePlan,
    InfeasiblePlan,
    Scenario,
)
from trip_quest.planning import PlanningState, assemble_plan
from trip_quest.repository import TravelRepository
from trip_quest.services import search
from trip_quest.services.validation import validate_alternatives, validate_plan
from trip_quest.trace import MAX_ROUNDS, TraceRecorder, validate_trace


DECIDE_MAX_TOKENS = 768

TRAVEL_AGENT_INSTRUCTIONS = """אתה סוכן הנסיעות הראשי שמנהל את תכנון הטיול. לפניך מצב התכנון (board) וממצאי הבדיקה
(findings) של הסוכנים המתמחים. החלט מה הצעד הבא והחזר פעולה אחת:
- approve: אשר את התוכנית רק אם findings ריק. אם יש ממצאים פתוחים, אסור לאשר.
- revise: העבר תיקון ממוקד לסוכן אחד. ב-payload החזר target (logistics / itinerary / budget) ו-instruction
  בעברית שמסביר מה לתקן, על בסיס הממצאים.
- veto: פסול הצעה בעצמך רק עם violations מפורטים.
- escalate: עצור ופנה לנועה כשמוכחת אי-היתכנות (search_status=infeasible) או לאחר שלושה סבבים בלי הסכמה.
  ב-payload החזר target="human" ו-instruction שהיא שאלה אחת ברורה לנועה.

האחריות: logistics ליעד, דרכונים, מסמכים, תחבורה, לינה ומדרגות במלון; itinerary לפעילויות, שעות, חפיפות,
תזונה, מדרגות באטרקציות וימים חסרים; budget לעלויות, תקרות והסכומים המדווחים.
אין להמציא ממצאים או עובדות שלא מופיעים ב-findings. כתוב summary קצר בעברית."""

RESPONSIBLE = {
    "steps": "itinerary",
    "dietary": "itinerary",
    "activity": "itinerary",
    "timing": "itinerary",
    "overlap": "itinerary",
    "days": "itinerary",
    "grounding": "itinerary",
    "transport": "logistics",
    "lodging": "logistics",
    "documents": "logistics",
    "destination": "logistics",
    "passport": "logistics",
    "abroad_only": "logistics",
    "everyone_travels": "logistics",
    "traveler": "logistics",
    "budget": "budget",
}


class TravelAgent(Agent):
    """Chooses approval, a targeted revision or an escalation to the human."""

    role = "travel_agent"

    def __init__(self, client: LLMClient | None, repository: TravelRepository):
        """The lead agent owns the three specialists and routes every message through itself."""
        super().__init__(client, repository)
        self.logistics = LogisticsAgent(client, repository)
        self.itinerary = ItineraryAgent(client, repository)
        self.budget = BudgetAgent(client, repository)

    def build_context(
        self, state: DecisionBoard, findings: Sequence[ConstraintViolation] = ()
    ) -> dict[str, Any]:
        """The exact context the model receives: scenario summary, board and open findings."""
        scenario = self.repository.load_scenario(state.scenario_id)
        return {
            "scenario": {
                "id": scenario.scenario_id,
                "title": scenario.title,
                "group_budget_ils": scenario.group_budget_ils,
                "abroad_only": scenario.abroad_only,
                "travelers": [
                    {
                        "id": traveler.id,
                        "name": traveler.name,
                        "wishes": list(traveler.wishes),
                        "max_steps": traveler.max_steps,
                        "dietary": traveler.dietary,
                        "personal_budget_ils": traveler.personal_budget_ils,
                    }
                    for traveler in scenario.travelers
                ],
            },
            "board": state.model_dump(mode="json", exclude_none=True),
            "findings": context_findings(findings),
        }

    def decide_next_action(
        self,
        state: DecisionBoard,
        findings: Sequence[ConstraintViolation] = (),
        *,
        call_context: CallContext | None = None,
    ) -> AgentDecision[Any]:
        """Ask the model for the next step and enforce the decision envelope in code."""
        context = self.build_context(state, findings)
        decision = self._ask(
            TRAVEL_AGENT_INSTRUCTIONS, context, AgentDecision[NextStep],
            scenario_id=state.scenario_id, max_tokens=DECIDE_MAX_TOKENS, call_context=call_context,
        )
        return self._checked(decision, findings)

    def _checked(
        self, decision: AgentDecision[Any], findings: Sequence[ConstraintViolation]
    ) -> AgentDecision[Any]:
        action, step = decision.action, decision.payload
        if action == "approve" and findings:
            target = RESPONSIBLE.get(findings[0].constraint, "itinerary")
            instruction = "תקן את הממצאים הפתוחים: " + "; ".join(item.message for item in findings[:3])
            return AgentDecision(
                action="revise",
                summary="קיימים ממצאים פתוחים, ולכן נדרש תיקון לפני אישור.",
                payload=NextStep(target=target, instruction=instruction),
                violations=tuple(findings),
            )
        if action in ("revise", "propose"):
            if step is None or step.target not in ("logistics", "itinerary", "budget") or step.instruction is None:
                raise InvalidModelResponse("A revision decision requires an agent target and an instruction")
            if action == "propose":
                return AgentDecision(
                    action="revise", summary=decision.summary, payload=step,
                    violations=decision.violations, suggestions=decision.suggestions,
                )
        if action == "escalate" and (step is None or step.target != "human" or step.instruction is None):
            raise InvalidModelResponse("An escalation requires target 'human' and one question as its instruction")
        return decision

    # ----- orchestration: proposals, reviews, vetoes, revisions and escalation -----

    def run(
        self, scenario: Scenario
    ) -> tuple[FeasiblePlan | InfeasiblePlan, list[dict[str, Any]]]:
        """Run the team end to end and return the plan and its execution trace.

        The lead agent requests a logistics proposal and an itinerary, collects the
        reviews of all three specialists, sends one targeted revision after a veto
        (at most three planning rounds) and either approves a fully validated plan
        or stops with a proven conflict or an unresolved disagreement.
        """
        state = PlanningState(scenario=scenario, trace=TraceRecorder(scenario.scenario_id))
        logistics = self.request_proposal(state, "logistics")
        if logistics.action == "veto":
            return self.escalate(state, list(logistics.violations))
        state.set_logistics(logistics.payload)
        findings: list[ConstraintViolation] = []
        while True:
            if state.itinerary is None:
                proposal = self.request_proposal(state, "itinerary")
                if proposal.action == "veto":
                    findings = list(proposal.violations)
                else:
                    state.set_itinerary(proposal.payload)
                    findings = []
            if state.itinerary is not None:
                state.plan = assemble_plan(
                    state.scenario, state.logistics, state.itinerary, repository=self.repository,
                )
                reviews = self.collect_reviews(state)
                blocking = self._blocking_findings(state, reviews)
                findings = self._with_notes(blocking, state.notes)
                state.findings = findings
                state.history.extend(findings)
                ready = not blocking and self.can_approve(state.plan, reviews, state.scenario)
                # Unplaced requests are soft: at most one improvement round, then approve anyway.
                if ready and (not state.notes or state.round > 1):
                    return self._approved(state)
            if not findings:
                findings = [finding(
                    "itinerary", "ההצעה נפסלה בלי ממצאים מפורטים.",
                    expected="ממצאים לתיקון", actual="אין",
                )]
            if state.round >= MAX_ROUNDS:
                return self.escalate(state, findings)
            self.request_revision(state, findings)
            state.round += 1

    def request_proposal(self, state: PlanningState, agent: str) -> AgentResult[Any]:
        """Ask one specialist for its first proposal and record the answer in the trace."""
        request = state.request(agent, "propose")
        if agent == "logistics":
            decision = self.logistics.propose(state.scenario)
        else:
            decision = self.itinerary.propose(state.scenario, state.logistics)
        result = state.accept(request, decision)
        state.trace.record(
            agent, "propose" if result.action == "propose" else "veto", result.summary, state.round,
        )
        if agent == "itinerary":
            state.notes = list(result.violations)
        return result

    def collect_reviews(self, state: PlanningState) -> list[AgentResult[Any]]:
        """Collect the approvals and vetoes of the three specialists for the current plan."""
        plan = state.plan
        reviews = []
        for agent in ("logistics", "itinerary", "budget"):
            request = state.request(agent, "review")
            if agent == "logistics":
                decision = self.logistics.review(plan, state.scenario, relaxes=state.relaxes)
            elif agent == "itinerary":
                decision = self.itinerary.review(plan.days, state.scenario, state.logistics)
            else:
                decision = self.budget.review(plan, state.scenario, relaxes=state.relaxes)
            result = state.accept(request, decision)
            state.trace.record(
                agent, "approve" if result.action == "approve" else "veto", result.summary, state.round,
            )
            reviews.append(result)
        state.reviews = reviews
        return reviews

    def can_approve(self, plan: FeasiblePlan, reviews: Sequence[AgentResult[Any]], scenario: Scenario) -> bool:
        """Approve only with all three approvals, valid constraints and fixed prices."""
        if {review.agent for review in reviews} != {"logistics", "itinerary", "budget"}:
            return False
        if any(review.action != "approve" for review in reviews):
            return False
        return not validate_plan(plan, scenario, repository=self.repository)

    def board(self, state: PlanningState) -> DecisionBoard:
        """The compact decision board that reflects the live planning state."""
        proposed = ["logistics"] if state.logistics is not None else []
        if state.itinerary is not None:
            proposed.append("itinerary")
        if state.plan is not None:
            proposed.append("budget")
        return DecisionBoard(
            scenario_id=state.scenario.scenario_id,
            round=state.round,
            plan_version=state.plan_version,
            destination=state.logistics.destination if state.logistics is not None else None,
            proposed_by=proposed,
            approved_by=[review.agent for review in state.reviews if review.action == "approve"],
            vetoed_by=[review.agent for review in state.reviews if review.action == "veto"],
            search_status=state.search_status,
            relaxes=list(state.relaxes),
        )

    def _approved(self, state: PlanningState) -> tuple[FeasiblePlan, list[dict[str, Any]]]:
        """Close a successful run: the lead confirms the validated plan in the trace."""
        request = state.request("travel_agent", "decide")
        decision = self.decide_next_action(self.board(state), ())
        lead = state.accept(request, decision)
        summary = (
            lead.summary if lead.action == "approve"
            else f"התוכנית עומדת בכל הבדיקות והאישורים. {lead.summary}"
        )
        state.trace.record("travel_agent", "approve", summary, state.round)
        trace = state.trace.to_list()
        problems = validate_trace(trace, "feasible")
        if problems:
            raise ValueError("; ".join(problems))
        return state.plan, trace

    def request_revision(self, state: PlanningState, findings: Sequence[ConstraintViolation]) -> str:
        """Let the lead pick one specialist, forward the veto findings and store the new offer."""
        request = state.request("travel_agent", "decide", findings)
        decision = self.decide_next_action(self.board(state), findings)
        lead = state.accept(request, decision)
        target, instruction = self._revision_order(state, lead, findings)
        state.trace.record(
            "travel_agent", "veto",
            f"הבדיקה הכוללת מצאה {len(findings)} ממצאים פתוחים, ולכן התוכנית נפסלה לתיקון.",
            state.round,
        )
        state.trace.record("travel_agent", "revise", instruction, state.round)
        task = "revise" if target == "logistics" or state.itinerary is not None else "propose"
        request = state.request(target, task, findings)
        if target == "logistics":
            reply = self.logistics.revise(state.scenario, state.logistics, findings)
        elif state.itinerary is None:
            reply = self.itinerary.propose(state.scenario, state.logistics, feedback=findings)
        else:
            reply = self.itinerary.revise(state.scenario, state.logistics, state.itinerary, findings)
        result = state.accept(request, reply)
        state.trace.record(target, result.action, result.summary, state.round)
        if result.action == "veto":
            state.repeated = False
            return target
        if target == "logistics":
            state.repeated = result.payload == state.logistics
            state.set_logistics(result.payload)
        else:
            state.repeated = result.payload == state.itinerary
            state.set_itinerary(result.payload)
            state.notes = list(result.violations)
        return target

    def _revision_order(
        self, state: PlanningState, lead: AgentResult[Any], findings: Sequence[ConstraintViolation]
    ) -> tuple[str, str]:
        """Trust the lead's chosen agent when it is valid, otherwise route by the finding type.

        When the last revision returned an unchanged proposal, the next correction goes
        to the other specialist instead of repeating the same veto on the same agent.
        """
        payload = lead.payload
        if lead.action == "revise" and payload is not None and payload.target in ("logistics", "itinerary"):
            target, instruction = payload.target, payload.instruction or lead.summary
        else:
            target = RESPONSIBLE.get(findings[0].constraint, "itinerary")
            if target not in ("logistics", "itinerary"):
                target = "itinerary"
            instruction = "תקן את הממצאים: " + "; ".join(item.message for item in findings[:3])
        if state.repeated:
            target = "logistics" if target == "itinerary" else "itinerary"
            instruction = f"ההצעה הקודמת חזרה ללא שינוי, ולכן נבחנת חלופה של הסוכן השני. {instruction}"
        return target, instruction

    def _blocking_findings(
        self, state: PlanningState, reviews: Sequence[AgentResult[Any]]
    ) -> list[ConstraintViolation]:
        """Hard findings: the shared validation and the vetoes of the specialists."""
        findings: list[ConstraintViolation] = []
        seen: set[tuple] = set()

        def add(items: Sequence[ConstraintViolation]) -> None:
            for item in items:
                key = _finding_key(item)
                if key not in seen:
                    seen.add(key)
                    findings.append(item)

        add(validate_plan(state.plan, state.scenario, state.relaxes, repository=self.repository))
        for review in reviews:
            if review.action == "veto":
                add(review.violations)
        return findings

    def _with_notes(
        self, findings: Sequence[ConstraintViolation], notes: Sequence[ConstraintViolation]
    ) -> list[ConstraintViolation]:
        """Add the soft notes of the last proposal for revision feedback, without duplicates."""
        merged = list(findings)
        seen = {_finding_key(item) for item in merged}
        for item in notes:
            key = _finding_key(item)
            if key not in seen:
                seen.add(key)
                merged.append(item)
        return merged

    def escalate(
        self, state: PlanningState, findings: Sequence[ConstraintViolation]
    ) -> tuple[InfeasiblePlan, list[dict[str, Any]]]:
        """Stop, ask Noa one clear question and offer validated full alternatives."""
        scenario = state.scenario
        result = search.find_feasible_plan(scenario, state.relaxes, repository=self.repository)
        state.search_status = result.status
        reported = list(findings)
        if not reported:
            reported = [
                item for entry in result.evidence if not entry.admitted for item in entry.findings
            ] or list(result.violations)
        if not reported:
            reported = [finding(
                "destination", "לא נמצאה תוכנית שעומדת בכל האילוצים.",
                expected="תוכנית תקינה", actual="אין",
            )]
        request = state.request("travel_agent", "decide", reported)
        decision = self.decide_next_action(self.board(state), reported)
        lead = state.accept(request, decision)
        question = ""
        if lead.action == "escalate" and lead.payload is not None and lead.payload.instruction:
            question = lead.payload.instruction
        if not question:
            question = "האם לאשר חריגה מהאילוץ או לבחור באחת החלופות המלאות?"
        state.trace.record("travel_agent", "escalate", question, state.round)
        plan = InfeasiblePlan(
            scenario_id=scenario.scenario_id,
            status="infeasible",
            violated_constraints=self._violated_constraints(result, reported),
            question_for_human=question,
            alternatives=self._alternatives(state, reported),
        )
        trace = state.trace.to_list()
        problems = validate_trace(trace, "infeasible")
        if problems:
            raise ValueError("; ".join(problems))
        return plan, trace

    def _alternatives(
        self, state: PlanningState, findings: Sequence[ConstraintViolation]
    ) -> list[AlternativePlan]:
        """Offer at least two validated alternatives that each release a real constraint."""
        candidates = list(search.generate_alternatives(state.scenario, findings, repository=self.repository))
        if len(candidates) < 2 and state.plan is not None:
            strict = validate_plan(state.plan, state.scenario, repository=self.repository)
            relaxes = [item for item in search.RELAXATIONS if item in {issue.constraint for issue in strict}]
            if relaxes and not validate_plan(state.plan, state.scenario, relaxes, repository=self.repository):
                data = state.plan.model_dump()
                data["relaxes"] = relaxes
                try:
                    candidates.append(AlternativePlan.model_validate(data))
                except ValidationError:
                    pass
        if len(candidates) < 2:
            raise ValueError(
                f"Only {len(candidates)} valid alternative(s) were found for {state.scenario.scenario_id}"
            )
        issues = validate_alternatives(candidates, state.scenario, repository=self.repository)
        if issues:
            raise ValueError("החלופות אינן תקינות: " + "; ".join(item.message for item in issues))
        return candidates

    def _violated_constraints(
        self, result: search.SearchResult, findings: Sequence[ConstraintViolation]
    ) -> list[str]:
        """Describe the decisive constraints in Hebrew, one sentence per constraint type."""
        decisive = [
            item for entry in result.evidence
            if entry.stage in ("destination", "cost") and not entry.admitted
            for item in entry.findings
        ]
        source = decisive or list(findings) or list(result.violations)
        chosen: dict[str, ConstraintViolation] = {}
        for item in source:
            current = chosen.get(item.constraint)
            if current is None or (item.constraint == "budget" and _amount(item) < _amount(current)):
                chosen[item.constraint] = item
        return [item.message for item in chosen.values()] or [
            "לא נמצאה תוכנית שעומדת בכל האילוצים."
        ]


def _amount(item: ConstraintViolation) -> float:
    try:
        return float(item.actual)
    except (TypeError, ValueError):
        return float("inf")


def _finding_key(item: ConstraintViolation) -> tuple:
    return (
        item.constraint, item.traveler_id, item.item_id, str(item.date),
        item.expected, item.actual, item.message,
    )
