"""macOS Keychain storage for RTSP credentials. Never write URLs to disk or logs."""
import subprocess
import sys

SERVICE = 'DoorLog.rtsp'
ACCOUNT = 'camera'


def supported():
    return sys.platform == 'darwin'


def load():
    if not supported():
        return ''
    try:
        result = subprocess.run(
            ['security', 'find-generic-password', '-s', SERVICE, '-a', ACCOUNT, '-w'],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, check=False)
        if result.returncode != 0:
            return ''
        return result.stdout.decode('utf-8', 'ignore').strip()
    except OSError:
        return ''


def save(url):
    if not supported() or not url:
        return False
    try:
        result = subprocess.run(
            ['security', 'add-generic-password', '-U', '-s', SERVICE, '-a', ACCOUNT, '-w', url],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
        return result.returncode == 0
    except OSError:
        return False


def clear():
    if not supported():
        return False
    try:
        result = subprocess.run(
            ['security', 'delete-generic-password', '-s', SERVICE, '-a', ACCOUNT],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
        return result.returncode == 0
    except OSError:
        return False
