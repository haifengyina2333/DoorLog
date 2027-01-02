import calendar
import math
from datetime import datetime, timedelta

VALID_MARKS = ('请假', '外勤', '出差', '调休', '公休')


def setup(db):
    with db:
        for table in ('events', 'arrivals'):
            columns = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
            if 'kind' not in columns:
                db.execute(f"ALTER TABLE {table} ADD COLUMN kind TEXT DEFAULT 'in'")
        db.execute('CREATE INDEX IF NOT EXISTS by_day ON events(stamp)')
        db.execute('CREATE INDEX IF NOT EXISTS by_person ON events(name, stamp)')
        db.execute('''CREATE TABLE IF NOT EXISTS sightings(
            person, day TEXT, stamp TEXT, PRIMARY KEY(person,day))''')
        db.execute('CREATE TABLE IF NOT EXISTS preferences(key TEXT PRIMARY KEY, value)')
        db.execute('''CREATE TABLE IF NOT EXISTS schedules(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            work_start TEXT NOT NULL DEFAULT '09:30',
            work_end TEXT NOT NULL DEFAULT '18:30',
            lunch_start TEXT NOT NULL DEFAULT '12:00',
            lunch_end TEXT NOT NULL DEFAULT '13:30',
            grace_minutes INTEGER NOT NULL DEFAULT 5,
            workdays TEXT NOT NULL DEFAULT '1,2,3,4,5',
            long_away_minutes INTEGER NOT NULL DEFAULT 30,
            flexible INTEGER NOT NULL DEFAULT 0,
            is_default INTEGER NOT NULL DEFAULT 0
        )''')
        db.execute('''CREATE TABLE IF NOT EXISTS person_schedule(
            name TEXT PRIMARY KEY,
            schedule_id INTEGER REFERENCES schedules(id) ON DELETE SET NULL
        )''')
        db.execute('''CREATE TABLE IF NOT EXISTS day_marks(
            name TEXT NOT NULL,
            day TEXT NOT NULL,
            status TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(name, day)
        )''')
        db.execute('''CREATE TABLE IF NOT EXISTS calendar_days(
            day TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT ''
        )''')


def ensure_default_schedule(db):
    with db:
        if not db.execute('SELECT 1 FROM schedules').fetchone():
            db.execute('''INSERT INTO schedules(
                name, work_start, work_end, lunch_start, lunch_end,
                grace_minutes, workdays, long_away_minutes, flexible, is_default)
                VALUES('默认班次','09:30','18:30','12:00','13:30',5,'1,2,3,4,5',30,0,1)''')


def _parse_hhmm(value):
    if not value:
        return None
    parts = str(value).strip().split(':')
    if len(parts) != 2:
        raise ValueError('时间格式应为 HH:MM')
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError('时间超出范围')
    return hour * 60 + minute


def _normalize_workdays(value):
    days = []
    for part in str(value).split(','):
        part = part.strip()
        if not part:
            continue
        d = int(part)
        if not 1 <= d <= 7:
            raise ValueError('工作日应为 1-7')
        if d not in days:
            days.append(d)
    days.sort()
    return ','.join(str(d) for d in days)


def list_schedules(db):
    cols = ('id', 'name', 'work_start', 'work_end', 'lunch_start', 'lunch_end',
            'grace_minutes', 'workdays', 'long_away_minutes', 'flexible', 'is_default')
    rows = db.execute(f"SELECT {','.join(cols)} FROM schedules ORDER BY is_default DESC, id ASC").fetchall()
    return [dict(zip(cols, row)) for row in rows]


