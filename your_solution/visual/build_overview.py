"""Build a readable visual overview of the four submitted plans from the output files."""

import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
OUTPUTS = HERE.parent / "outputs"
TARGET = HERE / "plan-overview.md"
TITLES = {"s1": "יוצאים לדרך", "s2": "סוף שבוע עמוס", "s3": "האותיות הקטנות", "s4": "דרישות ההנהלה"}


def main() -> None:
    lines = [
        "# סקירה חזותית של ארבעת התרחישים",
        "",
        "נוצר מקבצי הפלט ב־`your_solution/outputs/`. לכל תרחיש: סטטוס, יעד, עלות מול קטגוריות, "
        "תחבורה, לינה, מסלול יומי, פשרות ויומן ריצה.",
        "",
    ]
    for scenario_id, title in TITLES.items():
        plan = json.loads((OUTPUTS / f"trip_plan_{scenario_id}.json").read_text(encoding="utf-8"))
        trace = json.loads((OUTPUTS / f"trace_{scenario_id}.json").read_text(encoding="utf-8"))
        lines += [f"## {scenario_id} — {title}", ""]
        heading = f"**סטטוס:** `{plan['status']}`"
        if plan.get("destination"):
            heading += f" · **יעד:** {plan['destination']}"
        lines += [heading, ""]
        if plan["status"] == "feasible":
            budget = plan["budget"]
            breakdown = ", ".join(f"{key}: {value:,}" for key, value in budget.get("by_category", {}).items())
            lines += [f"**עלות:** {budget['total']:,} ₪" + (f" ({breakdown})" if breakdown else ""), ""]
            tickets = ", ".join(f"`{booking['transport_id']}` ({booking['date']})" for booking in plan["transport"])
            lines += [f"**תחבורה:** {tickets}", ""]
            stays = []
            for stay in plan["lodging"]:
                rooms = "; ".join(
                    f"{room['room_type']}: {', '.join(room['traveler_ids'])}" for room in stay["rooms"]
                )
                stays.append(f"`{stay['hotel_id']}` {stay['check_in']}–{stay['check_out']} — {rooms}")
            lines += ["**לינה:** " + " | ".join(stays), ""]
            lines += ["| תאריך | פעילויות |", "|---|---|"]
            for day in plan["days"]:
                items = "; ".join(
                    f"{slot['start']}–{slot['end']} `{slot['activity_id']}` ({', '.join(slot['traveler_ids'])})"
                    for slot in day["items"]
                )
                lines.append(f"| {day['date']} | {items or '—'} |")
            lines.append("")
            if plan.get("tradeoffs"):
                tradeoffs = "; ".join(
                    f"{item.get('traveler_id', 'קבוצה')}: {item['issue']} — {item['decision']}"
                    for item in plan["tradeoffs"]
                )
                lines += [f"**פשרות:** {tradeoffs}", ""]
        else:
            lines.append("**אילוצים מופרים:**")
            lines += [f"- {item}" for item in plan["violated_constraints"]]
            lines += ["", f"**שאלה לנועה:** {plan['question_for_human']}", ""]
            lines += ["| # | relaxes | יעד | מטיילים | עלות |", "|---|---|---|---|---:|"]
            for index, alternative in enumerate(plan["alternatives"], 1):
                lines.append(
                    f"| {index} | {', '.join(alternative['relaxes'])} | {alternative['destination']} | "
                    f"{', '.join(alternative.get('traveler_ids', []))} | {alternative['budget']['total']:,} ₪ |"
                )
            lines.append("")
        events = " → ".join(f"{event['agent']} {event['action']} (סבב {event['round']})" for event in trace)
        lines += [f"**יומן הריצה:** {events}", ""]
    TARGET.write_text("\n".join(lines), encoding="utf-8")
    print(f"written {TARGET} ({len(lines)} lines)")


if __name__ == "__main__":
    main()
