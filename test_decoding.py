import io
import json
import subprocess
import threading
import unittest
from collections import deque
from unittest.mock import Mock, patch

import decoding


class DecoderTest(unittest.TestCase):
    def test_modes(self):
        with patch.object(decoding.sys, 'platform', 'darwin'), patch('shutil.which', return_value=None) as which:
            self.assertFalse(decoding.available('auto'))
            which.return_value = 'installed'
            self.assertTrue(decoding.available('hw'))
            self.assertTrue(decoding.available('auto'))
            self.assertFalse(decoding.available('soft'))

    def test_both_codecs_and_no_upscale(self):
        with patch('subprocess.run') as probe, patch('subprocess.Popen') as launch, patch('atexit.register'):
            for codec,w,h,shape in [('hevc',1920,1080,(720,1280,3)),('h264',640,480,(480,640,3))]:
                probe.return_value.stdout = json.dumps({'streams':[dict(codec_name=codec,width=w,height=h)]})
                _, actual = decoding.start('source')
                self.assertEqual(actual,(shape[0]*3//2,shape[1]))
                args = launch.call_args.args[0]
                self.assertIn('videotoolbox',args)
                self.assertEqual(args[args.index('-vf')+1], f'fps=10,scale={shape[1]}:{shape[0]}')
                self.assertIn('yuv420p',args)

    def test_short_reads_and_partial_eof(self):
        try:
            import numpy
        except ImportError:
            self.skipTest('Requires numpy')
        class Pipe(io.BytesIO):
            def readinto(self,b):
                return super().readinto(b[:2])
        frames = deque(maxlen=1)
        decoding.read(Mock(stdout=Pipe(bytes(range(14)))), (1,2,3), frames,
                      threading.Event(), threading.Event())
        self.assertEqual(frames[0][1].tobytes(),bytes(range(6,12)))
        self.assertTrue(frames[0][1].flags.writeable)

    def test_kill_stuck_decoder(self):
        proc = Mock()
        proc.poll.return_value = None
        proc.wait.side_effect = [subprocess.TimeoutExpired('ffmpeg',3),0]
        decoding.shutdown(proc)
        proc.terminate.assert_called_once()
        proc.kill.assert_called_once()
        proc.stdout.close.assert_called_once()
        self.assertEqual(proc.wait.call_count,2)

    def test_probe_error_never_discloses_url(self):
        error = subprocess.CalledProcessError(1, ['secret'], stderr=b'secret 401 Unauthorized')
        self.assertEqual(decoding.probe_failure(error),'摄像头认证失败')
        error.stderr = b'unknown secret'
        self.assertNotIn('secret',decoding.probe_failure(error))
