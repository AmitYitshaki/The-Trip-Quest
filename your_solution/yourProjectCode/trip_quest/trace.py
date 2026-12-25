"""Ordered execution trace of the planning team."""

from collections.abc import Mapping, Sequence
from typing import Any

from trip_quest.models import PlanningRound, TraceAction, TraceEvent

TEAM = ("travel_agent", "logistics", "itinerary", "budget")
ACTIONS = ("propose", "veto", "revise", "approve", "escalate")
MAX_ROUNDS = 3


class TraceRecorder:
    """Count consecutive steps and keep every real team action in order."""

    def __init__(self, scenario_id: str | None = None):
        self.scenario_id = scenario_id
        self._events: list[TraceEvent] = []

    @property
    def events(self) -> tuple[TraceEvent, ...]:
        return tuple(self._events)

    def record(self, agent: str, action: TraceAction, summary: str, round_number: PlanningRound) -> TraceEvent:
        """Append one action; steps are always consecutive from one."""
        if agent not in TEAM:
            raise ValueError(f"Unknown team agent: {agent!r}")
        text = summary.strip()
        if not text:
            raise ValueError("A trace event needs a summary")
        event = TraceEvent(
            step=len(self._events) + 1, agent=agent, action=action, summary=text, round=round_number,
        )
        self._events.append(event)
        return event

    def actions(self) -> list[str]:
        return [event.action for event in self._events]

    def agents(self) -> set[str]:
        return {event.agent for event in self._events}

    def to_list(self) -> list[dict[str, Any]]:
        return [event.model_dump(mode="json") for event in self._events]


def validate_trace(trace: Sequence[Mapping[str, Any]], status: str) -> list[str]:
    """Report the problems the submission validator would look for."""
    problems: list[str] = []
    if not trace:
        return ["trace: היומן ריק."]
    for index, event in enumerate(trace, 1):
        missing = {"step", "agent", "action", "summary", "round"} - set(event)
        if missing:
            problems.append(f"trace: בשורה {index} חסרים השדות {sorted(missing)}.")
            continue
        if event["step"] != index:
            problems.append(f"trace: הצעד בשורה {index} הוא {event['step']} במקום {index}.")
        if event["agent"] not in TEAM:
            problems.append(f"trace: הסוכן {event['agent']!r} אינו שייך לצוות.")
        if event["action"] not in ACTIONS:
            problems.append(
                f"trace: הפעולה {event['action']!r} בשורה {index} אינה חוקית (מותר: {', '.join(ACTIONS)})."
            )
        if event["round"] not in (1, 2, 3):
            problems.append(f"trace: הסבב {event['round']} מחוץ לטווח 1–3.")
        if not str(event["summary"]).strip():
            problems.append(f"trace: בשורה {index} חסר הסבר.")
    agents = {event.get("agent") for event in trace}
    actions = [event.get("action") for event in trace]
    if len(agents) < 2:
        problems.append("trace: מופיע סוכן אחד בלבד, והצוות צריך להיראות ביומן.")
    if status == "infeasible" and "escalate" not in actions:
        problems.append("trace: התוכנית infeasible בלי אירוע escalate.")
    if status == "feasible" and "escalate" in actions:
        problems.append("trace: יש escalate בתוכנית feasible.")
    if status == "feasible" and "veto" in actions and "revise" not in actions:
        problems.append("trace: יש וטו בתוכנית feasible בלי תיקון.")
    return problems
