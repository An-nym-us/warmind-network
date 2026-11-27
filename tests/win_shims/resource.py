"""Windows-only stand-in so Home Assistant's test harness can be imported."""
import sys

if sys.platform != "win32":
    raise ImportError("tests/win_shims is for Windows only; remove it from PYTHONPATH")
RLIMIT_NOFILE = 7
RLIM_INFINITY = -1


def getrlimit(which):
    return (4096, 4096)


def setrlimit(which, limits):
    return None
