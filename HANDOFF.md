# Trip Quest | חפיפה לסוכן הבא

## נקודת עצירה

העבודה בענף `feature/04-06-agent-team`. יש לבדוק `git status -sb` ו־`git log -2 --oneline` לפני המשך העבודה. המשתמש ביקש לעבוד בסבבים, לאחד משימות קטנות ולעצור אחרי כל סבב לאישורו. התקשורת איתו בעברית.

הושלמו סעיפים 5–7, 8.6 וסעיף 9 במלואו: שלב 3 (הסוכנים וההרצות המבודדות), שלב 4 (תזמור, וטו ותיקונים, הסלמה, יומן ריצה וכתיבת תוצרים) ושמונת קובצי ההגשה ב־`your_solution/outputs/`. קובץ [TASKS.md](TASKS.md) הוא רשימת המשימות העדכנית. הסבב האחרון הוסיף: `trip_quest/trace.py`, `trip_quest/planning.py` (`PlanningState`, `assemble_plan`, `MAX_REQUESTS`), `trip_quest/output.py`, `trip_quest/runner.py`, את `TravelAgent.run`/`collect_reviews`/`request_revision`/`can_approve`/`escalate` ב־`trip_quest/agents/travel_agent.py`, את פקודת `main.py run --scenario/--all`, `tests/test_orchestration.py` (12 בדיקות) ואת שלושת קובצי התיעוד של שלב 4. כל 321 הבדיקות עוברות, והבודק הרשמי על ארבעת התוצרים מחזיר "הכול עבר. אפשר להגיש.".

## איך להמשיך

הפרויקט **מוכן להגשה**. כל דרישות החובה הושלמו (סעיפים 0–9, 8 במלואו, 10.1–10.7); 326 בדיקות עוברות, הבודק הרשמי מחזיר "הכול עבר. אפשר להגיש.", והריפו פורסם לענף `main`. נשארו:

1. **10.8 — הגשה:** לשלוח את הקישור https://github.com/AmitYitshaki/The-Trip-Quest בטופס ההגשה של PLACE IL, לאחר אישור המשתמש (הטופס מופיע ב־TASKS.md).
2. **רשות (סעיף 11):** הושלמה — התצוגה החזותית `your_solution/visual/plan-overview.md` (עם `build_overview.py`), הסרטון `your_solution/visual/demo.mp4` (105 שניות, 11 שקופיות אוטומטיות מקבצי הפלט עם מעברי Fade ופס התקדמות, נוצר עם `make_demo_video.py`) ולוח המגע `storyboard.png`. הכלים ב־`visual/requirements-visual.txt`; מריצים מתוך `.venv` של הפרויקט.
3. **מעקב (1.1):** לוודא שחשבון החיוב מכוסה בקרדיטים של AWS Marketplace.

הרצת הבדיקות והצוות ב־PowerShell משורש המאגר:

```powershell
Set-Location 'your_solution/yourProjectCode'
.\.venv\Scripts\python.exe -m pytest -q                     # 321 בדיקות
.\.venv\Scripts\python.exe main.py run --all                # ארבעת התרחישים → your_solution/outputs
py -3 ..\..\instructions_and_data\selfValidationTool\validate.py   # הבודק הרשמי
```
הטוקן ב־`.env` הוא קצר־תוקף — אם יפוג, לחדש אותו ולבדוק עם `main.py check-bedrock`.

## החלטות שחשוב לשמר