def save_schedule(db, payload):
    sid = payload.get('id')
    name = str(payload.get('name', '')).strip()
    if not name or len(name) > 24:
        raise ValueError('班次名称需为 1-24 个字符')
    flexible = 1 if payload.get('flexible') else 0
    work_start = str(payload.get('work_start', '09:30')).strip()
    work_end = str(payload.get('work_end', '18:30')).strip()
    lunch_start = str(payload.get('lunch_start', '')).strip()
    lunch_end = str(payload.get('lunch_end', '')).strip()
    ws = _parse_hhmm(work_start)
    we = _parse_hhmm(work_end)
    if not flexible and we <= ws:
        raise ValueError('下班时间必须晚于上班时间')
    if lunch_start or lunch_end:
        ls = _parse_hhmm(lunch_start)
        le = _parse_hhmm(lunch_end)
        if ls is None or le is None or le <= ls:
            raise ValueError('午休结束时间必须晚于开始时间')
    grace = int(payload.get('grace_minutes', 5))
    long_away = int(payload.get('long_away_minutes', 30))
    if not 0 <= grace <= 180 or not 1 <= long_away <= 1440:
        raise ValueError('宽限时间或长离阈值超出范围')
    workdays = _normalize_workdays(payload.get('workdays', '1,2,3,4,5'))
    is_default = 1 if payload.get('is_default') else 0
    with db:
        if is_default:
            db.execute('UPDATE schedules SET is_default=0')
        if sid is not None:
            cur = db.execute('''UPDATE schedules SET name=?,work_start=?,work_end=?,
                lunch_start=?,lunch_end=?,grace_minutes=?,workdays=?,long_away_minutes=?,
                flexible=?,is_default=? WHERE id=?''',
                (name, work_start, work_end, lunch_start, lunch_end,
                 grace, workdays, long_away, flexible, is_default, int(sid)))
            if cur.rowcount == 0:
                raise ValueError('班次不存在')
            result_id = int(sid)
        else:
            if not db.execute('SELECT 1 FROM schedules').fetchone():
                is_default = 1
            result_id = db.execute('''INSERT INTO schedules(
                name,work_start,work_end,lunch_start,lunch_end,
                grace_minutes,workdays,long_away_minutes,flexible,is_default)
                VALUES(?,?,?,?,?,?,?,?,?,?)''',
                (name, work_start, work_end, lunch_start, lunch_end,
                 grace, workdays, long_away, flexible, is_default)).lastrowid
    return result_id


def delete_schedule(db, sid):
    with db:
        row = db.execute('SELECT is_default FROM schedules WHERE id=?', (int(sid),)).fetchone()
        if not row:
            raise ValueError('班次不存在')
        db.execute('DELETE FROM person_schedule WHERE schedule_id=?', (int(sid),))
        db.execute('DELETE FROM schedules WHERE id=?', (int(sid),))
        if row[0]:
            nxt = db.execute('SELECT id FROM schedules ORDER BY id ASC LIMIT 1').fetchone()
            if nxt:
                db.execute('UPDATE schedules SET is_default=1 WHERE id=?', (nxt[0],))


def assign_schedule(db, name, schedule_id):
    with db:
        if schedule_id in (None, '', 0):
            db.execute('DELETE FROM person_schedule WHERE name=?', (name,))
            return
        sid = int(schedule_id)
        if not db.execute('SELECT 1 FROM schedules WHERE id=?', (sid,)).fetchone():
            raise ValueError('所选班次不存在')
        db.execute('INSERT OR REPLACE INTO person_schedule(name, schedule_id) VALUES(?,?)', (name, sid))


def person_schedules(db):
    return dict(db.execute('SELECT name, schedule_id FROM person_schedule').fetchall())


def set_mark(db, name, day, status, note=''):
    datetime.strptime(day, '%Y-%m-%d')
    status = str(status or '').strip()
    note = str(note or '').strip()[:80]
    with db:
        if not status:
            db.execute('DELETE FROM day_marks WHERE name=? AND day=?', (name, day))
            return
        if status not in VALID_MARKS:
            raise ValueError('不支持的考勤标记')
        db.execute('INSERT OR REPLACE INTO day_marks(name,day,status,note) VALUES(?,?,?,?)',
                   (name, day, status, note))


def list_calendar(db):
    return [dict(day=d, kind=k, note=n) for d, k, n in
            db.execute('SELECT day,kind,note FROM calendar_days ORDER BY day DESC')]


