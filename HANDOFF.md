# Trip Quest | חפיפה לסוכן הבא

## נקודת עצירה

העבודה בענף `feature/04-06-agent-team`. יש לבדוק `git status -sb` ו־`git log -2 --oneline` לפני המשך העבודה. המשתמש ביקש לעבוד בסבבים, לאחד משימות קטנות ולעצור אחרי כל סבב לאישורו. התקשורת איתו בעברית.

הושלמו סעיפים 5.1–5.5 וסעיף 6 במלואו (שלב 3 — הסוכנים, בדיקותיהם המבודדות וקובצי ההגשה). קובץ [TASKS.md](TASKS.md) הוא רשימת המשימות העדכנית. הסבב האחרון הוסיף: חוזי החלטה קומפקטיים (`agents/contracts.py`), בסיס משותף (`agents/base.py`), את `LogisticsAgent`, `ItineraryAgent`, `BudgetAgent` ו־`TravelAgent` (שכבת ההחלטה), `trip_quest/agent_checks.py` לפקודת `main.py agent-check`, ארבע תיקיות `your_solution/stage3-agents/<agent>/` עם `agent.md`, `test_input.json` ו־`test_output.json`, ו־42 בדיקות ב־`tests/test_agents.py`. כל 312 הבדיקות עוברות. ארבע ההרצות המבודדות החיות הושלמו (קריאת מודל אחת לכל סוכן, 14,476 טוקנים סה״כ) והתוצאות והלקחים מתועדים ב־`agent.md`. הטוקן ב־`.env` הוא קצר־תוקף — אם יפוג, לחדש אותו ולבדוק עם `main.py check-bedrock`.

## איך להמשיך

המשימה הבאה היא **7** — שלב 4 של PLACE IL (תזמור, פסילות ותיקונים):

1. `PlanningState` ו־`TravelAgent.run(scenario) -> (plan, trace)` ב־`trip_quest/agents/travel_agent.py` או מודול נפרד: מצב ריצה, סבבים (עד 3), איסוף הצעות מ־`LogisticsAgent`/`ItineraryAgent`/`BudgetAgent`, הרכבת `TripPlan` בקוד ואימותו ב־`validation.py`.
2. מנגנון וטו ותיקון: העברת ממצאים לסוכן האחראי דרך `revise` של אותו סוכן, ביטול אישורים שהתיישנו, זיהוי הצעה חוזרת, מדידת טוקנים לפי סוכן וסבב.
3. `escalate` באמצעות `search.generate_alternatives` ו־`InfeasiblePlan` (`violated_constraints`, `question_for_human`, לפחות שתי חלופות מאומתות), ואז `trace.py` (`TraceRecorder`), `output.py` (שמירת `trip_plan_<id>.json` ו־`trace_<id>.json`) והרצה על `s1`–`s4` אל `your_solution/outputs/` ובדיקה עם `validate.py`.

הערה: `main.py agent-check` מריץ בדיקות מבודדות בלבד; פקודת ההרצה המלאה של הצוות תיווסף במשימה 7.5.

להרצת הבדיקות ב־PowerShell משורש המאגר:

```powershell
Set-Location 'your_solution/yourProjectCode'
.\.venv\Scripts\python.exe -m pytest -q
```

התרחישים, הקטלוג, הסכמה והבודק הרשמי נמצאים ב־`instructions_and_data`. כל הבדיקות פועלות מקומית. לא נדרשות קריאות בתשלום ל־AWS עד לבדיקות הסוכנים במשימה 6.

## החלטות שחשוב לשמר

- `validate_output_schema` מקבלת אובייקט JSON מפוענח. אחרי בדיקת המבנה יש לקרוא ל־`validate_plan` או ל־`validate_alternatives` עם התרחיש המקורי. בפלט JSON להשתמש ב־`model_dump(mode="json", exclude_none=True)`.
- `validate_plan` בודקת אילוצים קשיחים. `evaluate_wishes` מחזירה פשרות נפרדות. שקט נקבע לפי המלון בכל לילה. טבע וחיי לילה נבדקים לפי המשתתפים בפעילות. לשמר פשרות קיימות בנושאים אחרים ולמנוע כפילויות לפי מטייל והעדפה.
- `validate_alternatives` בודקת אילוץ מול התרחיש המקורי ואז בודקת שוב תחת ההקלות. בשילוב עם הסוכן הראשי להעביר `authorized_relaxes` לכל חלופה לפי הסדר. יש צורך בשתי חלופות מלאות ושונות מהותית לפחות.
- `search.py`: `constraints` הוא אוסף ההקלות המאושרות לאותו חיפוש, ו־`preferences` (`SearchPreferences`) הן הצעות הסוכנים שנבחנות ראשונות ועדיין עוברות את כל הבדיקות. `find_feasible_plan` מחזיר `status` — `feasible`, `infeasible` או `incomplete` — עם `evidence` לכל שלב, `violations` ו־`limits`. `infeasible` מוצהר רק כאשר כל היעדים נפסלו בכללים, בתחבורה, בלינה או בחסם העלות. חיפוש חלקי אינו הוכחת אי־היתכנות. הדירוג: רצונות שנענו, אחר כך מחיר, אחר כך זמן פנוי. `find_feasible_plan` בונה את לוח הזמנים ב־`build_schedule` ומריץ `validate_plan` על כל הצעה.
- `generate_alternatives` מחזיר חלופות שעברו `validate_alternatives`. חלופה נשמרת רק אם היא נכשלת בתרחיש המקורי בדיוק באילוצים שהיא מצהירה עליהם. ב־`s4` נוצרות ארבע חלופות (`budget`, `passport`, `abroad_only`, `everyone_travels`) והפשרות בחלופה מתעדות את המחיר, את המועד הנדרש לדרכון של יעל (2027-06-11) ואת המטייל שאינו נוסע.
- לחישוב עלויות להשתמש ב־`calculate_budget` ובמחירי הקטלוג. חריגה מאושרת מהתקרה עדיין דורשת דיווח מדויק. בתרחיש `s4` החסם בלונדון הוא 21,305 ₪ לפני פעילויות מול 17,000 ₪, והוא מחושב מהתרחיש ומהקטלוג. `s1`–`s3` נפתרים באילת ב־`H-ETH-1` עם מענה מלא לכל הרצונות.
- המעקב אחרי הכיסוי של חיובי AWS Marketplace בקרדיטים נשאר פתוח בסעיף 1.1. המשך העבודה המקומית אינו תלוי בו.
