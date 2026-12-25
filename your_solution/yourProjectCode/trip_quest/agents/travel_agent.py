"""Lead travel agent: decides the next orchestration step from findings."""

from collections.abc import Sequence
from typing import Any

from trip_quest.agents.base import Agent, context_findings
from trip_quest.agents.contracts import DecisionBoard, NextStep
from trip_quest.llm import CallContext, InvalidModelResponse
from trip_quest.models import AgentDecision, ConstraintViolation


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
