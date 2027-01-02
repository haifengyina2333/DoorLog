import sqlite3
import unittest
from datetime import datetime
from unittest.mock import patch

import attendance
import candidates
import keychain
from tracking import Passage


class ExtendedAttendanceTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.executescript('''
            CREATE TABLE faces(name TEXT PRIMARY KEY, vec BLOB);
            CREATE TABLE events(name TEXT, stamp TEXT, score REAL);
        ''')
        candidates.setup(self.db)

    def tearDown(self):
        self.db.close()

    def test_custom_per_person_schedules_and_lunch_exemption(self):
        # 2027-01-04 is a Monday (workday 1)
        early_id = attendance.save_schedule(self.db, {
            'name': '早班', 'work_start': '09:00', 'work_end': '18:00',
            'lunch_start': '12:00', 'lunch_end': '13:30',
            'grace_minutes': 5, 'workdays': '1,2,3,4,5', 'long_away_minutes': 30,
            'is_default': True,
        })
        late_id = attendance.save_schedule(self.db, {
            'name': '晚班', 'work_start': '10:00', 'work_end': '19:00',
            'lunch_start': '12:00', 'lunch_end': '13:00',
            'grace_minutes': 5, 'workdays': '1,2,3,4,5', 'long_away_minutes': 30,
        })
        flex_id = attendance.save_schedule(self.db, {
            'name': '弹性班', 'work_start': '09:00', 'work_end': '18:00',
            'lunch_start': '', 'lunch_end': '',
            'grace_minutes': 0, 'workdays': '1,2,3,4,5', 'long_away_minutes': 60,
            'flexible': True,
        })
        with self.db:
            for name in ('甲', '乙', '丙', '丁'):
                self.db.execute("INSERT INTO faces VALUES(?, X'01')", (name,))
        attendance.assign_schedule(self.db, '甲', early_id)
        attendance.assign_schedule(self.db, '乙', late_id)
        attendance.assign_schedule(self.db, '丙', flex_id)
        # 丁 stays on default (早班)

        # 甲: arrives 09:20 (15 min late after 09:05), lunch out 12:00-13:15 (exempt!), leaves 17:40 (20 min early)
        attendance.add_event(self.db, '甲', '2027-01-04 09:20:00', 'in')
        attendance.add_event(self.db, '甲', '2027-01-04 12:00:00', 'out')
        attendance.add_event(self.db, '甲', '2027-01-04 13:15:00', 'in')
        attendance.add_event(self.db, '甲', '2027-01-04 17:40:00', 'out')

        # 乙: arrives 09:50 (on time for 晚班 10:00!), leaves 19:05 (on time!)
        attendance.add_event(self.db, '乙', '2027-01-04 09:50:00', 'in')
        attendance.add_event(self.db, '乙', '2027-01-04 19:05:00', 'out')

        # 丙: arrives 11:30 on flexible schedule
        attendance.add_event(self.db, '丙', '2027-01-04 11:30:00', 'in')
        attendance.add_event(self.db, '丙', '2027-01-04 19:00:00', 'out')

        # 丁: marked as 请假
        attendance.set_mark(self.db, '丁', '2027-01-04', '请假', '年假')

        rows = {r['name']: r for r in attendance.report(
            self.db, '2027-01-04', 30, datetime(2027, 1, 4, 20, 0), include_absent=True)}

        self.assertEqual(rows['甲']['verdict'], '迟到+早退')
        self.assertEqual(rows['甲']['late_minutes'], 15)
        self.assertEqual(rows['甲']['early_minutes'], 20)
        self.assertEqual(rows['甲']['trips'][0]['minutes'], 0)
        self.assertTrue(rows['甲']['trips'][0]['lunch_exempt'])
        self.assertFalse(rows['甲']['trips'][0]['long'])

        self.assertEqual(rows['乙']['verdict'], '正常')
        self.assertEqual(rows['乙']['late_minutes'], 0)
        self.assertEqual(rows['乙']['early_minutes'], 0)

        self.assertEqual(rows['丙']['verdict'], '弹性')
        self.assertEqual(rows['丙']['late_minutes'], 0)

        self.assertEqual(rows['丁']['verdict'], '请假')
        self.assertEqual(rows['丁']['mark']['note'], '年假')

    def test_manual_event_edit_and_delete(self):
        eid = attendance.add_event(self.db, '甲', '2027-01-04 09:40:00', 'in')
        attendance.edit_event(self.db, eid, '甲', '2027-01-04 09:25:00', 'in')
        row = self.db.execute('SELECT name, stamp, kind, score FROM events WHERE rowid=?', (eid,)).fetchone()
        self.assertEqual(row, ('甲', '2027-01-04 09:25:00', 'in', None))
        attendance.delete_event(self.db, eid)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 0)

    def test_monthly_summary(self):
        attendance.ensure_default_schedule(self.db)
        with self.db:
            self.db.execute("INSERT INTO faces VALUES('甲', X'01')")
            self.db.execute("INSERT INTO faces VALUES('乙', X'02')")
        # 2027-01-01 (Fri), 01-02 (Sat), 01-03 (Sun), 01-04 (Mon)
        attendance.add_event(self.db, '甲', '2027-01-01 09:20:00', 'in')
        attendance.add_event(self.db, '甲', '2027-01-01 18:35:00', 'out')
        attendance.add_event(self.db, '甲', '2027-01-04 09:50:00', 'in')
        attendance.add_event(self.db, '甲', '2027-01-04 18:40:00', 'out')
        attendance.set_mark(self.db, '乙', '2027-01-01', '外勤', '拜访客户')

        summary = {r['name']: r for r in attendance.monthly_report(
            self.db, '2027-01', 30, datetime(2027, 1, 4, 20, 0))}
        self.assertEqual(summary['甲']['workdays'], 2)
        self.assertEqual(summary['甲']['present_days'], 2)
        self.assertEqual(summary['甲']['late_days'], 1)
        self.assertEqual(summary['甲']['late_minutes'], 15)
        self.assertEqual(summary['甲']['missing_days'], 0)

        self.assertEqual(summary['乙']['field_days'], 1)
        self.assertEqual(summary['乙']['missing_days'], 1)

    def test_multi_sample_face_limit(self):
        with self.db:
            self.db.execute("INSERT INTO faces VALUES('甲', X'01')")
        candidates.setup(self.db)  # backfills 1 sample
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM face_samples WHERE name=?', ('甲',)).fetchone()[0], 1)
        for i in range(4):
            self.assertTrue(candidates.add_sample(self.db, '甲', bytes([i + 2]), source='manual', limit=5))
        self.assertFalse(candidates.add_sample(self.db, '甲', bytes([9]), source='auto', limit=5))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM face_samples WHERE name=?', ('甲',)).fetchone()[0], 5)

    def test_keychain_helpers_mocked(self):
        class FakeRes:
            def __init__(self, rc, out=b''):
                self.returncode = rc
                self.stdout = out

        with patch.object(keychain, 'supported', return_value=True):
            with patch('keychain.subprocess.run', return_value=FakeRes(0, b'rtsp://192.168.1.10/test\n')):
                self.assertEqual(keychain.load(), 'rtsp://192.168.1.10/test')
            with patch('keychain.subprocess.run', return_value=FakeRes(44, b'')):
                self.assertEqual(keychain.load(), '')
            with patch('keychain.subprocess.run', return_value=FakeRes(0)):
                self.assertTrue(keychain.save('rtsp://192.168.1.10/test'))
                self.assertTrue(keychain.clear())

    def test_rotated_diagonal_door_line_crossing(self):
        # Diagonal line from (30%, 60%) to (70%, 80%); inward normal points bottom-left
        seg = [30, 60, 70, 80]
        passage = Passage()
        events = []
        # Walk from top-right (outside) to bottom-left (inside)
        points = [(600, 400), (580, 450), (450, 780), (420, 840)]
        for i, (cx, bottom) in enumerate(points):
            bodies = {1: (cx - 40, bottom - 180, cx + 40, bottom)}
            res = passage.step(bodies, {1: ('甲', 0.85)}, set(), i * 0.2, 1000, 1000, 'down', 55, seg)
            if res[0][3]:
                events.append(res[0][3])
        self.assertEqual(events, ['in'])
        # Flip endpoints -> same walk should register 'out'
        flipped = [70, 80, 30, 60]
        passage2 = Passage()
        events2 = []
        for i, (cx, bottom) in enumerate(points):
            bodies = {1: (cx - 40, bottom - 180, cx + 40, bottom)}
            res = passage2.step(bodies, {1: ('甲', 0.85)}, set(), i * 0.2, 1000, 1000, 'down', 55, flipped)
            if res[0][3]:
                events2.append(res[0][3])
        self.assertEqual(events2, ['out'])

    def test_finite_segment_ignores_corridor_extension(self):
        # Short doorway segment from (30%, 70%) to (60%, 70%)
        seg = [30, 70, 60, 70]
        passage = Passage()
        events = []
        # Walk across y=70% at x=90% (far outside the doorway segment!)
        for i, bottom in enumerate([550, 600, 800, 850]):
            bodies = {1: (860, bottom - 180, 940, bottom)}
            res = passage.step(bodies, {1: ('甲', 0.85)}, set(), i * 0.2, 1000, 1000, 'down', 70, seg)
            if res[0][3]:
                events.append(res[0][3])
        self.assertEqual(events, [])

    def test_missing_clock_out_and_global_calendar_days(self):
        attendance.ensure_default_schedule(self.db)
        with self.db:
            self.db.execute("INSERT INTO faces VALUES('甲', X'01')")
        # Past Monday (2027-01-04): clocks in 09:20, never clocks out
        attendance.add_event(self.db, '甲', '2027-01-04 09:20:00', 'in')
        row, = attendance.report(self.db, '2027-01-04', 30, datetime(2027, 1, 5, 10, 0), include_absent=True)
        self.assertTrue(row['missing_out'])
        self.assertEqual(row['verdict'], '缺下班卡')
        self.assertEqual(row['work_minutes'], 0)

        # Global holiday on Tuesday 2027-01-05 -> not 缺卡
        attendance.set_calendar_day(self.db, '2027-01-05', 'holiday', '元旦补休')
        hol, = attendance.report(self.db, '2027-01-05', 30, datetime(2027, 1, 5, 20, 0), include_absent=True)
        self.assertEqual(hol['verdict'], '节假日')

        # Global make-up workday on Saturday 2027-01-09 -> absent becomes 缺卡
        attendance.set_calendar_day(self.db, '2027-01-09', 'workday', '调休补班')
        sat, = attendance.report(self.db, '2027-01-09', 30, datetime(2027, 1, 9, 20, 0), include_absent=True)
        self.assertEqual(sat['verdict'], '缺卡')
