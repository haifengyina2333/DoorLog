from datetime import datetime, timedelta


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


def report(db, day, minutes, now):
    start = datetime.strptime(day, '%Y-%m-%d')
    end = (start + timedelta(days=1)).isoformat(' ')
    records = {}

    def person(name):
        return records.setdefault(name, dict(name=name, seen=None, first=None, trips=[], log=[]))

    for name, stamp in db.execute('SELECT person,stamp FROM sightings WHERE day=? AND typeof(person)=\'text\'', (day,)):
        person(name)['seen'] = stamp
    rows = db.execute('''SELECT name,stamp,kind FROM events WHERE stamp>=? AND stamp<?
                         ORDER BY stamp,rowid''', (day, end))
    for name, stamp, kind in rows:
        item = person(name)
        item['log'].append([stamp,kind])
        trips = item['trips']
        open_trip = trips and trips[-1]['back'] is None
        if kind == 'in':
            if not item['first']:
                item['first'] = stamp
            if open_trip:
                trips[-1]['back'] = stamp
        elif not open_trip:
            trips.append(dict(left=stamp,back=None))
        else:
            trips[-1]['uncertain'] = True

    for item in records.values():
        for trip in item['trips']:
            if not trip['back']:
                # Only bridge midnight when the next observed crossing is inward.
                following = db.execute('''SELECT stamp,kind FROM events WHERE name=? AND stamp>=?
                    ORDER BY stamp,rowid LIMIT 1''',(item['name'],end)).fetchone()
                if following and following[1]=='in':
                    trip['back'] = following[0]
                elif following:
                    trip['uncertain'] = True
            until = datetime.fromisoformat(trip['back']) if trip['back'] else min(now, start+timedelta(days=1))
            seconds = max(0,int((until-datetime.fromisoformat(trip['left'])).total_seconds()))
            trip['minutes'] = seconds//60
            trip['long'] = seconds >= minutes*60
    return sorted(records.values(),key=lambda item:item['first'] or 'z')