def set_calendar_day(db, day, kind, note=''):
    datetime.strptime(day, '%Y-%m-%d')
    if kind not in ('holiday', 'workday'):
        raise ValueError('类型须为 holiday 或 workday')
    note = str(note or '').strip()[:40]
    with db:
        db.execute('INSERT OR REPLACE INTO calendar_days(day,kind,note) VALUES(?,?,?)',
                   (day, kind, note))


def delete_calendar_day(db, day):
    with db:
        db.execute('DELETE FROM calendar_days WHERE day=?', (day,))


def add_event(db, name, stamp, kind):
    if kind not in ('in', 'out'):
        raise ValueError('方向必须为 in 或 out')
    datetime.fromisoformat(stamp)
    with db:
        return db.execute('INSERT INTO events(name,stamp,score,kind) VALUES(?,?,NULL,?)',
                          (name, stamp, kind)).lastrowid


def edit_event(db, eid, name, stamp, kind):
    if kind not in ('in', 'out'):
        raise ValueError('方向必须为 in 或 out')
    datetime.fromisoformat(stamp)
    with db:
        cur = db.execute('UPDATE events SET name=?, stamp=?, kind=?, score=NULL WHERE rowid=?',
                         (name, stamp, kind, int(eid)))
        if cur.rowcount == 0:
            raise ValueError('记录不存在')


def delete_event(db, eid):
    with db:
        cur = db.execute('DELETE FROM events WHERE rowid=?', (int(eid),))
        if cur.rowcount == 0:
            raise ValueError('记录不存在')


def _overlap_seconds(a1, a2, b1, b2):
    if b1 is None or b2 is None or a2 <= a1:
        return 0
    return max(0, int((min(a2, b2) - max(a1, b1)).total_seconds()))


def _resolve_schedules(db):
    scheds = {s['id']: s for s in list_schedules(db)}
    default = next((s for s in scheds.values() if s['is_default']), None)
    if default is None and scheds:
        default = next(iter(scheds.values()))
    assigned = person_schedules(db)
    return scheds, default, assigned


