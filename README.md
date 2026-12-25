# The Trip Quest — צוות סוכני AI לתכנון טיול

צוות סוכני AI שמתכנן טיול של חמישה ימים לחמישה מטיילים עם תקציב קבוצתי ואילוצים אישיים: סוכן נסיעות ראשי (`TravelAgent`) מתזמר שלושה מתמחים — לוגיסטיקה (`LogisticsAgent`), מסלול (`ItineraryAgent`) ותקציב (`BudgetAgent`) — אוסף אישורים, מנהל וטו ותיקונים ממוקדים (עד שלושה סבבים), ומאשר תוכנית מאומתת או עוצר ופונה לנועה עם שאלה אחת ולפחות שתי חלופות מלאות ומאומתות.
נבנה ב־Python עם Amazon Bedrock (Claude Haiku 4.5, Structured Outputs) ואימות עובדות דטרמיניסטי מלא מול חבילת הנתונים; כל בחירה של מודל עוברת אימות בקוד.
נוצר עבור אתגר **The Trip Quest** של Place IL; התוצרים לארבעת התרחישים (`trip_plan_s1..s4.json`, `trace_s1..s4.json`) נמצאים ב־`your_solution/outputs/` ועברו את הבודק הרשמי (`py -3 instructions_and_data/selfValidationTool/validate.py`).

## הרצה

```powershell
cd your_solution/yourProjectCode
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env        # AWS_REGION, BEDROCK_MODEL_ID, AWS_BEARER_TOKEN_BEDROCK
.\.venv\Scripts\python.exe main.py run --all      # ארבעת התרחישים → your_solution/outputs
```

הוראות מלאות, פקודות נוספות ומבנה הקוד ב־[`your_solution/yourProjectCode/README.md`](your_solution/yourProjectCode/README.md). תוכנית העבודה והמשימות ב־[`TASKS.md`](TASKS.md), ותיעוד ארבעת שלבי האתגר (סוכן יחיד, תכנון צוות, סוכנים בודדים, סוכן נסיעות) ב־`your_solution/`.
תצוגה חזותית וסרטון הדגמה קצר (105 שניות, נוצר אוטומטית מקבצי הפלט): `your_solution/visual/` (`plan-overview.md`, `demo.mp4`, `storyboard.png`).

---

## זכויות יוצרים

כל החומרים המקוריים באתגר (תרחישים, קטלוג, סכמה ובודק) הם קניינה של **Place IL**. אסור להעתיק או לעשות בהם שימוש מחוץ לאתגר ללא אישור מראש ובכתב מ-Place IL.

© Place IL
