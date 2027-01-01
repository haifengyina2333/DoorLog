def setup(db):
    db.execute('''CREATE TABLE IF NOT EXISTS reviews(
        id INTEGER PRIMARY KEY AUTOINCREMENT, stamp TEXT, kind TEXT, photo BLOB)''')


def queue(db, stamp, kind, photo):
    db.execute('INSERT INTO reviews(stamp,kind,photo) VALUES(?,?,?)',(stamp,kind,photo))
    db.execute('DELETE FROM reviews WHERE id NOT IN (SELECT id FROM reviews ORDER BY id DESC LIMIT 200)')


def resolve(db, rid, name):
    with db:
        row = db.execute('SELECT stamp,kind FROM reviews WHERE id=?',(rid,)).fetchone()
        if not row:
            raise ValueError('该记录已处理')
        if name is not None:
            if not db.execute('SELECT 1 FROM faces WHERE name=?',(name,)).fetchone():
                raise ValueError('请先选择已建档人员')
            db.execute('INSERT INTO events(name,stamp,score,kind) VALUES(?,?,NULL,?)',(name,*row))
        db.execute('DELETE FROM reviews WHERE id=?',(rid,))
