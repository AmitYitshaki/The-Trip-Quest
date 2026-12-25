"""Itinerary agent: daily activities, participants and tradeoffs."""

from collections.abc import Collection, Sequence
from decimal import Decimal
from typing import Any

from trip_quest.agents.base import Agent, approve, carried, context_findings, finding, money, revision_action, veto
from trip_quest.agents.contracts import ItineraryChoice, ItineraryItem, ItineraryProposal, LogisticsProposal
from trip_quest.llm import CallContext
from trip_quest.models import (
    AgentDecision,
    BudgetBreakdown,
    ConstraintViolation,
    DayPlan,
    PlanDetails,
    Relaxation,
    Scenario,
)
from trip_quest.services import search
from trip_quest.services.budget import calculate_budget
from trip_quest.services.scheduling import (
    ActivityRequest,
    build_schedule,
    check_activity_slot,
    check_assignment_travelers,
    find_overlaps,
    get_daily_window,
    get_opening_hours,
    get_trip_dates,
)


PROPOSE_MAX_TOKENS = 2000

ITINERARY_INSTRUCTIONS = """אתה סוכן המסלול של צוות תכנון טיול. הלוגיסטיקה — יעד, כרטיסים ומלון — כבר אושרה,
ואתה בוחר אילו פעילויות מהקטלוג לשובץ, לאיזה יום ולמי מהמטיילים. כל מזהה חייב להופיע ברשימת הפעילויות שקיבלת.

כללים:
- ימים ושעות: הפעילות חייבת להיות פתוחה בתאריך (לפי hours). שעות ההתחלה והסיום ייקבעו בקוד לפי שעות הפתיחה,
  חלונות הזמן של המשתתפים (windows) ומשך הפעילות.
- כבד את חלון הזמן של כל משתתף ביום הפעילות, כולל שעות ההגעה והחזרה.
- כבד נגישות (max_steps), תזונה (dietary: צמחוני מחייב vegetarian_ok=true בפעילות אוכל) ורצונות המטיילים (wishes).
- אפשר לפצל את הקבוצה: אפשר להציע פעילות לחלק מהמטיילים בלבד, ופעילויות שונות לאותם מטיילים צריכות להיות בימים שונים.
- אל תחרוג מהיתרה לתקציב הפעילויות שמופיעה ב-current_costs.
- אם קיבלת feedback, תקן את הממצאים והתייחס אליהם ב-summary.
- אם אין אפשרות סבירה לשיבוץ, החזר action=veto עם violations.

החזר action=propose עם payload.items: רשימת {activity_id, day (YYYY-MM-DD או null), traveler_ids}.
ב-summary כתוב במשפט אחד את הרעיון של המסלול. הקוד יבנה לוח זמנים מלא עם שעות מאומתות ויתעד פשרות על רצונות."""


def _clock(minutes: int) -> str:
    hour, minute = divmod(minutes, 60)
    return f"{hour:02d}:{minute:02d}"


