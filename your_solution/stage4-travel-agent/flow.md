# תרשים זרימה

> אפשר להחליף בתמונה (`flow.png`). כאן שלד ב-Mermaid שמוצג אוטומטית ב-GitHub.

```mermaid
flowchart TD
    S[תרחיש] --> TA[סוכן הנסיעות]
    TA --> A[סוכן מתמחה]
    A --> TA
    TA -->|פסילה: עד 3 סבבים| A
    TA --> OK{אפשר לעמוד בהכול?}
    OK -->|כן| P[trip_plan feasible]
    OK -->|לא| H[trip_plan infeasible + שאלה לנועה]
```
