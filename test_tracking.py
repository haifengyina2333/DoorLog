import sqlite3
import unittest

import review
from tracking import Passage, associate


class TrackingTest(unittest.TestCase):
    def simulate(self, points, observations, blocked=()):
        passage = Passage()
        hits = []
        for i, bottom in enumerate(points):
            bodies = {7: (15, 0, 60, bottom)}
            faces = {7: (observations[i], .8)} if observations[i] else {}
            rows = passage.step(bodies, faces, {7} if i in blocked else set(),
                                i * .25, 100, 100, 'down', 50)
            hits.extend((owner,kind) for _,owner,_,kind in rows if kind)
        return hits

    def test_turn_away(self):
        self.assertEqual(self.simulate([75,65,40,30], ['甲','甲',None,None]), [('甲','out')])

    def test_unidentified_and_conflict(self):
        for names in ([None]*4,['甲','甲',None,'乙'],['甲',None,None,None]):
            self.assertEqual(self.simulate([30,40,60,70],names), [(None,'in')])
        self.assertEqual(self.simulate([30,40,60,70],['甲']*4,[2]), [(None,'in')])

    def test_expired_binding(self):
        self.assertEqual(self.simulate([30]*15+[60,70],['甲','甲']+[None]*15),[(None,'in')])

    def test_overlap(self):
        bodies = {2:(0,0,50,100),4:(15,0,65,100)}
        _,blocked = associate(bodies,[(20,10,10,10)])
        self.assertEqual(blocked,{2,4})
        matches,blocked = associate({2:(0,0,40,90),4:(50,0,90,90)},
                                    [(55,10,10,10),(10,10,10,10)])
        self.assertEqual(matches,{4:0,2:1})
        self.assertFalse(blocked)

    def test_reconnect(self):
        p = Passage()
        for i,b in enumerate((30,30,70,70)):
            if i==2:
                p.reset()
            row, = p.step({1:(0,0,20,b)},{1:('甲',.9)} if i<2 else {},set(),i,100,100,'down',50)
            self.assertIsNone(row[3])
        self.assertIsNone(row[1])

    def test_review_once(self):
        db = sqlite3.connect(':memory:')
        db.executescript("CREATE TABLE faces(name); INSERT INTO faces VALUES('乙'); CREATE TABLE events(name,stamp,score,kind);")
        review.setup(db)
        with db:
            review.queue(db,'2027-01-01 11:09:00','out',b'jpeg')
        with self.assertRaises(ValueError):
            review.resolve(db,1,'甲')
        review.resolve(db,1,'乙')
        with self.assertRaises(ValueError):
            review.resolve(db,1,'乙')
        self.assertEqual(db.execute('SELECT * FROM events').fetchall(),
                         [('乙','2027-01-01 11:09:00',None,'out')])
        db.close()
