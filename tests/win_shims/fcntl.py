"""Windows-only stand-in so Home Assistant's test harness can be imported."""
import sys

if sys.platform != "win32":
    raise ImportError("tests/win_shims is for Windows only; remove it from PYTHONPATH")
LOCK_EX = 2
LOCK_NB = 4
LOCK_UN = 8


def flock(fd, operation):
    return None


def fcntl(fd, cmd, arg=0):
    return 0