- `validate_output_schema` מקבלת אובייקט JSON מפוענח. אחרי בדיקת המבנה יש לקרוא ל־`validate_plan` או ל־`validate_alternatives` עם התרחיש המקורי. בפלט JSON להשתמש ב־`model_dump(mode="json", exclude_none=True)`.
- `validate_plan` בודקת אילוצים קשיחים. `evaluate_wishes` מחזירה פשרות נפרדות. שקט נקבע לפי המלון בכל לילה. טבע וחיי לילה נבדקים לפי המשתתפים בפעילות. לשמר פשרות קיימות בנושאים אחרים ולמנוע כפילויות לפי מטייל והעדפה.
- `validate_alternatives` בודקת אילוץ מול התרחיש המקורי ואז בודקת שוב תחת ההקלות. בשילוב עם הסוכן הראשי להעביר `authorized_relaxes` לכל חלופה לפי הסדר. יש צורך בשתי חלופות מלאות ושונות מהותית לפחות.
- `search.py`: `constraints` הוא אוסף ההקלות המאושרות לאותו חיפוש, ו־`preferences` (`SearchPreferences`) הן הצעות הסוכנים שנבחנות ראשונות ועדיין עוברות את כל הבדיקות. `find_feasible_plan` מחזיר `status` — `feasible`, `infeasible` או `incomplete` — עם `evidence` לכל שלב, `violations` ו־`limits`. `infeasible` מוצהר רק כאשר כל היעדים נפסלו בכללים, בתחבורה, בלינה או בחסם העלות. חיפוש חלקי אינו הוכחת אי־היתכנות. הדירוג: רצונות שנענו, אחר כך מחיר, אחר כך זמן פנוי. `find_feasible_plan` בונה את לוח הזמנים ב־`build_schedule` ומריץ `validate_plan` על כל הצעה.
- `generate_alternatives` מחזיר חלופות שעברו `validate_alternatives`. חלופה נשמרת רק אם היא נכשלת בתרחיש המקורי בדיוק באילוצים שהיא מצהירה עליהם. ב־`s4` נוצרות ארבע חלופות (`budget`, `passport`, `abroad_only`, `everyone_travels`) והפשרות בחלופה מתעדות את המחיר, את המועד הנדרש לדרכון של יעל (2027-06-11) ואת המטייל שאינו נוסע.
- לחישוב עלויות להשתמש ב־`calculate_budget` ובמחירי הקטלוג. חריגה מאושרת מהתקרה עדיין דורשת דיווח מדויק. בתרחיש `s4` החסם בלונדון הוא 21,305 ₪ לפני פעילויות מול 17,000 ₪, והוא מחושב מהתרחיש ומהקטלוג. `s1`–`s3` נפתרים באילת עם `H-ETH-1` (ב־`s2` נבחר מלון זול יותר והפשרה על "שקט" מתועדת ב־`tradeoffs`).
- **תזמור (שלב 4):** `TravelAgent.run(scenario)` מחזיר `(plan, trace)`; כל בקשה נרשמת כ־`AgentRequest` ותשובה כ־`AgentResult` (`PlanningState.request/accept`), `round` 1–3, ו־`plan_version` גדל בכל שינוי הצעה. וטו של המסלול בהצעה הראשונה או ממצאי בדיקה אינם מסלימים: הסוכן הראשי בוחר יעד (`decide_next_action`), נרשם `travel_agent veto` → `revise`, והסוכן האחראי מחזיר הצעה מתוקנת. "הערות רכות" (פעילות שלא שובצה) מניעות סבב שיפור אחד בלבד; הצעה חוזרת ללא שינוי מעבירה את התיקון לסוכן השני (`state.repeated`). `MAX_REQUESTS=18` הגנת תפעולית.
- **הסלמה:** `InfeasiblePlan` נבנה מ־`search.find_feasible_plan` (ממצאי יעד/חסם → `violated_constraints` בעברית), שאלה אחת מהסוכן הראשי, ו־`alternatives` מ־`search.generate_alternatives` לאחר `validate_alternatives` (אם נוצרה חלופה אחת — מתווספת התוכנית הנוכחית עם `relaxes` שהיא מפרה).
- **תוצרים:** `output.save_outputs` כותב זוג `.tmp` ומחליף יחד לאחר `check_products` (`validate_output_schema` + `validate_plan`/`validate_alternatives` + `validate_trace`); אף פעם לא נכתב קובץ שנכשל. `runner.usage_by_agent` מסכם טוקנים לפי סוכן וסבב.
- המעקב אחרי הכיסוי של חיובי AWS Marketplace בקרדיטים נשאר פתוח בסעיף 1.1. המשך העבודה המקומית אינו תלוי בו.
