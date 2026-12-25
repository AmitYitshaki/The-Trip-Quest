# The Trip Quest

צוות סוכני AI לתכנון טיול קבוצתי: סוכן נסיעות ראשי (`TravelAgent`) ושלושה מתמחים — לוגיסטיקה (`LogisticsAgent`), מסלול (`ItineraryAgent`) ותקציב (`BudgetAgent`) — ב־Python עם Amazon Bedrock (Claude Haiku 4.5) ואימות עובדות דטרמיניסטי. הסוכנים בוחרים מזהים מתוך תפריט מועמדים שנבנה בקוד, כל תוצר נבדק מול חבילת הנתונים, והצוות מנהל וטו, תיקונים (עד שלושה סבבים) והסלמה לנועה עם חלופות מלאות.

## התקנה והרצה

```powershell
cd your_solution/yourProjectCode
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env      # למלא AWS_REGION, BEDROCK_MODEL_ID, AWS_BEARER_TOKEN_BEDROCK
.\.venv\Scripts\python.exe main.py check-bedrock     # בדיקת חיבור קצרה למודל
.\.venv\Scripts\python.exe main.py run --all         # ארבעת התרחישים → your_solution/outputs
```

- דרישות: Python 3.13, חשבון Amazon Bedrock עם גישה ל־`global.anthropic.claude-haiku-4-5-20251001-v1:0` באזור `eu-north-1`. משתני הסביבה בסביבת התהליך גוברים על קובץ `.env`.
- אין מפתחות בריפו (הריפו ציבורי): `.env` נשאר מקומי, ו־`.env.example` מכיל שמות משתנים ריקים. כל מריץ מספק את פרטי ה־Bedrock שלו — דרך `.env` או משתני סביבה; אפשר להחליף את `BEDROCK_MODEL_ID` בכל מודל Bedrock אחר שתומך ב־Converse וב־Structured Outputs. הבדיקות (`pytest`) והפקודות `inspect`/`baseline-validate` אינן דורשות AWS כלל.
- הפלט נכתב ל־`your_solution/outputs/` כזוג לכל תרחיש: `trip_plan_<id>.json` ו־`trace_<id>.json`, רק לאחר אימות סכימה, אילוצים ותקינות יומן.
- בדיקת קבלה רשמית: מהשורש `.\.\.\..\..\py -3 instructions_and_data\selfValidationTool\validate.py` (או `py -3 instructions_and_data/selfValidationTool/validate.py` מתוך הריפו).

## פקודות נוספות

| פקודה | מה עושה |
|---|---|
| `main.py run --scenario s2` | הרצת הצוות על תרחיש בודד ושמירת הזוג תחת `your_solution/outputs/` |
| `main.py inspect --scenario s1` | טעינת התרחיש ומאגר הנתונים: 14 אפשרויות תחבורה, 9 מלונות, 30 פעילויות |
| `main.py agent-check --agent logistics` | בדיקה מבודדת של סוכן (`logistics` / `itinerary` / `budget` / `travel`; `--dry-run` כותב רק קלט) ושומרת `test_input.json`/`test_output.json` ב־`your_solution/stage3-agents/` |
| `main.py baseline --scenario s2` | הניסוי של הסוכן היחיד משלב 1, עם שמירת התשובה הגולמית |
| `main.py baseline-validate [--run-dir <path>]` | שחזור בדיקות העובדות של התשובות השמורות משלב 1 |
| `.venv\Scripts\python.exe -m pytest -q` | כל בדיקות הרגרסיה עם לקוח AWS מדומה (326 בדיקות) |

## מבנה ותיעוד

- `trip_quest/` — `models.py`, `repository.py`, `llm.py`, `config.py`, `baseline.py`, `baseline_validation.py`, `planning.py`, `runner.py`, `trace.py`, `output.py`, `agent_checks.py`.
- `trip_quest/services/` — לוגיקה דטרמיניסטית: `eligibility.py`, `scheduling.py`, `budget.py`, `validation.py`, `search.py`.
- `trip_quest/agents/` — חוזי החלטה (`contracts.py`), בסיס משותף (`base.py`) וארבעת הסוכנים.
- `tests/` — 326 בדיקות; ארכיטקטורה, פרומפטים ותיעוד שלבי PLACE IL ב־`your_solution/` וב־`TASKS.md` בשורש הריפו.
- בדיקת סגנון סטטית (אופציונלית, ראו `requirements-dev.txt`): `.venv\Scripts\python.exe -m ruff check` לפי `pyproject.toml`.
