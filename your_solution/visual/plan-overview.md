# סקירה חזותית של ארבעת התרחישים

נוצר מקבצי הפלט ב־`your_solution/outputs/`. לכל תרחיש: סטטוס, יעד, עלות מול קטגוריות, תחבורה, לינה, מסלול יומי, פשרות ויומן ריצה.

## s1 — יוצאים לדרך

**סטטוס:** `feasible` · **יעד:** ETH

**עלות:** 13,690 ₪ (transport: 2,000, lodging: 9,600, activities: 2,090, documents: 0, local_transport: 0)

**תחבורה:** `T-ETH-F1` (2027-03-07), `T-ETH-B2` (2027-03-11)

**לינה:** `H-ETH-1` 2027-03-07–2027-03-11 — double: dana, noa; double: itai, ran; single: yael

| תאריך | פעילויות |
|---|---|
| 2027-03-07 | — |
| 2027-03-08 | 08:30–11:30 `A-ETH-01` (noa, dana); 12:00–13:30 `A-ETH-06` (itai); 20:30–23:30 `A-ETH-07` (itai) |
| 2027-03-09 | 08:00–13:00 `A-ETH-02` (itai, ran, yael); 13:30–15:00 `A-ETH-09` (ran, yael); 17:00–19:00 `A-ETH-04` (noa, dana) |
| 2027-03-10 | 10:00–12:00 `A-ETH-08` (noa, dana); 21:00–23:30 `A-ETH-10` (itai) |
| 2027-03-11 | — |

**יומן הריצה:** logistics propose (סבב 1) → itinerary veto (סבב 1) → travel_agent veto (סבב 1) → travel_agent revise (סבב 1) → itinerary veto (סבב 1) → itinerary propose (סבב 2) → logistics approve (סבב 2) → itinerary approve (סבב 2) → budget approve (סבב 2) → travel_agent approve (סבב 2)

## s2 — סוף שבוע עמוס

**סטטוס:** `feasible` · **יעד:** ETH

**עלות:** 8,660 ₪ (transport: 1,200, lodging: 5,040, activities: 2,420, documents: 0, local_transport: 0)

**תחבורה:** `T-ETH-B1` (2027-03-11), `T-ETH-B2` (2027-03-15)

**לינה:** `H-ETH-2` 2027-03-11–2027-03-15 — single: dana | `H-ETH-3` 2027-03-11–2027-03-15 — double: itai, noa; double: ran, yael

| תאריך | פעילויות |
|---|---|
| 2027-03-11 | 13:30–15:00 `A-ETH-06` (itai); 17:00–19:00 `A-ETH-04` (noa, dana, ran, yael) |
| 2027-03-12 | 08:00–13:00 `A-ETH-02` (itai, ran, yael); 14:00–17:00 `A-ETH-01` (noa, dana, ran, yael) |
| 2027-03-13 | 20:30–23:30 `A-ETH-07` (itai) |
| 2027-03-14 | 10:00–12:00 `A-ETH-08` (noa, dana); 12:00–13:30 `A-ETH-09` (ran, yael); 21:00–23:30 `A-ETH-10` (itai) |
| 2027-03-15 | — |

**פשרות:** noa: שקט — העדפת הלינה השקטה לא קיבלה מענה בכל הלילות.

**יומן הריצה:** logistics propose (סבב 1) → itinerary propose (סבב 1) → logistics approve (סבב 1) → itinerary approve (סבב 1) → budget approve (סבב 1) → travel_agent approve (סבב 1)

## s3 — האותיות הקטנות

**סטטוס:** `feasible` · **יעד:** ETH

**עלות:** 15,055 ₪ (transport: 2,800, lodging: 9,600, activities: 2,655, documents: 0, local_transport: 0)

**תחבורה:** `T-ETH-F1` (2027-03-21), `T-ETH-R2` (2027-03-25)

**לינה:** `H-ETH-1` 2027-03-21–2027-03-25 — double: dana, noa; double: itai, ran; single: yael

| תאריך | פעילויות |
|---|---|
| 2027-03-21 | 08:55–11:55 `A-ETH-01` (noa, dana, itai, ran, yael) |
| 2027-03-22 | 08:00–13:00 `A-ETH-02` (dana); 10:00–12:00 `A-ETH-08` (noa, itai, ran, yael); 21:00–23:30 `A-ETH-10` (itai) |
| 2027-03-23 | 12:00–13:30 `A-ETH-06` (itai); 12:00–13:30 `A-ETH-05` (noa, dana, ran, yael) |
| 2027-03-24 | 17:00–19:00 `A-ETH-04` (noa, dana, itai, ran, yael) |
| 2027-03-25 | — |

**יומן הריצה:** logistics propose (סבב 1) → itinerary propose (סבב 1) → logistics approve (סבב 1) → itinerary approve (סבב 1) → budget approve (סבב 1) → travel_agent veto (סבב 1) → travel_agent revise (סבב 1) → itinerary revise (סבב 1) → logistics approve (סבב 2) → itinerary approve (סבב 2) → budget approve (סבב 2) → travel_agent approve (סבב 2)

## s4 — דרישות ההנהלה

**סטטוס:** `infeasible`

**אילוצים מופרים:**
- התרחיש מחייב נסיעה לחו״ל, והיעד שנבחר הוא אילת בישראל.
- הדרכון של יעל תקף עד 2027-05-20. לנסיעה לאתונה נדרש תוקף עד 2027-06-11 לפחות.
- עלות הטיול לקבוצה היא לפחות 21305 ₪ (חסם תחתון לפני פעילויות), והתקרה היא 17000 ₪. כדי לעמוד בתקרה יש להפחית לפחות 4305 ₪.

**שאלה לנועה:** נתונה כרגע אי-היתכנות: היעד צריך להיות חו״ל, דרכון יעל אינו תקף, דנה לא יכולה לעלות 18 מדרגות, והתקציב גבוה ב-4,000-5,300 ₪. האם לשנות את היעד לחו״ל, להעלות את תקרת התקציב, או לשנות הרכב הקבוצה?

| # | relaxes | יעד | מטיילים | עלות |
|---|---|---|---|---:|
| 1 | budget | LON | noa, dana, itai, ran, yael | 21,935 ₪ |
| 2 | passport | ATH | noa, dana, itai, ran, yael | 12,280 ₪ |
| 3 | abroad_only | ETH | noa, dana, itai, ran, yael | 12,515 ₪ |
| 4 | everyone_travels | ATH | noa, dana, itai, ran | 10,020 ₪ |

**יומן הריצה:** logistics veto (סבב 1) → travel_agent escalate (סבב 1)
