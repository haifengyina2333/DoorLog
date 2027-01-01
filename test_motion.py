import sqlite3
import threading
import unittest
from unittest.mock import patch

try:
    import cv2
    import numpy as np
    # Loading app normally opens the installation's real attendance database.
    connect = sqlite3.connect
    with patch('sqlite3.connect', side_effect=lambda *args, **kwargs: connect(':memory:')):
        import app
except ModuleNotFoundError as exc:
    if exc.name not in ('cv2','numpy','flask'):
        raise
    cv2 = None


@unittest.skipIf(cv2 is None, 'Requires camera dependencies')
class MotionTest(unittest.TestCase):
    def test_idle_preview_and_wakeup(self):
        gate = app.MotionGate(cv2)
        image = np.zeros((360,640,3),np.uint8)
        self.assertEqual(gate.action(image,0),'track')
        self.assertEqual(gate.action(image,2.9),'track')
        self.assertEqual(gate.action(image,3),'preview')
        self.assertEqual(gate.action(image,3.1),'skip')
        self.assertEqual(gate.action(image,3.5),'preview')
        image[80:160,100:124] = 255
        self.assertEqual(gate.action(image,3.6),'track')
        self.assertEqual(gate.action(image,6.5),'track')

    def test_slow_change_and_noise(self):
        gate = app.MotionGate(cv2)
        image = np.zeros((90,160,3),np.uint8)
        gate.action(image,0)
        gate.action(image,3)
        for i in range(1,5):
            image[40:55,30:45] = 5*i
            result = gate.action(image,3+i/10)
        self.assertEqual(result,'track')

    def test_reader_limits_conversion_and_releases(self):
        class Camera:
            frames = 0
            releases = 0
            def grab(self):
                self.frames += 1
                return self.frames <= 250
            def retrieve(self):
                return True,self.frames
            def release(self):
                self.releases += 1
        camera = Camera()
        frames = []
        with patch.object(app.time,'monotonic',side_effect=[i/25 for i in range(250)]):
            app.read_frames(camera,frames,threading.Event(),threading.Event(),app.generation)
        self.assertEqual(len(frames),100)
        self.assertEqual(camera.releases,1)
        self.assertGreater(frames[-1][1],245)


@unittest.skipIf(cv2 is None, 'Requires camera dependencies')
class ServiceTest(unittest.TestCase):
    def test_rollover(self):
        with patch.object(app,'gallery_day','2000-01-01'), patch.object(app,'seen_today',{'old'}):
            app.status()
            self.assertEqual(app.gallery_day,app.today())
            self.assertFalse(app.seen_today)
            self.assertEqual(app.db.execute('PRAGMA busy_timeout').fetchone()[0],5000)

    def test_fallback(self):
        from unittest.mock import Mock
        cap = Mock()
        cap.grab.return_value = False
        with patch.object(app,'load'), patch.object(app,'body_model'), patch.object(app.reid,'Encoder'), \
             patch.object(app,'cv',cv2,create=True), patch.object(app.decoding,'available',return_value=True), \
             patch.object(app.decoding,'start',side_effect=OSError) as start, \
             patch.object(cv2,'VideoCapture',return_value=cap) as soft, \
             patch.object(app.time,'sleep',side_effect=[None,StopIteration]), patch.dict(app.state):
            with self.assertRaises(StopIteration):
                app.stream('source',app.generation)
            self.assertEqual(start.call_count,2)
            self.assertEqual(soft.call_count,2)
            self.assertEqual(cap.release.call_count,2)
            self.assertIn('软解未收到首帧',app.status()['status'])
            self.assertIsNone(app.status()['decoder'])

    def test_inference_and_encoding_allow_polling(self):
        from unittest.mock import Mock
        results = []
        def check():
            def poll():
                acquired = app.lock.acquire(timeout=.5)
                results.append(acquired)
                if acquired:
                    app.lock.release()
            thread = threading.Thread(target=poll)
            thread.start()
            thread.join()
        encode = cv2.imencode
        def jpeg(*args):
            check()
            return encode(*args)
        encoder = Mock()
        encoder.encode.side_effect = lambda crop: (check(),b'1234')[1]
        gallery = app.reid.Gallery(encoder)
        image = np.zeros((300,200,3),np.uint8)
        with patch.object(app,'cv',cv2,create=True), patch.object(app,'np',np,create=True), \
             patch.object(cv2,'imencode',side_effect=jpeg), patch.dict(app.state), \
             patch.object(app.passage,'step',return_value=[(1,None,0,'out')]), \
             patch.object(app.review,'queue'), patch.object(app,'picture'), app.writer:
            app.analyse(image,[],{1:(10,10,100,260)},1,app.today()+' 12:00:00',gallery)
            self.assertEqual(results,[True,True])
            self.assertEqual(app.frame().status_code,200)
            self.assertEqual(app.frame().status_code,200)
        self.assertEqual(results,[True,True,True])

    def test_i420_motion_and_cached_preview(self):
        gate = app.MotionGate(cv2)
        image = np.zeros((360,640,3),np.uint8)
        raw = cv2.cvtColor(image,cv2.COLOR_BGR2YUV_I420)
        self.assertEqual(raw.nbytes*2,image.nbytes)
        self.assertEqual(gate.action(raw,0),'track')
        self.assertEqual(gate.action(raw,3),'preview')
        self.assertEqual(gate.action(raw,3.1),'skip')
        image[80:160,100:124] = (0,0,255)
        raw = cv2.cvtColor(image,cv2.COLOR_BGR2YUV_I420)
        self.assertEqual(gate.action(raw,3.2),'track')
        with patch.object(app,'cv',cv2,create=True):
            preview = app.Preview(raw)
            self.assertIsNone(preview.data)
            data = preview.jpeg()
            self.assertIs(data,preview.jpeg())
            decoded = cv2.imdecode(np.frombuffer(data,np.uint8),cv2.IMREAD_COLOR)
            self.assertEqual(decoded.shape,image.shape)
            self.assertGreater(decoded[100,110,2],220)
