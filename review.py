def setup(db):
    db.execute('''CREATE TABLE IF NOT EXISTS reviews(
        id INTEGER PRIMARY KEY AUTOINCREMENT, stamp TEXT, kind TEXT, photo BLOB)''')


    columns = {r[1] for r in db.execute('PRAGMA table_info(reviews)')}
    for column,kind in [('suggestion','TEXT'),('similarity','REAL'),('sample','INTEGER')]:
        if column not in columns:
            db.execute(f'ALTER TABLE reviews ADD COLUMN {column} {kind}')


def listing(db):
    return db.execute('''SELECT r.id,r.stamp,r.kind,r.suggestion,r.similarity,coalesce(o.id,(SELECT max(id) FROM outfits WHERE person=r.suggestion AND substr(stamp,1,10)=substr(r.stamp,1,10))),
          (SELECT min(e.stamp) FROM events e WHERE e.name=r.suggestion AND e.kind='in'
           AND e.score IS NOT NULL AND e.stamp>r.stamp AND substr(e.stamp,1,10)=substr(r.stamp,1,10))
        FROM reviews r LEFT JOIN outfits o ON o.id=r.sample ORDER BY r.id DESC''').fetchall()


def queue(db, stamp, kind, photo, suggestion=None):
    db.execute('''INSERT INTO reviews(stamp,kind,photo,suggestion,similarity,sample)
                  VALUES(?,?,?,?,?,?)''',(stamp,kind,photo,*(suggestion or (None,None,None))))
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