def _evaluate_person(item, start, end_dt, now, minutes, schedule, mark, cal_kind=None):
    lunch_a = lunch_b = None
    long_limit = minutes
    if schedule:
        item['schedule'] = schedule['name']
        item['schedule_id'] = schedule['id']
        long_limit = schedule['long_away_minutes'] or minutes
        if schedule['lunch_start'] and schedule['lunch_end']:
            lunch_a = start + timedelta(minutes=_parse_hhmm(schedule['lunch_start']))
            lunch_b = start + timedelta(minutes=_parse_hhmm(schedule['lunch_end']))
    else:
        item['schedule'] = None
        item['schedule_id'] = None

    # Trips and away minutes
    away_sec_total = 0
    for trip in item['trips']:
        left_dt = datetime.fromisoformat(trip['left'])
        until = datetime.fromisoformat(trip['back']) if trip['back'] else min(now, end_dt)
        raw_sec = max(0, int((until - left_dt).total_seconds()))
        lunch_sec = _overlap_seconds(left_dt, until, lunch_a, lunch_b)
        eff_sec = max(0, raw_sec - lunch_sec)
        trip['raw_minutes'] = raw_sec // 60
        trip['lunch_exempt'] = lunch_sec > 0
        trip['minutes'] = eff_sec // 60
        trip['long'] = eff_sec >= long_limit * 60
        away_sec_total += eff_sec
    item['away_minutes'] = away_sec_total // 60

    # Work minutes: do NOT inflate an unclosed 'in' past midnight on past days.
    day_ended = now >= end_dt
    work_sec = 0
    in_dt = None
    last_out = None
    for stamp, kind in item['log']:
        dt = datetime.fromisoformat(stamp)
        if kind == 'in':
            if in_dt is None:
                in_dt = dt
        else:
            last_out = stamp
            if in_dt is not None:
                span = max(0, int((dt - in_dt).total_seconds()))
                work_sec += max(0, span - _overlap_seconds(in_dt, dt, lunch_a, lunch_b))
                in_dt = None
    missing_out = False
    if in_dt is not None:
        if day_ended:
            missing_out = True
        else:
            tail = min(now, end_dt)
            if tail > in_dt:
                span = int((tail - in_dt).total_seconds())
                work_sec += max(0, span - _overlap_seconds(in_dt, tail, lunch_a, lunch_b))
    item['work_minutes'] = work_sec // 60
    item['last_out'] = last_out
    item['missing_out'] = missing_out
    item['mark'] = mark
    item['late_minutes'] = 0
    item['early_minutes'] = 0

    if mark:
        item['verdict'] = mark['status']
        return
    if not schedule:
        item['verdict'] = '缺下班卡' if missing_out else ('在岗' if item['first'] else '未到')
        return
    if schedule['flexible']:
        item['verdict'] = '缺下班卡' if missing_out else ('弹性' if item['first'] else '未到')
        return

    if cal_kind == 'holiday':
        is_workday = False
    elif cal_kind == 'workday':
        is_workday = True
    else:
        workdays = {int(x) for x in schedule['workdays'].split(',') if x.strip()}
        is_workday = start.isoweekday() in workdays

    if not is_workday:
        item['verdict'] = '加班' if item['first'] else ('节假日' if cal_kind == 'holiday' else '休息日')
        return

    ws_dt = start + timedelta(minutes=_parse_hhmm(schedule['work_start']))
    we_dt = start + timedelta(minutes=_parse_hhmm(schedule['work_end']))
    grace = schedule['grace_minutes'] or 0

    if not item['first']:
        item['verdict'] = '缺卡' if now >= we_dt else '未到'
        return

    first_dt = datetime.fromisoformat(item['first'])
    late_sec = (first_dt - (ws_dt + timedelta(minutes=grace))).total_seconds()
    if late_sec > 0:
        item['late_minutes'] = int(math.ceil(late_sec / 60))

    last_kind = item['log'][-1][1] if item['log'] else None
    if now >= we_dt and last_kind == 'out' and last_out:
        early_sec = (we_dt - datetime.fromisoformat(last_out)).total_seconds()
        if early_sec > 0:
            item['early_minutes'] = int(math.ceil(early_sec / 60))

    if missing_out:
        item['verdict'] = '迟到+缺卡' if item['late_minutes'] else '缺下班卡'
    elif item['late_minutes'] and item['early_minutes']:
        item['verdict'] = '迟到+早退'
    elif item['late_minutes']:
        item['verdict'] = '迟到'
    elif item['early_minutes']:
        item['verdict'] = '早退'
    elif now < we_dt and last_kind == 'in':
        item['verdict'] = '在岗中'
    else:
        item['verdict'] = '正常'


def report(db, day, minutes, now, include_absent=False):
    start = datetime.strptime(day, '%Y-%m-%d')
    end_dt = start + timedelta(days=1)
    end = end_dt.isoformat(' ')
    records = {}

    def person(name):
        return records.setdefault(name, dict(
            name=name, seen=None, first=None, trips=[], log=[], events=[]))

    if include_absent and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='faces'").fetchone():
        for (name,) in db.execute('SELECT name FROM faces ORDER BY name'):
            person(name)

    marks = {name: dict(status=st, note=note) for name, st, note in
             db.execute('SELECT name,status,note FROM day_marks WHERE day=?', (day,))}
    for name in marks:
        person(name)

    for name, stamp in db.execute(
            "SELECT person,stamp FROM sightings WHERE day=? AND typeof(person)='text'", (day,)):
        person(name)['seen'] = stamp

    rows = db.execute('''SELECT rowid,name,stamp,score,kind FROM events
                         WHERE stamp>=? AND stamp<?
                         ORDER BY stamp,rowid''', (day, end))
    for eid, name, stamp, score, kind in rows:
        item = person(name)
        item['log'].append([stamp, kind])
        item['events'].append(dict(id=eid, stamp=stamp, kind=kind, manual=score is None))
        trips = item['trips']
        open_trip = trips and trips[-1]['back'] is None
        if kind == 'in':
            if not item['first']:
                item['first'] = stamp
            if open_trip:
                trips[-1]['back'] = stamp
        elif not open_trip:
            trips.append(dict(left=stamp, back=None))
        else:
            trips[-1]['uncertain'] = True

    scheds, default, assigned = _resolve_schedules(db)
    cal_row = db.execute('SELECT kind FROM calendar_days WHERE day=?', (day,)).fetchone()
    cal_kind = cal_row[0] if cal_row else None
    for item in records.values():
        for trip in item['trips']:
            if not trip['back']:
                following = db.execute('''SELECT stamp,kind FROM events WHERE name=? AND stamp>=?
                    ORDER BY stamp,rowid LIMIT 1''', (item['name'], end)).fetchone()
                if following and following[1] == 'in':
                    trip['back'] = following[0]
                elif following:
                    trip['uncertain'] = True
        sched = scheds.get(assigned.get(item['name'])) or default
        _evaluate_person(item, start, end_dt, now, minutes, sched, marks.get(item['name']), cal_kind)

    return sorted(records.values(), key=lambda item: (item['first'] is None, item['first'] or 'z', item['name']))


