"""Optional macOS RTSP reader. Never forward ffmpeg diagnostics containing URLs."""
import atexit
from functools import partial
import threading
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta


def tool(name):
    paths = os.pathsep.join((os.environ.get('PATH',os.defpath),'/opt/homebrew/bin','/usr/local/bin',
                             os.path.expanduser('~/.workbuddy/binaries/ffmpeg')))
    return shutil.which(name, path=paths)


def available(mode):
    return (mode in ('auto', 'hw') and sys.platform == 'darwin'
            and bool(tool('ffmpeg')))


def probe_failure(error):
    # Never forward the command, its arguments or raw stderr to the UI.
    if isinstance(error, subprocess.TimeoutExpired):
        return '视频探测超时'
    if isinstance(error, subprocess.CalledProcessError):
        detail = (error.stderr or b'').lower()
        for marker, text in ((b'operation not permitted','系统禁止访问摄像头网络'),
                             (b'permission denied','摄像头网络访问权限不足'),
                             (b'network is unreachable','网络不可达'),
                             (b'connection reset','摄像头重置了连接'),
                             (b'connection timed out','摄像头连接超时'),
                             (b'453 not enough','摄像头连接资源不足'),
                             (b'503 service','摄像头服务暂不可用'),
                             (b'401 unauthorized','摄像头认证失败'),
                             (b'403 forbidden','摄像头拒绝访问'),
                             (b'404 not found','视频路径不存在'),
                             (b'connection refused','RTSP 端口拒绝连接'),
                             (b'no route to host','摄像头网络不可达'),
                             (b'timed out','摄像头响应超时')):
            if marker in detail:
                return text
    return '视频探测或硬解启动失败'


def diagnostics(proc):
    # Drain continuously. Keep only fixed descriptions, never credentials.
    for line in iter(proc.stderr.readline, b''):
        reason = probe_failure(subprocess.CalledProcessError(1, [], stderr=line))
        if reason != '视频探测或硬解启动失败':
            proc.reason = reason
        elif b'hwaccel initialisation returned error' in line.lower():
            proc.software = True


def start(url):
    # Y4M carries dimensions on the same connection as the I420 data.
    filters = "fps=10,scale='trunc(min(1280,iw)/2)*2':-2"
    proc = subprocess.Popen([
        tool('ffmpeg') or 'ffmpeg', '-nostdin', '-loglevel', 'error', '-rtsp_transport', 'tcp',
        '-hwaccel', 'videotoolbox', '-noautorotate', '-i', url, '-map', '0:v:0',
        '-an', '-vf', filters, '-f', 'yuv4mpegpipe', '-pix_fmt', 'yuv420p', 'pipe:1'],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    proc.reason = None
    proc.software = False
    proc.cleanup = atexit.register(partial(shutdown, proc))
    proc.monitor = threading.Thread(target=diagnostics, args=(proc,), daemon=True)
    proc.monitor.start()
    return proc


def shutdown(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    proc.stdout.close()
    proc.monitor.join(timeout=1)
    proc.stderr.close()


def dimensions(line):
    fields = line.split()
    if not fields or fields[0] != b'YUV4MPEG2' or not line.endswith(b'\n'):
        raise ValueError('Missing Y4M header')
    tags = {item[:1]:item[1:] for item in fields[1:]}
    w, h = int(tags.get(b'W',0)), int(tags.get(b'H',0))
    if (not 2 <= w <= 1280 or not 2 <= h <= 16384 or w%2 or h%2
            or tags.get(b'C') not in (b'420',b'420mpeg2',b'420jpeg',b'420paldv')):
        raise ValueError('Unexpected I420 format')
    return h*3//2, w


def read(proc, frames, ready, stop):
    import numpy as np
    try:
        shape = dimensions(proc.stdout.readline(1024))
        while not stop.is_set():
            marker = proc.stdout.readline(1024)
            if not marker.endswith(b'\n') or marker.split()[:1] != [b'FRAME']:
                return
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
