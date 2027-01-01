import sqlite3
import unittest
import candidates
from crossing import Crossing


class DoorTest(unittest.TestCase):
    def test_crossing(self):
        for path, count in [('---+++',1),('+++---',0),('------',0),('++++++',0),('--+-+',0),('--++--++',1)]:
            gate = Crossing()
            hits = [gate.update(1,1 if ch=='+' else -1,i*.2) for i,ch in enumerate(path)]
            self.assertEqual(sum(hits),count,path)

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
            db.execute("INSERT INTO arrivals VALUES(1,'09:01'),(2,'09:02'),(1,'09:03')")
        candidates.label(db,1,'甲')
        with self.assertRaises(ValueError):
            candidates.label(db,1,'乙')
        with self.assertRaises(ValueError):
            candidates.label(db,2,'甲')
        self.assertEqual(db.execute('SELECT * FROM faces').fetchall(),[('甲',bytes([1]))])
        self.assertEqual(db.execute('SELECT * FROM events').fetchall(),[('甲','09:01',None),('甲','09:03',None)])
        self.assertEqual(db.execute('SELECT * FROM arrivals').fetchall(),[(2,'09:02')])
        db.close()
