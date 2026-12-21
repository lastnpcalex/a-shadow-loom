"""Bounded Windows asyncio workaround, shared by imported and CLI servers."""

import sys
from functools import wraps


def install_windows_transport_cleanup() -> bool:
    """Finish Proactor socket cleanup when peer shutdown raises on Windows.

    Python's callback notifies the protocol before shutting down the socket.
    A peer reset during shutdown skips close(), server detach and the callback
    completion flag. Catch only peer-disconnect errors and finish those steps;
    protocol errors and unexpected OS errors must remain observable.
    """
    if sys.platform != "win32":
        return False
    from asyncio.proactor_events import _ProactorBasePipeTransport

    original = _ProactorBasePipeTransport._call_connection_lost
    if getattr(original, "_loom_complete_cleanup", False):
        return False

    @wraps(original)
    def connection_lost(self, exc):
        try:
            original(self, exc)
        except OSError as error:
            peer_closed = isinstance(error, (
                ConnectionResetError, ConnectionAbortedError, BrokenPipeError,
            )) or getattr(error, "winerror", None) in {10053, 10054, 10057}
            if getattr(self, "_sock", None) is None or not peer_closed:
                raise
        finally:
            sock = getattr(self, "_sock", None)
            if sock is not None:
                self._sock = None
                try:
                    sock.close()
                finally:
                    server = getattr(self, "_server", None)
                    self._server = None
                    try:
                        if server is not None:
                            server._detach(self)
                    finally:
                        self._called_connection_lost = True

    connection_lost._loom_complete_cleanup = True
    _ProactorBasePipeTransport._call_connection_lost = connection_lost
    return True


# Accept errors that mean one client gave up, not that the listener failed:
# ERROR_NETNAME_DELETED, ERROR_CONNECTION_ABORTED, WSAECONNABORTED, WSAECONNRESET.
_CLIENT_ABORTED_ACCEPT = frozenset({64, 1236, 10053, 10054})
_ACCEPT_RETRY_LIMIT = 64


def install_windows_accept_retry() -> bool:
    """Keep a listening socket open when one client aborts during accept.

    Python's Proactor accept loop treats every accept error as fatal for the
    listener: it reports "Accept failed on a socket" and closes it. A client
    that resets between its SYN and AcceptEx completion (WinError 64, common
    with phones and Tailscale) therefore leaves the server running but deaf:
    open connections keep working while every new one is refused, until Admin
    restarts it by force. Re-arm the accept for those client aborts only, a
    bounded number of times in a row; any other error still reaches Python's
    own handling unchanged.
    """
    if sys.platform != "win32":
        return False
    from asyncio.windows_events import IocpProactor

    original = IocpProactor.accept
    if getattr(original, "_loom_accept_retry", False):
        return False

    @wraps(original)
    def accept(self, listener):
        outer = self._loop.create_future()
        current = None
        retries = 0

        def start():
            nonlocal current
            current = original(self, listener)
            current.add_done_callback(finished)

        def finished(inner):
            nonlocal retries
            if outer.done():
                return
            if inner.cancelled():
                outer.cancel()
                return
            error = inner.exception()
            if error is None:
                outer.set_result(inner.result())
                return
            aborted = isinstance(error, (ConnectionResetError, ConnectionAbortedError)) \
                or getattr(error, "winerror", None) in _CLIENT_ABORTED_ACCEPT
            if (aborted and retries < _ACCEPT_RETRY_LIMIT
                    and listener.fileno() != -1 and not self._loop.is_closed()):
                retries += 1
                try:
                    start()
                except OSError as again:
                    outer.set_exception(again)
                return
            outer.set_exception(error)

        def cancel_current(future):
            # Server close cancels the future it holds; pass that to the
            # pending AcceptEx so its accept socket is closed as before.
            if future.cancelled() and current is not None and not current.done():
                current.cancel()

        start()
        outer.add_done_callback(cancel_current)
        return outer

    accept._loom_accept_retry = True
    IocpProactor.accept = accept
    return True
