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
