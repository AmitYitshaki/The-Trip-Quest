"""Shared plumbing for the specialist agents: one structured decision per call."""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

from trip_quest.llm import CallContext, InvalidModelResponse, LLMClient
from trip_quest.models import AgentDecision, ConstraintViolation
from trip_quest.repository import TravelRepository


class Agent:
    """Base class that attaches scenario, role, round and request IDs to each model call."""

    role: str = "travel_agent"

    def __init__(self, client: LLMClient | None, repository: TravelRepository):
        """A missing client is allowed when only the deterministic context is requested."""
        self.client = client
        self.repository = repository

    def _ask(
        self,
        instructions: str,
        context: dict[str, Any],
        response_model: type,
        *,
        scenario_id: str,
        max_tokens: int,
        call_context: CallContext | None = None,
    ) -> Any:
        if self.client is None:
            raise RuntimeError("The agent has no model client")
        call = call_context or CallContext(
            scenario_id=scenario_id,
            agent=self.role,
            round=1,
            request_id=f"{self.role}-{uuid4().hex[:10]}",
        )
        try:
            return self.client.generate_structured(
                instructions, context, response_model, max_tokens, call_context=call,
            )
        except InvalidModelResponse:
            # One fresh attempt for a truncated or otherwise unusable answer.
            return self.client.generate_structured(
                instructions, context, response_model, max_tokens, call_context=call,
            )


def revision_action(decision: AgentDecision, *, revising: bool) -> AgentDecision:
    """A corrected proposal counts as a revision even when the model calls it a proposal."""
    if revising and decision.action == "propose":
        return decision.model_copy(update={"action": "revise"})
    return decision


def _decimal(value: Decimal | int | float) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def money(value: Decimal | int | float) -> int | float:
    """Keep whole shekels integral so the JSON context stays compact and exact."""
    amount = _decimal(value)
    if amount == amount.to_integral_value():
        return int(amount)
    return float(amount)


def amount_text(value: Decimal | int | float) -> str:
    """Show an amount with agorot only when they exist."""
    amount = _decimal(value)
    if amount == amount.to_integral_value():
        return str(int(amount))
    return str(amount.quantize(Decimal("0.01")))


def finding(
    constraint: str,
    message: str,
    *,
    item_id: str | None = None,
    traveler_id: str | None = None,
    date: date | None = None,
    expected: str | None = None,
    actual: str | None = None,
) -> ConstraintViolation:
    """Build one actionable finding in the shared evidence format."""
    return ConstraintViolation(
        constraint=constraint, message=message, item_id=item_id, traveler_id=traveler_id,
        date=date, expected=expected, actual=actual,
    )


def context_findings(findings: Sequence[ConstraintViolation]) -> list[dict[str, Any]]:
    """Send findings to a model in the compact JSON shape it can reason about."""
    return [item.model_dump(mode="json", exclude_none=True) for item in findings]


def veto(summary: str, violations: Sequence[ConstraintViolation]) -> AgentDecision[Any]:
    return AgentDecision(action="veto", summary=summary, payload=None, violations=tuple(violations))


def approve(summary: str) -> AgentDecision[Any]:
    return AgentDecision(action="approve", summary=summary)


def carried(decision: AgentDecision[Any], payload: Any) -> AgentDecision[Any]:
    """Keep the model's action and words but attach the payload the code derived."""
    return AgentDecision(
        action=decision.action,
        summary=decision.summary,
        payload=payload,
        violations=decision.violations,
        suggestions=decision.suggestions,
    )
