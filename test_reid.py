from array import array
import sqlite3
import unittest

import candidates
import reid
import review


def vector(x,y):
    return array('f',[x,y]).tobytes()


class DailyTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE faces(name TEXT PRIMARY KEY, vec BLOB);
            CREATE TABLE events(name, stamp, score);
            INSERT INTO faces(name) VALUES('甲'),('乙');
            CREATE TABLE reviews(id INTEGER PRIMARY KEY AUTOINCREMENT,stamp,kind,photo);
        """)
        candidates.setup(self.db)
        review.setup(self.db)
        review.setup(self.db)
        self.stamp = '2027-01-01 11:50:00'
        self.vec = vector(1,0)
        self.db.execute("INSERT INTO events VALUES('甲','2027-01-01 09:50:00',.9,'in')")
        reid.save(self.db,'甲','2027-01-01 09:50:00',self.vec,b'photo')
        self.db.commit()

    def match(self,visible=()):
        return reid.choose(self.db,self.stamp,self.vec,visible)

    def test_candidate_has_no_attendance_effect(self):
        self.assertEqual(self.match()[0],'甲')
        review.queue(self.db,self.stamp,'out',b'jpg',self.match())
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0],1)
        self.assertIsNone(review.listing(self.db)[0][-1])
        self.db.execute("INSERT INTO events VALUES('甲','2027-01-01 13:15:00',.8,'in')")
        self.assertEqual(review.listing(self.db)[0][-1],'2027-01-01 13:15:00')
        review.resolve(self.db,1,'乙')
        self.assertEqual(self.db.execute("SELECT name,stamp FROM events WHERE kind='out'").fetchall(),
                         [('乙',self.stamp)])

    def test_similar_clothing(self):
        reid.save(self.db,'乙',self.stamp,vector(.96,.28),b'img')
        self.assertIsNone(self.match())

    def test_not_visible_or_already_out(self):
        self.assertIsNone(self.match({'甲'}))
        self.db.execute("INSERT INTO events VALUES('甲','2027-01-01 11:40:00',.7,'out')")
        self.assertIsNone(self.match())

    def test_day_and_sample_limit(self):
        for i in range(10):
            reid.save(self.db,'甲',self.stamp,self.vec,b'jpg')
        self.assertEqual(self.db.execute('SELECT count(*) FROM outfits').fetchone()[0],5)
        self.stamp='2027-01-02 10:00:00'
        self.assertIsNone(self.match())
        reid.prune(self.db,'2027-01-02')
        self.assertEqual(self.db.execute('SELECT count(*) FROM outfits').fetchone()[0],0)

    def test_tag_and_discard(self):
        for pid in (1,2):
            self.db.execute('INSERT INTO pending(id,samples) VALUES(?,3)',(pid,))
            reid.save(self.db,pid,self.stamp,self.vec,b'jpg')
        candidates.label(self.db,1,'丙')
        candidates.discard(self.db,2)
        self.assertEqual(self.db.execute('SELECT person FROM outfits ORDER BY id').fetchall(),[('甲',),('丙',)])

    def test_weak_match(self):
        self.vec=vector(0,1)
        self.assertIsNone(self.match())
