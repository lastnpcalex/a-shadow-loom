"""Exercise Python's actual Windows transport callback with bounded doubles."""

import sys
from types import SimpleNamespace

import pytest

from exo.core.asyncio_compat import (
    install_windows_accept_retry,
    install_windows_transport_cleanup,
)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Proactor transport")
@pytest.mark.parametrize("shutdown_error", [
    None, ConnectionResetError("peer reset"), BrokenPipeError("broken pipe"),
    ConnectionAbortedError("peer aborted"), OSError("unexpected shutdown error"),
])
def test_transport_closes_and_detaches_after_shutdown(shutdown_error):
    from asyncio.proactor_events import _ProactorBasePipeTransport

    notified, closed, detached = [], [], []

    def shutdown(how):
        if shutdown_error:
            raise shutdown_error

    sock = SimpleNamespace(fileno=lambda: 42, shutdown=shutdown,
                           close=lambda: closed.append(True))
    transport = SimpleNamespace(
        _called_connection_lost=False, _sock=sock,
        _protocol=SimpleNamespace(connection_lost=lambda exc: notified.append(exc)),
        _server=SimpleNamespace(_detach=lambda current: detached.append(current)),
    )
    install_windows_transport_cleanup()
    callback = _ProactorBasePipeTransport._call_connection_lost
    if shutdown_error and type(shutdown_error) is OSError:
        with pytest.raises(OSError, match="unexpected shutdown error"):
            callback(transport, None)
    else:
        callback(transport, None)
    assert notified == [None] and closed == [True] and detached == [transport]
    assert transport._sock is None and transport._server is None
    assert transport._called_connection_lost
    callback(transport, None)
    assert notified == [None] and closed == [True] and detached == [transport]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Proactor transport")
def test_protocol_error_is_preserved_and_installation_is_idempotent():
    from asyncio.proactor_events import _ProactorBasePipeTransport

    def lost(exc):
        raise ConnectionResetError("protocol callback failed")

    closed = []
    transport = SimpleNamespace(
        _called_connection_lost=False, _server=None,
        _protocol=SimpleNamespace(connection_lost=lost),
        _sock=SimpleNamespace(fileno=lambda: 42, shutdown=lambda how: None,
                              close=lambda: closed.append(True)),
    )
    install_windows_transport_cleanup()
    callback = _ProactorBasePipeTransport._call_connection_lost
    assert install_windows_transport_cleanup() is False
    assert _ProactorBasePipeTransport._call_connection_lost is callback
    with pytest.raises(ConnectionResetError, match="protocol callback failed"):
        callback(transport, None)
    assert closed == [True] and transport._sock is None


def test_non_windows_installation_does_nothing(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert install_windows_transport_cleanup() is False
    assert install_windows_accept_retry() is False


def _netname_deleted():
    # What AcceptEx reports when a client resets between SYN and accept.
    return OSError(22, "The specified network name is no longer available", None, 64)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Proactor accept")
def test_listener_keeps_accepting_after_a_client_aborts_during_accept(monkeypatch):
    """Regression: Main kept running but refused every new connection after
    "Accept failed on a socket ... WinError 64" closed its listener."""
    import asyncio
    from asyncio.windows_events import IocpProactor

    stdlib_accept = getattr(IocpProactor.accept, "__wrapped__", IocpProactor.accept)
    aborted = []

    def accept_after_one_abort(self, listener):
        if not aborted:
            aborted.append(listener.fileno())
            failed = self._loop.create_future()
            failed.set_exception(_netname_deleted())
            return failed
        return stdlib_accept(self, listener)

    monkeypatch.setattr(IocpProactor, "accept", accept_after_one_abort)
    assert install_windows_accept_retry() is True
    assert install_windows_accept_retry() is False

    async def scenario():
        async def echo(reader, writer):
            writer.write(await reader.readline())
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(echo, "127.0.0.1", 0)
        async with server:
            port = server.sockets[0].getsockname()[1]
            await asyncio.sleep(0.05)  # let the aborted accept settle first
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port), 10)
            writer.write(b"still listening\n")
            reply = await asyncio.wait_for(reader.readline(), 10)
            writer.close()
            return reply

    loop = asyncio.ProactorEventLoop()
    try:
        assert loop.run_until_complete(scenario()) == b"still listening\n"
    finally:
        loop.close()
    assert len(aborted) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Proactor accept")
@pytest.mark.parametrize("errors,attempts,expected", [
    # Any other accept failure still reaches Python's own handling at once.
    ([OSError(24, "Too many open files", None, 10024)], 1, 10024),
    # A listener that only ever reports aborts is not retried forever.
    ([_netname_deleted()] * 200, 65, 64),
])
def test_accept_retry_is_bounded_and_keeps_other_errors(monkeypatch, errors, attempts, expected):
    import asyncio
    from asyncio.windows_events import IocpProactor

    loop = asyncio.new_event_loop()
    remaining, calls = list(errors), []

    def failing_accept(self, listener):
        calls.append(listener)
        future = loop.create_future()
        future.set_exception(remaining.pop(0))
        return future

    monkeypatch.setattr(IocpProactor, "accept", failing_accept)
    install_windows_accept_retry()
    proactor = SimpleNamespace(_loop=loop)
    listener = SimpleNamespace(fileno=lambda: 7)
    try:
        outer = IocpProactor.accept(proactor, listener)
        loop.run_until_complete(asyncio.gather(outer, return_exceptions=True))
    finally:
        loop.close()
    assert outer.exception().winerror == expected
    assert len(calls) == attempts


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Proactor accept")
def test_closing_the_server_cancels_the_pending_accept(monkeypatch):
    import asyncio
    from asyncio.windows_events import IocpProactor

    loop = asyncio.new_event_loop()
    pending = []

    def waiting_accept(self, listener):
        pending.append(loop.create_future())
        return pending[-1]

    monkeypatch.setattr(IocpProactor, "accept", waiting_accept)
    install_windows_accept_retry()
    try:
        outer = IocpProactor.accept(SimpleNamespace(_loop=loop), SimpleNamespace(fileno=lambda: 7))
        outer.cancel()
        loop.run_until_complete(asyncio.sleep(0))
    finally:
        loop.close()
    assert len(pending) == 1 and pending[0].cancelled()
