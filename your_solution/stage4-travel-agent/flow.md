# תרשים זרימה — לפי המימוש ב־`TravelAgent.run`

```mermaid
flowchart TD
    S[תרחיש s1–s4] --> L[LogisticsAgent.propose<br/>תפריט מועמדים מהקוד]
    L -->|veto: אין מועמד| E
    L -->|propose| I[ItineraryAgent.propose<br/>פעילויות/ימים/משתתפים]
    I -->|veto: ממצאים| REV
    I -->|propose| A[assemble_plan<br/>FeasiblePlan + calculate_budget + evaluate_wishes]
    A --> R[collect_reviews<br/>logistics.review · itinerary.review · budget.review]
    R --> V{validate_plan + ממצאי וטו<br/>נקי?}
    V -->|כן, ושלושה אישורים| OK[travel_agent approve]
    V -->|יש ממצאים| LE{round < 3?}
    LE -->|כן| D[TravelAgent.decide_next_action<br/>DecisionBoard + findings]
    D --> REV[veto + revise לסוכן אחד<br/>logistics.revise / itinerary.revise]
    REV -->|round + 1| A
    LE -->|לא| E[escalate<br/>find_feasible_plan + generate_alternatives]
    OK --> P[trip_plan_&lt;id&gt;.json + trace_&lt;id&gt;.json]
    E --> P2[trip_plan_&lt;id&gt;.json infeasible<br/>violated_constraints · question_for_human · alternatives]
```

## אירועי היומן (`trace_<id>.json`)
| שלב | אירועים ביומן |
|---|---|
| הצעות | `logistics propose`, `itinerary propose` (או `veto` אם הבחירה אינה מוצעת/לא תקינה) |
| ביקורת | `logistics approve/veto`, `itinerary approve/veto`, `budget approve/veto` |
| תיקון | `travel_agent veto` (הבדיקה הכוללת), `travel_agent revise` (יעד + הנחיה), `itinerary revise` / `logistics revise` |
| סיום | `travel_agent approve` (feasible) או `travel_agent escalate` (infeasible) |

כל הודעה עוברת דרך הסוכן הראשי: הבקשות נרשמות כ־`AgentRequest` והתשובות כ־`AgentResult` עם `request_id`, `round` ו־`plan_version`; `validate_trace` בודק צעדים רציפים מ־1, סוכנים מהצוות, סבבים 1–3, לפחות שני סוכנים ביומן, `escalate` בתוכנית infeasible ואירוע `revise` אחרי `veto` בתוכנית feasible.
