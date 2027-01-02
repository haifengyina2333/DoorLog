import attendance
import reid


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS pending(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vec BLOB, photo BLOB, first_seen TEXT, samples INTEGER, quality REAL
        );
        CREATE TABLE IF NOT EXISTS arrivals(id INTEGER, stamp TEXT);
        CREATE TABLE IF NOT EXISTS face_samples(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            vec BLOB NOT NULL,
            source TEXT DEFAULT 'manual',
            created_at TEXT
        );
        CREATE INDEX IF NOT EXISTS face_samples_name ON face_samples(name);
    """)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='faces'").fetchone():
        db.execute("""INSERT INTO face_samples(name, vec, source)
            SELECT f.name, f.vec, 'manual' FROM faces f
            WHERE f.vec IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM face_samples s WHERE s.name = f.name)""")
    attendance.setup(db)
    reid.setup(db)


def add_sample(db, name, vec_bytes, source='manual', stamp=None, limit=5):
    count = db.execute('SELECT COUNT(*) FROM face_samples WHERE name=?', (name,)).fetchone()[0]
    if count >= limit:
        return False
    db.execute('INSERT INTO face_samples(name, vec, source, created_at) VALUES(?,?,?,?)',
               (name, vec_bytes, source, stamp))
    return True


def label(db, person_id, name):
    with db:
        row = db.execute('SELECT vec, first_seen FROM pending WHERE id=? AND samples>=3', (person_id,)).fetchone()
        if not row:
            raise ValueError('该抓拍已处理，请刷新')
        if db.execute('SELECT 1 FROM faces WHERE name=?', (name,)).fetchone():
            raise ValueError('姓名已存在，请使用不同姓名')
        db.execute('INSERT INTO faces VALUES(?,?)', (name, row[0]))
        if row[0] is not None:
            db.execute('INSERT INTO face_samples(name, vec, source, created_at) VALUES(?,?,?,?)',
                       (name, row[0], 'tag', row[1]))
        db.execute('INSERT INTO events(name,stamp,score,kind) SELECT ?,stamp,NULL,kind FROM arrivals WHERE id=?', (name, person_id))
        db.execute('''INSERT INTO sightings SELECT ?,day,stamp FROM sightings WHERE person=?
                      ON CONFLICT(person,day) DO UPDATE SET stamp=min(stamp,excluded.stamp)''',(name,person_id))
        db.execute('UPDATE outfits SET person=? WHERE person=?',(name,person_id))
        discard(db, person_id)


def discard(db, person_id):
    db.execute('DELETE FROM outfits WHERE person=?',(person_id,))
    db.execute('DELETE FROM sightings WHERE person=?',(person_id,))
    db.execute('DELETE FROM pending WHERE id=?', (person_id,))
    db.execute('DELETE FROM arrivals WHERE id=?', (person_id,))


def match(scores, threshold):
    ranked = sorted(scores, reverse=True)
    if not ranked or ranked[0][0] < threshold:
        return None
    if len(ranked)>1 and ranked[0][0]-ranked[1][0]<0.06:
        return None
    return ranked[0][1]
