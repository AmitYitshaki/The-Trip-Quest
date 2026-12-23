# The Trip Quest

צוות סוכני AI לתכנון טיול קבוצתי באמצעות Python ו־Amazon Bedrock. הפרויקט בשלבי פיתוח.

## הכנת הסביבה ובדיקת החיבור

1. פותחים PowerShell בתיקיית `your_solution/yourProjectCode` ויוצרים סביבה עם `py -3 -m venv .venv`.
2. מתקינים את הספריות עם `.venv\Scripts\python.exe -m pip install -r requirements.txt`.
3. יוצרים `.env` מקומי על בסיס `.env.example`, מגדירים `AWS_REGION=eu-north-1`, `BEDROCK_MODEL_ID=global.anthropic.claude-haiku-4-5-20251001-v1:0` ומפתח Bedrock זמני בשדה `AWS_BEARER_TOKEN_BEDROCK`.
4. בודקים את החיבור באמצעות `.venv\Scripts\python.exe main.py check-bedrock`. הבדיקה שולחת בקשה קצרה ומציגה את מספר הטוקנים שנצרכו. לאחר פקיעת תוקף המפתח הזמני יש לעדכנו ב־`.env`.
5. בודקים את טעינת מאגר הנתונים באמצעות `.venv\Scripts\python.exe main.py inspect --scenario s1`. ניתן לבחור גם `s2`, `s3` ו־`s4`.