def monthly_report(db, month, minutes, now):
    start = datetime.strptime(month + '-01', '%Y-%m-%d')
    days_in_month = calendar.monthrange(start.year, start.month)[1]
    last_day = min(days_in_month, now.day if (now.year == start.year and now.month == start.month) else (
        0 if datetime(start.year, start.month, 1) > now else days_in_month))
    scheds, default, assigned = _resolve_schedules(db)
    cal_map = dict(db.execute('SELECT day, kind FROM calendar_days WHERE day LIKE ?', (month + '-%',)))
    summary = {}

    def bucket(name):
        if name not in summary:
            sched = scheds.get(assigned.get(name)) or default
            summary[name] = dict(
                name=name,
                schedule=sched['name'] if sched else '未设置',
                workdays=0,
                present_days=0,
                late_days=0,
                late_minutes=0,
                early_days=0,
                early_minutes=0,
                missing_days=0,
                leave_days=0,
                field_days=0,
                overtime_days=0,
                long_away_count=0,
                work_minutes=0,
            )
        return summary[name]

    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='faces'").fetchone():
        for (name,) in db.execute('SELECT name FROM faces ORDER BY name'):
            bucket(name)

    for d in range(1, last_day + 1):
        day = f'{start.year:04d}-{start.month:02d}-{d:02d}'
        day_dt = datetime(start.year, start.month, d)
        rows = report(db, day, minutes, now, include_absent=True)
        for r in rows:
            b = bucket(r['name'])
            sched = scheds.get(assigned.get(r['name'])) or default
            cal_kind = cal_map.get(day)
            if cal_kind == 'holiday':
                is_workday = False
            elif cal_kind == 'workday':
                is_workday = True
            elif sched and not sched['flexible']:
                wds = {int(x) for x in sched['workdays'].split(',') if x.strip()}
                is_workday = day_dt.isoweekday() in wds
            else:
                is_workday = True
            if is_workday:
                b['workdays'] += 1
            if r['first']:
                b['present_days'] += 1
                if not is_workday:
                    b['overtime_days'] += 1
            if r['late_minutes'] > 0:
                b['late_days'] += 1
                b['late_minutes'] += r['late_minutes']
            if r['early_minutes'] > 0:
                b['early_days'] += 1
                b['early_minutes'] += r['early_minutes']
            if r['verdict'] in ('缺卡', '缺下班卡', '迟到+缺卡'):
                b['missing_days'] += 1
            if r['mark']:
                if r['mark']['status'] in ('请假', '调休'):
                    b['leave_days'] += 1
                elif r['mark']['status'] in ('外勤', '出差'):
                    b['field_days'] += 1
            b['long_away_count'] += sum(1 for t in r['trips'] if t.get('long'))
            b['work_minutes'] += r['work_minutes']

    result = []
    for b in sorted(summary.values(), key=lambda x: x['name']):
        b['work_hours'] = round(b['work_minutes'] / 60, 1)
        result.append(b)
    return result
