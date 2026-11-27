"""Shared test setup."""

import sys


if sys.platform == "win32":
    # Home Assistant's test harness blocks every socket except Unix sockets.
    # Windows has no Unix sockets and its event loop needs a local socket
    # pair, so on Windows the block has to be switched off. See tests/README.md.
    import pytest_socket

    pytest_socket.disable_socket = lambda *args, **kwargs: None
