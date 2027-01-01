import sqlite3
import unittest
import candidates
import attendance
from datetime import datetime
from crossing import Crossing


class DoorTest(unittest.TestCase):
    def test_crossing(self):
        for path, expected in [('---+++',['in']),('+++---',['out']),('------',[]),('++++++',[]),('--+-+',[]),('--++--++',['in','out','in'])]:
            gate = Crossing()
            hits = [gate.update(1,1 if ch=='+' else -1,i*.2) for i,ch in enumerate(path)]
            self.assertEqual([x for x in hits if x],expected,path)

    def test_matching(self):
        self.assertIsNone(candidates.match([(.6,1),(.58,2)],.53))
        self.assertIsNone(candidates.match([(.5,1)],.53))
        self.assertEqual(candidates.match([(.7,1),(.59,2)],.53),1)

    def test_tag(self):
        db = sqlite3.connect(':memory:')
        db.executescript('CREATE TABLE faces(name TEXT PRIMARY KEY, vec BLOB); CREATE TABLE events(name, stamp, score);')
        candidates.setup(db)
        with db:
            db.execute("INSERT INTO pending(id,samples,vec) VALUES(1,3,X'01'),(2,3,X'02')")
            db.execute("INSERT INTO arrivals(id,stamp) VALUES(1,'09:01'),(2,'09:02'),(1,'09:03')")
        candidates.label(db,1,'甲')
        with self.assertRaises(ValueError):
            candidates.label(db,1,'乙')
        with self.assertRaises(ValueError):
            candidates.label(db,2,'甲')
        self.assertEqual(db.execute('SELECT * FROM faces').fetchall(),[('甲',bytes([1]))])
        self.assertEqual(db.execute('SELECT name,stamp,score FROM events').fetchall(),[('甲','09:01',None),('甲','09:03',None)])
        self.assertEqual(db.execute('SELECT id,stamp FROM arrivals').fetchall(),[(2,'09:02')])
        db.close()

    def test_gap(self):
        gate = Crossing()
        for now,distance in [(0,-1),(.1,-1),(3,1),(3.1,1)]:
            self.assertIsNone(gate.update('甲',distance,now))

    def test_day(self):
        db = sqlite3.connect(':memory:')
        db.executescript("""
            CREATE TABLE events(name, stamp, score);
            INSERT INTO events VALUES('甲','2027-01-01 09:55:00',.8);
        """)
        candidates.setup(db)
        candidates.setup(db)
        db.execute("INSERT INTO sightings VALUES('乙','2027-01-01','2027-01-01 10:02:00')")
        for hour,kind in [('11:00','out'),('11:05','in'),('12:00','out'),('12:30','in'),('18:00','out')]:
            db.execute("INSERT INTO events VALUES('甲',?,.7,?)",('2027-01-01 '+hour+':00',kind))
        now = datetime(2027,1,1,18,29)
        a,b = attendance.report(db,'2027-01-01',30,now)
        self.assertEqual(a['first'],'2027-01-01 09:55:00')
        self.assertEqual([t['long'] for t in a['trips']],[False,True,False])
        self.assertIsNone(b['first'])
        self.assertIsNone(a['trips'][-1]['back'])
        db.execute("INSERT INTO events VALUES('甲','2027-01-02 00:01:00',.7,'in')")
        a,b = attendance.report(db,'2027-01-01',30,datetime(2027,1,2,1))
        self.assertEqual(a['trips'][-1]['minutes'],361)
        db.close()

    def test_retroactive(self):
        db = sqlite3.connect(':memory:')
        db.executescript('CREATE TABLE faces(name TEXT PRIMARY KEY, vec BLOB); CREATE TABLE events(name, stamp, score);')
        candidates.setup(db)
        db.execute("INSERT INTO pending(id,samples) VALUES(3,3)")
        db.execute("INSERT INTO arrivals VALUES(3,'2027-01-01 11:00:00','out')")
        db.execute("INSERT INTO sightings VALUES(3,'2027-01-01','2027-01-01 10:59:00')")
        candidates.label(db,3,'甲')
        row, = attendance.report(db,'2027-01-01',30,datetime(2027,1,1,12))
        self.assertEqual(row['seen'],'2027-01-01 10:59:00')
        self.assertTrue(row['trips'][0]['long'])
        self.assertIsNone(row['first'])
        db.close()
