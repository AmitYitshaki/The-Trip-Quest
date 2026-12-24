# The Trip Quest

צוות סוכני AI לתכנון טיול קבוצתי באמצעות Python ו־Amazon Bedrock. הפרויקט בשלבי פיתוח.

## הכנת הסביבה ובדיקת החיבור

1. פותחים PowerShell בתיקיית `your_solution/yourProjectCode` ויוצרים סביבה עם `py -3.13 -m venv .venv`. הפרויקט נבדק עם Python 3.13.
2. מתקינים את הספריות עם `.venv\Scripts\python.exe -m pip install -r requirements.txt`.
3. יוצרים `.env` מקומי על בסיס `.env.example`, מגדירים `AWS_REGION=eu-north-1`, `BEDROCK_MODEL_ID=global.anthropic.claude-haiku-4-5-20251001-v1:0` ומפתח Bedrock זמני בשדה `AWS_BEARER_TOKEN_BEDROCK`.
4. בודקים את החיבור באמצעות `.venv\Scripts\python.exe main.py check-bedrock`. הבדיקה שולחת בקשה קצרה ומציגה את מספר הטוקנים שנצרכו. משתנים שכבר קיימים בסביבת התהליך גוברים על `.env`. לאחר החלפת מפתח זמני, פותחים תהליך Python חדש ומעדכנים גם את משתנה הסביבה אם הוגדר ידנית.
5. בודקים את טעינת מאגר הנתונים באמצעות `.venv\Scripts\python.exe main.py inspect --scenario s1`. ניתן לבחור גם `s2`, `s3` ו־`s4`.

## בדיקות מקומיות

- `.venv\Scripts\python.exe -m pytest -q` מריץ את בדיקות הרגרסיה עם לקוח AWS מדומה.
- `.venv\Scripts\python.exe main.py baseline-validate` משחזר את בדיקות העובדות של הניסוי השמור ומדפיס את הדוחות כ־JSON. ניתן לבחור הרצה אחת באמצעות `--run-dir <path>`.