class ItineraryAgent(Agent):
    """Chooses activities for each trip day on top of an approved logistics part."""

    role = "itinerary"

    def build_context(
        self,
        scenario: Scenario,
        logistics: LogisticsProposal,
        constraints: Collection[Relaxation] = (),
        feedback: Sequence[ConstraintViolation] = (),
        *,
        previous: Sequence[ItineraryItem] = (),
    ) -> dict[str, Any]:
        """The exact context the model receives: windows, catalog activities and budget left."""
        rules = self.repository.get_destination_rules(logistics.destination)
        world_rules = self.repository.get_world_rules()
        world = self.repository.load_world()
        dates, _ = get_trip_dates(scenario)
        party = list(logistics.traveler_ids)
        travelers = {traveler.id: traveler for traveler in scenario.travelers}
        windows = []
        for day in dates:
            clocks = {}
            for traveler_id in party:
                window = get_daily_window(
                    scenario, traveler_id, logistics.transport, world_rules, day, repository=self.repository,
                )
                clocks[traveler_id] = {"start": _clock(window.start_min), "end": _clock(window.end_min)}
            windows.append({"date": str(day), "windows": clocks})
        activities = []
        for activity in sorted(world.activities.values(), key=lambda item: item.id):
            if activity.city != logistics.destination:
                continue
            hours = {}
            for day in dates:
                opening = get_opening_hours(activity, day)
                hours[str(day)] = f"{opening[0]}-{opening[1]}" if opening else None
            activities.append({
                "id": activity.id,
                "name": activity.name,
                "category": activity.category,
                "price_pp": money(Decimal(str(activity.price_pp))),
                "duration_min": activity.duration_min,
                "steps": activity.steps,
                "vegetarian_ok": activity.vegetarian_ok,
                "quiet": activity.quiet,
                "hours": hours,
            })
        draft = PlanDetails(
            destination=logistics.destination,
            traveler_ids=party,
            transport=logistics.transport,
            lodging=logistics.lodging,
            days=[DayPlan(date=dates[0], items=[])],
            documents=logistics.documents,
            budget=BudgetBreakdown(total=0),
        )
        costs = calculate_budget(draft, scenario, repository=self.repository)
        remaining = {
            traveler_id: money(
                Decimal(str(travelers[traveler_id].personal_budget_ils)) - costs.per_traveler[traveler_id]
            )
            for traveler_id in party if travelers[traveler_id].personal_budget_ils is not None
        }
        context = {
            "scenario_id": scenario.scenario_id,
            "destination": logistics.destination,
            "destination_name": rules.name,
            "travelers": [
                {
                    "id": traveler_id,
                    "name": travelers[traveler_id].name,
                    "wishes": list(travelers[traveler_id].wishes),
                    "max_steps": travelers[traveler_id].max_steps,
                    "dietary": travelers[traveler_id].dietary,
                }
                for traveler_id in party
            ],
            "windows": windows,
            "activities": activities,
            "current_costs": {
                "group_budget_ils": scenario.group_budget_ils,
                "spent_before_activities": money(costs.budget.total),
                "remaining_for_activities": money(Decimal(scenario.group_budget_ils) - costs.budget.total),
                "per_traveler_remaining": remaining,
            },
            "relaxes": [item for item in search.RELAXATIONS if item in set(constraints)],
            "feedback": context_findings(feedback),
        }
        if previous:
            context["previous_items"] = [item.model_dump(mode="json", exclude_none=True) for item in previous]
        return context

    def propose(
        self,
        scenario: Scenario,
        logistics: LogisticsProposal,
        constraints: Collection[Relaxation] = (),
        feedback: Sequence[ConstraintViolation] = (),
        *,
        call_context: CallContext | None = None,
    ) -> AgentDecision[Any]:
        """Ask the model for activities and derive a validated schedule."""
        return self._propose(
            scenario, logistics, constraints, feedback, previous=(), call_context=call_context,
        )

    def revise(
        self,
        scenario: Scenario,
        logistics: LogisticsProposal,
        previous_proposal: ItineraryProposal,
        feedback: Sequence[ConstraintViolation],
        *,
        constraints: Collection[Relaxation] = (),
        call_context: CallContext | None = None,
    ) -> AgentDecision[Any]:
        """Offer a corrected itinerary after the lead agent forwarded veto findings."""
        previous = tuple(
            ItineraryItem(activity_id=slot.activity_id, day=day.date, traveler_ids=list(slot.traveler_ids))
            for day in previous_proposal.days for slot in day.items
        )
        return self._propose(
            scenario, logistics, constraints, feedback, previous=previous, call_context=call_context,
        )

    def _propose(
        self,
        scenario: Scenario,
        logistics: LogisticsProposal,
        constraints: Collection[Relaxation],
        feedback: Sequence[ConstraintViolation],
        *,
        previous: Sequence[ItineraryItem],
        call_context: CallContext | None,
    ) -> AgentDecision[Any]:
        context = self.build_context(scenario, logistics, constraints, feedback, previous=previous)
        decision = self._ask(
            ITINERARY_INSTRUCTIONS, context, AgentDecision[ItineraryChoice],
            scenario_id=scenario.scenario_id, max_tokens=PROPOSE_MAX_TOKENS, call_context=call_context,
        )
        decision = revision_action(decision, revising=bool(previous))
        if decision.action == "veto":
            return AgentDecision(
                action="veto", summary=decision.summary, payload=None,
                violations=decision.violations, suggestions=decision.suggestions,
            )
        world = self.repository.load_world()
        dates, _ = get_trip_dates(scenario)
        party = set(logistics.traveler_ids)
        requests = []
        problems = []
        for item in decision.payload.items:
            activity = world.activities.get(item.activity_id)
            if activity is None or activity.city != logistics.destination:
                problems.append(finding(
                    "activity", f"הפעילות {item.activity_id} אינה בקטלוג של {logistics.destination}.",
                    item_id=item.activity_id, expected="פעילות ביעד", actual=item.activity_id,
                ))
                continue
            if (
                not item.traveler_ids or len(set(item.traveler_ids)) != len(item.traveler_ids)
                or not set(item.traveler_ids) <= party
            ):
                problems.append(finding(
                    "traveler", f"המשתתפים בפעילות {item.activity_id} אינם בין המטיילים הפעילים.",
                    item_id=item.activity_id, expected=", ".join(logistics.traveler_ids),
                    actual=", ".join(item.traveler_ids),
                ))
                continue
            if item.day is not None and item.day not in dates:
                problems.append(finding(
                    "days", f"היום {item.day} אינו בטווח הטיול.", item_id=item.activity_id,
                    date=item.day, expected=f"{dates[0]}–{dates[-1]}", actual=str(item.day),
                ))
                continue
            requests.append(ActivityRequest(item.activity_id, tuple(item.traveler_ids), item.day))
        if problems:
            return veto("ההצעה כוללת פעילויות או משתתפים שאינם אפשריים.", problems)
        schedule = build_schedule(
            scenario, logistics.transport, traveler_ids=list(logistics.traveler_ids),
            requests=requests, repository=self.repository,
        )
        requested = {
            f"{world.activities[request.activity_id].name} ({request.activity_id})": request
            for request in requests
        }
        unplaced = [
            finding(
                "activity", f"הפעילות {request.activity_id} לא שובצה: {tradeoff.reason}",
                item_id=request.activity_id, traveler_id=tradeoff.traveler_id,
                expected="שיבוץ אפשרי", actual="לא שובץ",
            )
            for tradeoff in schedule.tradeoffs
            if (request := requested.get(tradeoff.issue)) is not None
        ]
        proposal = ItineraryProposal(days=schedule.days, tradeoffs=schedule.tradeoffs)
        if unplaced:
            return AgentDecision(
                action=decision.action, summary=decision.summary, payload=proposal,
                violations=tuple(unplaced), suggestions=decision.suggestions,
            )
        return carried(decision, proposal)

    def review(
        self,
        days: Sequence[DayPlan],
        scenario: Scenario,
        logistics: LogisticsProposal,
    ) -> AgentDecision[Any]:
        """Approve or veto the daily schedule using the shared scheduling checks."""
        rules = self.repository.get_world_rules()
        world = self.repository.load_world()
        dates, _ = get_trip_dates(scenario)
        party = [traveler for traveler in scenario.travelers if traveler.id in set(logistics.traveler_ids)]
        participants = {traveler.id: traveler for traveler in party}
        planned = {day.date: day for day in days}
        findings = [
            finding("days", f"חסר יום בתוכנית לתאריך {day}.", expected=str(day), actual="חסר")
            for day in dates if day not in planned
        ]
        findings += [
            finding("days", f"התאריך {day} מחוץ לטיול.", expected=f"{dates[0]}–{dates[-1]}", actual=str(day))
            for day in sorted(set(planned) - set(dates))
        ]
        for day in days:
            if day.date not in dates:
                continue
            findings += find_overlaps(day)
            windows = {
                traveler.id: get_daily_window(
                    scenario, traveler.id, logistics.transport, rules, day.date, repository=self.repository,
                )
                for traveler in party
            }
            for slot in day.items:
                findings += check_assignment_travelers(slot.traveler_ids, participants, slot.activity_id, day.date)
                activity = world.activities.get(slot.activity_id)
                if activity is None:
                    findings.append(finding(
                        "grounding", f"הפעילות {slot.activity_id} אינה מופיעה בקטלוג.",
                        item_id=slot.activity_id, date=day.date, expected="פעילות בקטלוג",
                        actual=slot.activity_id,
                    ))
                    continue
                if activity.city != logistics.destination:
                    findings.append(finding(
                        "activity", f"הפעילות {activity.name} שייכת ליעד אחר.",
                        item_id=slot.activity_id, date=day.date, expected=logistics.destination,
                        actual=activity.city,
                    ))
                    continue
                for traveler_id in slot.traveler_ids:
                    if traveler_id in participants:
                        findings += check_activity_slot(
                            slot, activity, participants[traveler_id], windows[traveler_id],
                        )
        if findings:
            return veto(f"נמצאו {len(findings)} ממצאים במסלול היומי.", findings)
        return approve(
            f"המסלול היומי של {logistics.destination} תקין: זמינות, שעות, נגישות ותזונה עומדים בכללים."
        )