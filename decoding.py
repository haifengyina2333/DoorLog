"""Optional macOS RTSP reader. Never forward ffmpeg diagnostics containing URLs."""
import atexit
from functools import partial
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta


def available(mode):
    return (mode in ('auto', 'hw') and sys.platform == 'darwin'
            and all(shutil.which(tool) for tool in ('ffmpeg', 'ffprobe')))


def start(url):
    probe = subprocess.run([
        'ffprobe', '-v', 'error', '-rtsp_transport', 'tcp', '-select_streams', 'v:0',
        '-show_entries', 'stream=width,height,codec_name', '-of', 'json', url],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=6, check=True)
    video = json.loads(probe.stdout)['streams'][0]
    w, h = int(video['width']), int(video['height'])
    if video['codec_name'] not in ('h264', 'hevc') or not (2 <= w <= 16384 and 0 < h <= 16384):
        raise ValueError('Unsupported stream')
    # Pin both dimensions so a resolution change cannot shift raw frame boundaries.
    width = min(1280, w - w % 2)
    height = max(2, 2 * ((h * width + w) // (2 * w)))
    filters = f'fps=10,scale={width}:{height}:out_range=tv:out_color_matrix=bt601'
    proc = subprocess.Popen([
        'ffmpeg', '-nostdin', '-loglevel', 'error', '-rtsp_transport', 'tcp',
        '-hwaccel', 'videotoolbox', '-noautorotate', '-i', url, '-map', '0:v:0',
        '-an', '-vf', filters, '-f', 'rawvideo', '-pix_fmt', 'yuv420p', 'pipe:1'],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    proc.cleanup = atexit.register(partial(shutdown, proc))
    return proc, (height * 3 // 2, width)


def shutdown(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    proc.stdout.close()


def read(proc, shape, frames, ready, stop):
    import numpy as np
    try:
        while not stop.is_set():
            image = np.empty(shape, dtype=np.uint8)
            buf = memoryview(image).cast('B')
            while buf:
                n = proc.stdout.readinto(buf)
                if not n or stop.is_set():
                    return
                buf = buf[n:]
            stamp = datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')
            frames.append((time.monotonic(), image, stamp))
            ready.set()
    except (OSError, ValueError):
        pass  # EOF or pipe closed during shutdown
    finally:
        ready.set()
