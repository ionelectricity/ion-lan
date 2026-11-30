"""Synchronous clients, for code that doesn't use asyncio: SmartRelay and HANblue.

Each client runs its asyncio twin (AsyncSmartRelay, AsyncHANblue) on a private
event loop in a background thread, and waits for the results. They take the same
arguments and have the same methods; watch() and events() return plain iterators.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import weakref
from typing import Any, AsyncIterator, Coroutine, Iterator, Mapping, Optional, Tuple, TypeVar, Union

from ._client import AsyncClient
from ._polling import log
from ._transport import DEFAULT_TIMEOUT, CertSource
from .hanblue import DEFAULT_INTERVAL, AsyncHANblue
from .models import (
    EventCursor,
    HANblueInfo,
    MeterReading,
    RelayEvent,
    RelayGroup,
    RelayHarmonics,
    RelayInfo,
    RelayMode,
    RelayReading,
)
from .relay import COMMAND_TIMEOUT, MIN_INTERVAL, AsyncSmartRelay

__all__ = ["HANblue", "SmartRelay"]

_T = TypeVar("_T")
_S = TypeVar("_S", bound="_SyncClient")
_DONE = object()  # what _next() returns when a stream has ended
_WAKE = 0.25  # seconds: a waiting thread wakes this often, so Ctrl+C works everywhere (Windows too)


async def _next(stream: AsyncIterator[Any]) -> Any:
    try:
        return await stream.__anext__()
    except StopAsyncIteration:
        return _DONE


async def _cancel_others() -> None:
    """Cancel the loop's other tasks, the requests that other threads wait for, and let them end."""
    tasks = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


class _LoopThread:
    """An asyncio event loop in a daemon thread, started on first use."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    def _start(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                ready = threading.Event()

                def serve() -> None:
                    asyncio.set_event_loop(loop)
                    loop.call_soon(ready.set)
                    loop.run_forever()

                # A daemon thread: a client that is never closed doesn't keep the program running.
                thread = threading.Thread(target=serve, name=self._name, daemon=True)
                thread.start()
                ready.wait()
                self._loop, self._thread = loop, thread
            return self._loop

    def run(self, coroutine: Coroutine[Any, Any, _T]) -> _T:
        """Run a coroutine on the loop and wait for its result. Ctrl+C cancels it."""
        if threading.current_thread() is self._thread:
            coroutine.close()
            raise RuntimeError("A synchronous ion_lan client can't be used from its own event loop.")
        loop = self._start()
        future = asyncio.run_coroutine_threadsafe(coroutine, loop)
        closed = False  # by close() in another thread, which cancels what waits on the loop
        try:
            while True:
                try:
                    return future.result(timeout=_WAKE)
                except concurrent.futures.TimeoutError:
                    if future.done():  # the coroutine itself raised TimeoutError
                        raise
                    closed = self._loop is not loop
                except concurrent.futures.CancelledError:
                    closed = self._loop is not loop
                    if not closed:
                        raise
                if closed:
                    raise RuntimeError("The client was closed during the request.")
        except BaseException:
            if not closed:  # Ctrl+C while waiting, for example: stop the request too
                future.cancel()
            raise

    def run_if_running(self, coroutine: Coroutine[Any, Any, Any]) -> None:
        """Run a coroutine on the loop if the loop is running, without raising: for cleanup.
        It never starts a loop, so cleanup after close() doesn't start a thread again."""
        loop, thread = self._loop, self._thread
        if loop is None or thread is None or threading.current_thread() is thread:
            coroutine.close()
            return
        try:
            future = asyncio.run_coroutine_threadsafe(coroutine, loop)
        except RuntimeError:  # the loop closed meanwhile
            coroutine.close()
            return
        try:
            future.result(timeout=5)
        except Exception as exc:
            log.debug("Cleanup on the ion_lan event loop failed: %r", exc)

    def stop(self) -> None:
        """Stop the loop and its thread. A later run() starts new ones."""
        with self._lock:
            loop, thread = self._loop, self._thread
            self._loop = self._thread = None
        if loop is None or thread is None:
            return
        if threading.current_thread() is thread:  # called on the loop itself: it can't wait for itself
            loop.call_soon(loop.stop)
            return
        try:
            # First cancel what other threads still wait for, such as a stream between two
            # polls: an async generator that is still running can't be shut down.
            asyncio.run_coroutine_threadsafe(_cancel_others(), loop).result(timeout=5)
            asyncio.run_coroutine_threadsafe(loop.shutdown_asyncgens(), loop).result(timeout=5)
        except Exception as exc:
            log.debug("Closing the streams of an ion_lan client failed: %r", exc)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        if not thread.is_alive():
            loop.close()


