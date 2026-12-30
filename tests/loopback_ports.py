"""Paired loopback endpoints for the address and transport probes."""

import errno
import socket
from contextlib import ExitStack

import pytest


@pytest.fixture(scope="module")
def ambient_receivers(request):
    """Reserve candidates before the function-scoped network guard starts."""
    host, kind = request.param
    with ExitStack() as sockets:
        candidates = []
        for _ in range(8):
            receiver = sockets.enter_context(socket.socket(socket.AF_INET, kind))
            receiver.bind((host, 0))
            if kind == socket.SOCK_STREAM:
                receiver.listen()
            receiver.setblocking(False)
            candidates.append(receiver)
        yield candidates


def bind_peer_tcp(owned, receivers):
    """Hold the same port number on the owned TCP address and the ambient receiver."""
    for receiver in receivers:
        try:
            owned.bind(("127.0.0.1", receiver.getsockname()[1]))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
        else:
            return receiver
    raise OSError(errno.EADDRINUSE, "no common loopback port available for the test endpoints")
