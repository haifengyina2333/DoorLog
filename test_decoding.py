import io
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

    def test_single_connection(self):
        with patch('subprocess.run') as probe, patch('subprocess.Popen') as launch, patch('atexit.register'):
            launch.return_value.stderr = io.BytesIO(b'')
            proc = decoding.start('source')
            proc.monitor.join()
            probe.assert_not_called()
            args = launch.call_args.args[0]
            self.assertEqual(args.count('source'),1)
            self.assertIn('videotoolbox',args)
            self.assertEqual(args[args.index('-vf')+1], "fps=10,scale='trunc(min(1280,iw)/2)*2':-2")
            self.assertIn('yuv420p',args)
            self.assertIn('yuv4mpegpipe',args)

    def test_header(self):
        self.assertEqual(decoding.dimensions(b'YUV4MPEG2 W1280 H720 C420mpeg2\n'),(1080,1280))
        for header in (b'',b'YUV4MPEG2 W1280 H720 C444\n',b'YUV4MPEG2 W1279 H720 C420\n'):
            with self.assertRaises(ValueError):
                decoding.dimensions(header)

    def test_permission(self):
        proc = Mock(stderr=io.BytesIO(b'secret Operation not permitted\n'))
        decoding.diagnostics(proc)
        self.assertEqual(proc.reason,'系统禁止访问摄像头网络')

    def test_short_reads_and_partial_eof(self):
        try:
            import numpy
        except ImportError:
            self.skipTest('Requires numpy')
        class Pipe(io.BytesIO):
            def readinto(self,b):
                return super().readinto(b[:2])
        frames = deque(maxlen=1)
        raw = b'YUV4MPEG2 W2 H2 C420jpeg\n'+b''.join(b'FRAME\n'+bytes(range(i,min(14,i+6))) for i in (0,6,12))
        decoding.read(Mock(stdout=Pipe(raw)), frames,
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
