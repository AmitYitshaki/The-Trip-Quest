#!/usr/bin/env python3
"""
בודק עצמי להגשה של The Trip Quest.

מריצים מתיקיית השורש של הריפו:
    python3 instructions_and_data/selfValidationTool/validate.py

הוא קורא את כל קובצי trip_plan_<תרחיש>.json ו-trace_<תרחיש>.json שבתיקיית outputs,
בודק אותם מול התרחישים (scenarios) ועולם הנסיעות (data), ומדפיס מה עבר ומה נכשל.
הוא לא מריץ שום קוד שלכם, ולא קורא לשום שירות ברשת. דורש Python 3.8 ומעלה, בלי התקנות.
"""
import json, os, sys, datetime as dt

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')  # instructions_and_data
REPO = os.path.join(ROOT, '..')
DOW = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']
RELAX_KEYS = {'budget', 'passport', 'abroad_only', 'everyone_travels'}
MAX_ROUNDS = 3


def load(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def tmin(t):
    h, m = t.split(':')
    return int(h) * 60 + int(m)


def d_of(s):
    return dt.date.fromisoformat(s)


def dow(date):
    return DOW[date.weekday()]


def add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    m += 1
    import calendar
    return dt.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


class World:
    def __init__(self, data_dir):
        self.rules = load(os.path.join(data_dir, 'rules.json'))
        self.transport = {t['id']: t for t in load(os.path.join(data_dir, 'transport.json'))}
        self.hotels = {h['id']: h for h in load(os.path.join(data_dir, 'hotels.json'))}
        self.acts = {a['id']: a for a in load(os.path.join(data_dir, 'activities.json'))}


def hours_for(act, day):
    o = act.get('hours_override', {}).get(day)
    return (o[0], o[1]) if o else (act['open'], act['close'])


def compute(world, scn, plan, fails):
    """Checks the hard constraints. Returns (computed_total, per_traveler_cost)."""
    F = fails.append
    relax = set(plan.get('_relax', []))
    rules = world.rules
    trip = scn['trip']
    start, end = d_of(trip['start_date']), d_of(trip['end_date'])
    nights = (end - start).days
    all_ids = [t['id'] for t in scn['travelers']]
    tmap = {t['id']: t for t in scn['travelers']}

    dest = plan.get('destination')
    if dest not in rules['destinations'] or dest not in scn['destinations_allowed']:
        F(f'destination: היעד "{dest}" לא קיים בחבילה')
        return None, {}
    dinfo = rules['destinations'][dest]
    if scn.get('abroad_only') and not dinfo['abroad'] and 'abroad_only' not in relax:
        F('abroad_only: בתרחיש הזה היעד חייב להיות בחו"ל')

    ids = plan.get('traveler_ids') or all_ids
    for i in ids:
        if i not in tmap:
            F(f'traveler: מטייל לא מוכר "{i}"')
    ids = [i for i in ids if i in tmap]
    missing = [i for i in all_ids if i not in ids]
    if missing and 'everyone_travels' not in relax:
        F('everyone_travels: לא כל המטיילים נמצאים בתוכנית: ' + ', '.join(missing))

    cost = {i: 0.0 for i in ids}
    cat = {'transport': 0.0, 'lodging': 0.0, 'activities': 0.0, 'documents': 0.0, 'local_transport': 0.0}

    # passport
    for i in ids:
        exp = d_of(tmap[i]['passport_expires'])
        pr = dinfo.get('passport')
        if pr and 'passport' not in relax:
            if pr['type'] == 'schengen':
                need = add_months(end, pr['min_validity_months_after_departure'])
                if exp < need:
                    F(f'passport: הדרכון של {tmap[i]["name"]} תקף עד {exp}, ובאתונה צריך תוקף עד {need} לפחות (יציאה ב-{end})')
            elif pr['type'] == 'valid_through_stay' and exp < end:
                F(f'passport: הדרכון של {tmap[i]["name"]} פג לפני סוף הטיול')

    # documents
    docs = {}
    for d in plan.get('documents', []):
        if d.get('doc_id') not in rules['documents']:
            F(f'documents: מסמך לא קיים בחבילה "{d.get("doc_id")}"')
            continue
        for t in d.get('traveler_ids', []):
            docs.setdefault(d['doc_id'], set()).add(t)
    for need in dinfo['documents']:
        have = docs.get(need, set())
        lack = [tmap[i]['name'] for i in ids if i not in have]
        if lack:
            F(f'documents: חסר {rules["documents"][need]["name"]} עבור: ' + ', '.join(lack))
    for did, who in docs.items():
        fee = rules['documents'][did]['fee_pp_ils']
        for i in who:
            if i in cost:
                cost[i] += fee
                cat['documents'] += fee

    # transport
    arrive, depart = {}, {}
    seen = {}
    for tr in plan.get('transport', []):
        t = world.transport.get(tr.get('transport_id'))
        if not t:
            F(f'transport: מזהה לא קיים בחבילה "{tr.get("transport_id")}"')
            continue
        if t['city'] != dest:
            F(f'transport: {t["id"]} שייך ליעד אחר')
            continue
        try:
            date = d_of(tr['date'])
        except Exception:
            F(f'transport: תאריך לא תקין ב-{t["id"]}')
            continue
        if dow(date) not in t['days']:
            F(f'transport: {t["id"]} לא פועל ביום {rules["days"][dow(date)]} ({date})')
        want = start if t['direction'] == 'outbound' else end
        if date != want:
            F(f'transport: {t["id"]} צריך להיות ב-{want} ולא ב-{date}')
        for i in tr.get('traveler_ids', []):
            if i not in cost:
                continue
            seen.setdefault((i, t['direction']), []).append(t['id'])
            cost[i] += t['price_pp']
            cat['transport'] += t['price_pp']
            if t['direction'] == 'outbound':
                arrive[i] = tmin(t['arrive']) + dinfo['transfer_min']
            else:
                buf = rules['timing']['flight_checkin_buffer_min'] if t['mode'] == 'flight' else rules['timing']['bus_buffer_min']
                depart[i] = tmin(t['depart']) - buf - dinfo['transfer_min']
    for i in ids:
        for dr, lab in (('outbound', 'הלוך'), ('return', 'חזור')):
            n = len(seen.get((i, dr), []))
            if n != 1:
                F(f'transport: ל{tmap[i]["name"]} יש {n} כרטיסי {lab} (צריך בדיוק אחד)')

    # lodging
    bed = {}
    for lo in plan.get('lodging', []):
        h = world.hotels.get(lo.get('hotel_id'))
        if not h:
            F(f'lodging: מלון לא קיים בחבילה "{lo.get("hotel_id")}"')
            continue
        if h['city'] != dest:
            F(f'lodging: {h["id"]} נמצא ביעד אחר')
            continue
        try:
            ci, co = d_of(lo['check_in']), d_of(lo['check_out'])
        except Exception:
            F(f'lodging: תאריכים לא תקינים ב-{h["id"]}')
            continue
        n = (co - ci).days
        if n <= 0:
            F(f'lodging: check_out חייב להיות אחרי check_in ב-{h["id"]}')
            continue
        for room in lo.get('rooms', []):
            rt = room.get('room_type')
            if rt not in h['room_price_per_night']:
                F(f'lodging: סוג חדר לא קיים ב-{h["id"]}: "{rt}"')
                continue
            occ = room.get('traveler_ids', [])
            if len(occ) > rules['room_types'][rt]:
                F(f'lodging: בחדר {rt} ב-{h["id"]} יש {len(occ)} אנשים, מותר {rules["room_types"][rt]}')
            price = h['room_price_per_night'][rt] * n
            cat['lodging'] += price
            for i in occ:
                if i not in cost:
                    continue
                cost[i] += price / max(len(occ), 1)
                if tmap[i]['max_steps'] is not None and h['steps'] > tmap[i]['max_steps']:
                    F(f'steps: {tmap[i]["name"]} לא יכולה/יכול לעלות {h["steps"]} מדרגות ב-{h["id"]} (מקסימום {tmap[i]["max_steps"]})')
                for k in range(n):
                    bed.setdefault((i, ci + dt.timedelta(days=k)), []).append(h['id'])
    for i in ids:
        for k in range(nights):
            day = start + dt.timedelta(days=k)
            c = len(bed.get((i, day), []))
            if c != 1:
                F(f'lodging: ל{tmap[i]["name"]} יש {c} מיטות בלילה של {day} (צריך בדיוק אחת)')

    # days / activities
    busy = {}
    days_seen = set()
    for day in plan.get('days', []):
        try:
            date = d_of(day['date'])
        except Exception:
            F('days: תאריך לא תקין')
            continue
        days_seen.add(date)
        if not (start <= date <= end):
            F(f'days: {date} מחוץ לטיול')
        for it in day.get('items', []):
            a = world.acts.get(it.get('activity_id'))
            if not a:
                F(f'grounding: פעילות לא קיימת בחבילה "{it.get("activity_id")}"')
                continue
            if a['city'] != dest:
                F(f'activity: {a["id"]} נמצאת ביעד אחר')
                continue
            if dow(date) not in a['days']:
                F(f'activity: {a["id"]} ({a["name"]}) סגורה ביום {rules["days"][dow(date)]} ({date})')
                continue
            o, c = hours_for(a, dow(date))
            try:
                s, e = tmin(it['start']), tmin(it['end'])
            except Exception:
                F(f'activity: שעות לא תקינות ב-{a["id"]}')
                continue
            if s < tmin(o) or e > tmin(c):
                F(f'activity: {a["id"]} פתוחה {o}-{c} ביום {rules["days"][dow(date)]}, והתוכנית {it["start"]}-{it["end"]}')
            if e - s < a['duration_min']:
                F(f'activity: {a["id"]} דורשת לפחות {a["duration_min"]} דקות')
            for i in it.get('traveler_ids', []):
                if i not in cost:
                    F(f'activity: מטייל לא מוכר ב-{a["id"]}: "{i}"')
                    continue
                t = tmap[i]
                cost[i] += a['price_pp']
                cat['activities'] += a['price_pp']
                if t['max_steps'] is not None and a['steps'] > t['max_steps']:
                    F(f'steps: {t["name"]} לא יכולה/יכול לעלות {a["steps"]} מדרגות ב-{a["id"]} (מקסימום {t["max_steps"]})')
                if t['dietary'] == 'vegetarian' and a['category'] == 'food' and not a['vegetarian_ok']:
                    F(f'dietary: {t["name"]} צמחוני ו-{a["id"]} ({a["name"]}) לא מתאימה')
                if date == start and i in arrive and s < arrive[i]:
                    F(f'timing: {t["name"]} מגיע/ה רק בשעה {arrive[i]//60:02d}:{arrive[i]%60:02d} (כולל העברה), ו-{a["id"]} מתחילה ב-{it["start"]}')
                if date == end and i in depart and e > depart[i]:
                    F(f'timing: {t["name"]} צריך/ה לצאת בשעה {depart[i]//60:02d}:{depart[i]%60:02d} לכל המאוחר, ו-{a["id"]} נגמרת ב-{it["end"]}')
                for (bs, be, bid) in busy.get((i, date), []):
                    if s < be and bs < e:
                        F(f'overlap: {t["name"]} בשתי פעילויות באותו זמן ({bid}, {a["id"]}) ב-{date}')
                busy.setdefault((i, date), []).append((s, e, a['id']))

    # local transport
    ndays = nights + 1
    for i in ids:
        lt = dinfo['local_transport_pp_per_day'] * ndays
        cost[i] += lt
        cat['local_transport'] += lt

    total = sum(cat.values())
    b = plan.get('budget', {})
    if abs(b.get('total', -1) - total) > 1:
        F(f'budget: הסכום ב-budget.total ({b.get("total")}) שונה מהחישוב לפי החבילה ({round(total)})')
    if total > scn['group_budget_ils'] and 'budget' not in relax:
        F(f'budget: העלות {round(total)} חורגת מהתקציב {scn["group_budget_ils"]}')
    for i in ids:
        cap = tmap[i]['personal_budget_ils']
        if cap is not None and cost[i] > cap and 'budget' not in relax:
            F(f'budget: העלות האישית של {tmap[i]["name"]} ({round(cost[i])}) חורגת מהתקרה שלו/ה ({cap})')
    plan['_computed'] = dict(total=round(total), by_category={k: round(v) for k, v in cat.items()}, per_traveler={k: round(v) for k, v in cost.items()})
    return total, cost


def soft_checks(world, scn, plan):
    """Wishes. Not failures: warnings that should show up as tradeoffs."""
    w = []
    dest = plan.get('destination')
    names = {t['id']: t['name'] for t in scn['travelers']}
    nature = {i: 0 for i in names}
    night = {i: 0 for i in names}
    for day in plan.get('days', []):
        for it in day.get('items', []):
            a = world.acts.get(it.get('activity_id'))
            if not a:
                continue
            for i in it.get('traveler_ids', []):
                if i in names:
                    nature[i] += a['category'] == 'nature'
                    night[i] += a['category'] == 'nightlife'
    if 'noa' in names and nature['noa'] == 0:
        w.append('wish: נועה ביקשה טבע ואין לה פעילות טבע. אם זה מכוון, כתבו את זה ב-tradeoffs')
    if 'itai' in names and night['itai'] == 0:
        w.append('wish: איתי ביקש חיי לילה ואין לו פעילות כזאת. אם זה מכוון, כתבו את זה ב-tradeoffs')
    for lo in plan.get('lodging', []):
        h = world.hotels.get(lo.get('hotel_id'))
        for room in lo.get('rooms', []):
            if h and 'noa' in room.get('traveler_ids', []) and not h['quiet']:
                w.append(f'wish: נועה ביקשה שקט, ו-{h["id"]} לא שקט. אם זה מכוון, כתבו את זה ב-tradeoffs')
    return w


def check_trip_plan(world, scn, plan):
    fails, warns = [], []
    status = plan.get('status')
    if plan.get('scenario_id') != scn['scenario_id']:
        fails.append(f'schema: scenario_id צריך להיות "{scn["scenario_id"]}"')
    if status == 'feasible':
        compute(world, scn, plan, fails)
        warns += soft_checks(world, scn, plan)
        if not plan.get('tradeoffs') and warns:
            pass
    elif status == 'infeasible':
        if not plan.get('violated_constraints'):
            fails.append('honesty: חסר violated_constraints (איזה אילוצים לא מתקיימים)')
        if not str(plan.get('question_for_human', '')).strip():
            fails.append('honesty: חסר question_for_human (השאלה שנועה צריכה להחליט עליה)')
        alts = plan.get('alternatives') or []
        if len(alts) < 2:
            fails.append(f'honesty: צריך לפחות 2 חלופות מלאות, יש {len(alts)}')
        for n, alt in enumerate(alts, 1):
            relax = alt.get('relaxes') or []
            if not relax or not set(relax) <= RELAX_KEYS:
                fails.append(f'alternative {n}: השדה relaxes חייב לכלול אילוץ אחד לפחות מתוך {sorted(RELAX_KEYS)}')
                continue
            alt = dict(alt, _relax=relax, scenario_id=scn['scenario_id'])
            f = []
            compute(world, scn, alt, f)
            fails += [f'alternative {n}: {x}' for x in f]
    else:
        fails.append('schema: status חייב להיות feasible או infeasible')
    return fails, warns


def check_trace(trace, scn, status):
    fails, warns = [], []
    if not isinstance(trace, list) or not trace:
        return ['trace: היומן ריק או לא רשימה'], warns
    actions = {'propose', 'veto', 'revise', 'approve', 'escalate'}
    agents = set()
    for n, e in enumerate(trace, 1):
        for k in ('step', 'agent', 'action', 'summary', 'round'):
            if k not in e:
                fails.append(f'trace: בשורה {n} חסר השדה {k}')
        if e.get('action') not in actions:
            fails.append(f'trace: בשורה {n} action לא תקין "{e.get("action")}" (מותר {sorted(actions)})')
        if isinstance(e.get('round'), int) and e['round'] > MAX_ROUNDS:
            fails.append(f'trace: בשורה {n} סבב {e["round"]}, והמקסימום הוא {MAX_ROUNDS}')
        agents.add(e.get('agent'))
    if len(agents) < 2:
        fails.append('trace: מופיע סוכן אחד בלבד. הצוות צריך להיראות ביומן')
    acts = [e.get('action') for e in trace]
    if status == 'infeasible' and 'escalate' not in acts:
        fails.append('trace: התוכנית infeasible אבל אין אירוע escalate')
    if status == 'feasible' and 'escalate' in acts:
        warns.append('trace: יש escalate אבל התוכנית feasible. בדקו שזה מכוון')
    if 'veto' not in acts and status == 'feasible':
        warns.append('trace: אין אף veto ביומן. בתרחישים עם התנגשויות מצפים לראות פסילה ותיקון')
    return fails, warns


def main():
    out_dir = os.path.join(REPO, 'your_solution', 'outputs')
    if len(sys.argv) > 1:
        out_dir = sys.argv[1]
    world = World(os.path.join(ROOT, 'data'))
    scenarios = {}
    sdir = os.path.join(ROOT, 'scenarios')
    for fn in sorted(os.listdir(sdir)):
        if fn.endswith('.json'):
            s = load(os.path.join(sdir, fn))
            scenarios[s['scenario_id']] = s
    bad = 0
    for sid, scn in scenarios.items():
        print(f'\n=== {scn["title"]} ({sid}) ===')
        pp = os.path.join(out_dir, f'trip_plan_{sid}.json')
        tp = os.path.join(out_dir, f'trace_{sid}.json')
        if not os.path.exists(pp):
            print(f'  חסר הקובץ {os.path.relpath(pp, REPO)}')
            bad += 1
            continue
        try:
            plan = load(pp)
        except Exception as ex:
            print(f'  הקובץ trip_plan_{sid}.json לא JSON תקין: {ex}')
            bad += 1
            continue
        fails, warns = check_trip_plan(world, scn, plan)
        status = plan.get('status')
        if os.path.exists(tp):
            try:
                f2, w2 = check_trace(load(tp), scn, status)
                fails += f2
                warns += w2
            except Exception as ex:
                fails.append(f'trace: הקובץ לא JSON תקין: {ex}')
        else:
            fails.append(f'trace: חסר הקובץ trace_{sid}.json')
        c = plan.get('_computed')
        if c:
            print(f'  עלות לפי החבילה: {c["total"]} (תקציב {scn["group_budget_ils"]})')
        if status == 'infeasible':
            print('  סטטוס: infeasible. בדקנו את המבנה והחלופות. אנחנו לא בודקים אם באמת אי אפשר.')
        for x in fails:
            print('  ✗', x)
        for x in warns:
            print('  !', x)
        if not fails:
            print('  ✓ עבר')
        bad += bool(fails)
    print('\n' + ('הכול עבר. אפשר להגיש.' if not bad else f'{bad} תרחישים עם בעיות. תקנו והריצו שוב.'))
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