def _shut_down(loop: _LoopThread, twin: AsyncClient) -> None:
    """Close the async client's connection, then stop its loop thread."""
    try:
        loop.run_if_running(twin.aclose())
    finally:
        loop.stop()


class _SyncClient:
    """Base of the synchronous clients. Private: use SmartRelay or HANblue."""

    _async: AsyncClient

    def __init__(self, twin: AsyncClient) -> None:
        self._async = twin
        self._loop = _LoopThread(f"ion-lan {twin.host}")
        # A client that is never closed is closed when it is garbage collected, or at exit.
        weakref.finalize(self, _shut_down, self._loop, twin)

    @property
    def host(self) -> str:
        """The device's address, without scheme or port."""
        return self._async.host

    @property
    def url(self) -> str:
        """The device's base URL. Until the first request has found out whether the
        device uses HTTPS, this is only the address."""
        return self._async.url

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.url!r})"

    def __enter__(self: _S) -> _S:
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the connection and stop the background thread. The next request starts them again."""
        _shut_down(self._loop, self._async)

    def _run(self, coroutine: Coroutine[Any, Any, _T]) -> _T:
        return self._loop.run(coroutine)

    def _stream(self, stream: AsyncIterator[_T]) -> Iterator[_T]:
        """The async stream as a plain iterator. Leaving the loop over it stops the stream."""
        try:
            while True:
                item = self._run(_next(stream))
                if item is _DONE:
                    return
                yield item
        finally:
            close = getattr(stream, "aclose", None)
            if close is not None:
                self._loop.run_if_running(close())


class SmartRelay(_SyncClient):
    """An iON Smart Relay on the local network, for code without asyncio::

        with SmartRelay("192.168.1.50") as relay:
            print(relay.read().channel(1).active_power, "W")
            relay.set_mode(RelayMode.MANUAL_OVERRIDE, 2)
            relay.turn_on(2)

    The same arguments and methods as AsyncSmartRelay, which documents them,
    without `await`. One client can be shared by several threads: it sends one
    request at a time. close() it, or use `with`, when done.
    """

    _async: AsyncSmartRelay

    def __init__(
        self,
        host: str,
        *,
        port: Optional[int] = None,
        https: Optional[bool] = None,
        passcode: Optional[str] = None,
        ca_cert: Optional[CertSource] = None,
        verify: bool = True,
        client_cert: Optional[CertSource] = None,
        client_key: Optional[CertSource] = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        super().__init__(
            AsyncSmartRelay(
                host, port=port, https=https, passcode=passcode, ca_cert=ca_cert, verify=verify,
                client_cert=client_cert, client_key=client_key, timeout=timeout,
            )
        )

    def info(self) -> RelayInfo:
        """The relay's serial number, firmware versions, network interfaces and clock."""
        return self._run(self._async.info())

    def read(self) -> RelayReading:
        """The live measurements of the four channels, and the state and mode of each relay group."""
        return self._run(self._async.read())

    def read_groups(self) -> Tuple[RelayGroup, ...]:
        """The relay groups that exist, with their state and mode, without the measurements."""
        return self._run(self._async.read_groups())

    def read_harmonics(self) -> RelayHarmonics:
        """The spectrum of each channel's voltage and current. See AsyncSmartRelay.read_harmonics()."""
        return self._run(self._async.read_harmonics())

    def turn_on(self, *groups: int, timeout: float = COMMAND_TIMEOUT) -> RelayReading:
        """Switch relay groups on (none given: every group) and wait until the relay
        reports them on. Returns a reading. See AsyncSmartRelay.turn_on()."""
        return self._run(self._async.turn_on(*groups, timeout=timeout))

    def turn_off(self, *groups: int, timeout: float = COMMAND_TIMEOUT) -> RelayReading:
        """Switch relay groups off (none given: every group) and wait until the relay
        reports them off. Returns a reading. See AsyncSmartRelay.turn_on()."""
        return self._run(self._async.turn_off(*groups, timeout=timeout))

    def switch(self, states: Mapping[int, bool], *, timeout: float = COMMAND_TIMEOUT) -> RelayReading:
        """Switch several groups at once, some on and some off: switch({1: True, 2: False})."""
        return self._run(self._async.switch(states, timeout=timeout))

    def set_mode(
        self, mode: Union[RelayMode, str], *groups: int, timeout: float = COMMAND_TIMEOUT
    ) -> RelayReading:
        """Give relay groups (none given: every group) a mode: SCHEDULE, MANUAL_OVERRIDE
        (switch commands; also releases a locked group) or MANAGED. Waits until the relay
        reports it, and returns a reading. See AsyncSmartRelay.set_mode()."""
        return self._run(self._async.set_mode(mode, *groups, timeout=timeout))

    def upload_https_certificate(
        self, cert: CertSource, key: CertSource, ca: Optional[CertSource] = None
    ) -> None:
        """Not available yet: raises NotSupportedError. See AsyncSmartRelay.upload_https_certificate()."""
        self._run(self._async.upload_https_certificate(cert, key, ca))

    def https_certificate(self) -> Any:
        """Not available yet: raises NotSupportedError. See AsyncSmartRelay.https_certificate()."""
        return self._run(self._async.https_certificate())

    def reset_https_certificate(self) -> None:
        """Not available yet: raises NotSupportedError. See AsyncSmartRelay.reset_https_certificate()."""
        self._run(self._async.reset_https_certificate())

    def upload_mqtt_certificate(
        self, cert: CertSource, key: CertSource, ca: Optional[CertSource] = None
    ) -> None:
        """Not available yet: raises NotSupportedError. See AsyncSmartRelay.upload_mqtt_certificate()."""
        self._run(self._async.upload_mqtt_certificate(cert, key, ca))

    def watch(self, interval: float = MIN_INTERVAL, *, retry: bool = True) -> Iterator[RelayReading]:
        """Yield a reading every `interval` seconds (at least 3), for as long as the
        loop runs. Leaving the loop stops it. See AsyncSmartRelay.watch()."""
        return self._stream(self._async.watch(interval, retry=retry))

    def events(
        self, start: Optional[EventCursor] = None, interval: float = MIN_INTERVAL, *, retry: bool = True
    ) -> Iterator[RelayEvent]:
        """Yield the relay's events as they happen: RelayChanged, PowerQualityEvent and
        DeviceEvent. Pass an event's cursor as `start` to resume after it. Leaving the
        loop stops it. See AsyncSmartRelay.events()."""
        return self._stream(self._async.events(start, interval, retry=retry))


class HANblue(_SyncClient):
    """A HANblue meter reader on the local network, for code without asyncio::

        with HANblue("192.168.1.60") as hanblue:
            print(hanblue.read().active_power, "W")

    The same arguments and methods as AsyncHANblue, which documents them,
    without `await`. close() it, or use `with`, when done.
    """

    _async: AsyncHANblue

    def __init__(self, host: str, *, port: Optional[int] = None, timeout: float = DEFAULT_TIMEOUT) -> None:
        super().__init__(AsyncHANblue(host, port=port, timeout=timeout))

    def read(self) -> MeterReading:
        """The meter's latest reading. NoDataError until the HANblue has read the meter."""
        return self._run(self._async.read())

    def info(self) -> HANblueInfo:
        """The HANblue's cloud ID, its cloud link and how often it reads the meter."""
        return self._run(self._async.info())

    def watch(self, interval: float = DEFAULT_INTERVAL, *, retry: bool = True) -> Iterator[MeterReading]:
        """Yield each new meter reading, checking every `interval` seconds (at least 10).
        Leaving the loop stops it. See AsyncHANblue.watch()."""
        return self._stream(self._async.watch(interval, retry=retry))
