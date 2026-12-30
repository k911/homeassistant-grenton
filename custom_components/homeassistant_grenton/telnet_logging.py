"""Opt-in CLU Telnet sessions and forwarding to Home Assistant logging."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Literal

from homeassistant.exceptions import HomeAssistantError

from .domain.api.telnet import TelnetSessionRejected, stream_logs
from .domain.clu import GrentonClu
from .domain.device_types import attribute_index

_LOGGER = logging.getLogger(__name__)
LOG_LOGGER_NAME = f"{__package__}.clu_logs"
_CLU_LOGGER = logging.getLogger(LOG_LOGGER_NAME)
MAX_LINE_LENGTH = 4096
DEBUG_RECOVERY_TIMEOUT = 60
DEBUG_RETRY_INTERVAL = 2
_SEVERITY = re.compile(
    r"^(?:(?:\d{4}-\d{2}-\d{2} )?\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s+)?"
    r"\[(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)\](?:\s|$)"
)
_LOG_USERS: set[object] = set()
_PREVIOUS_LOG_LEVEL = logging.NOTSET


def _enable_logger(owner: object) -> None:
    """Show all native levels only while at least one session owns the logger."""
    global _PREVIOUS_LOG_LEVEL
    if not _LOG_USERS:
        _PREVIOUS_LOG_LEVEL = _CLU_LOGGER.level
        _CLU_LOGGER.setLevel(logging.DEBUG)
    _LOG_USERS.add(owner)


def _release_logger(owner: object) -> None:
    _LOG_USERS.discard(owner)
    if not _LOG_USERS and _CLU_LOGGER.level == logging.DEBUG:
        _CLU_LOGGER.setLevel(_PREVIOUS_LOG_LEVEL)


class CluLogLines:
    """Reassemble UTF-8 text chunks with bounded memory and one record per line."""

    def __init__(self, clu: GrentonClu) -> None:
        self.clu = clu
        self.pending = ""

    def feed(self, text: str) -> None:
        for character in text:
            if character in "\r\n":
                self.flush()
            elif character == "\t" or character.isprintable():
                self.pending += character
                if len(self.pending) >= MAX_LINE_LENGTH:
                    self.flush()

    def flush(self) -> None:
        if line := self.pending:
            self.pending = ""
            match = _SEVERITY.match(line)
            level = getattr(logging, match[1]) if match else logging.INFO
            _CLU_LOGGER.log(level, "[%s / %s] %s", self.clu.name, self.clu.id, line)


class CluTelnetLogging:
    """Keep capture enabled through brief interruptions of an established stream."""

    def __init__(
        self,
        clus: list[GrentonClu],
        prepare_capture: Callable[[str, bool], Awaitable[None]],
        notify: Callable[[str], None],
    ) -> None:
        self.clus = {clu.id: clu for clu in clus}
        self.prepare_capture = prepare_capture
        self.notify = notify
        self._locks = {clu.id: asyncio.Lock() for clu in clus}
        self._tasks: dict[str, asyncio.Task] = {}
        self._status: dict[str, Literal["connected", "reconnecting"]] = {}
        self._stopping = False

    def is_on(self, clu_id: str) -> bool:
        return clu_id in self._status

    def is_reconnecting(self, clu_id: str) -> bool:
        return self._status.get(clu_id) == "reconnecting"

    async def async_start(self, clu_id: str) -> None:
        async with self._locks[clu_id]:
            if self._stopping:
                raise HomeAssistantError("Grenton is shutting down")
            if self.is_on(clu_id):
                return
            clu = self.clus[clu_id]
            if attribute_index(clu.device_type, "TelnetLogLevel") is None:
                raise HomeAssistantError(
                    f"CLU {clu.name} does not support Telnet logging"
                )
            ready = asyncio.get_running_loop().create_future()
            task = asyncio.create_task(self._listen(clu, ready))
            self._tasks[clu_id] = task

            def finished(done: asyncio.Task) -> None:
                if self._tasks.get(clu_id) is done:
                    self._tasks.pop(clu_id)
                # A task cancelled before its first step never runs its finally block.
                if not ready.done():
                    if done.cancelled():
                        ready.cancel()
                    else:
                        ready.set_exception(
                            done.exception()
                            or TelnetSessionRejected("session ended during startup")
                        )

            task.add_done_callback(finished)
            try:
                await asyncio.shield(ready)
                if not self.is_on(clu_id):
                    raise TelnetSessionRejected("connection closed during startup")
            except asyncio.CancelledError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                # Retrieve a possible startup failure even if the caller was cancelled.
                if ready.done() and not ready.cancelled():
                    ready.exception()
                raise
            except Exception as error:
                await asyncio.gather(task, return_exceptions=True)
                detail = str(error) or type(error).__name__
                message = f"Could not start Telnet logging for {clu.name}: {detail}"
                if isinstance(error, (OSError, TimeoutError)):
                    message += (
                        ". Only one Telnet connection per CLU is supported; stop logging "
                        "in Object Manager or close the other Telnet client and try again."
                    )
                _LOGGER.warning(message)
                raise HomeAssistantError(message) from error

    async def _listen(self, clu: GrentonClu, ready: asyncio.Future) -> None:
        loop = asyncio.get_running_loop()
        deadline: float | None = None
        timeout: asyncio.Timeout

        def accepted() -> None:
            nonlocal deadline
            timeout.reschedule(None)
            if deadline is not None:
                _LOGGER.info("[%s] Telnet logging resumed", clu.name)
            deadline = None
            self._status[clu.id] = "connected"
            if not ready.done():
                ready.set_result(None)
            self.notify(clu.id)

        try:
            while True:
                timeout = asyncio.timeout_at(deadline)
                try:
                    async with timeout:
                        if deadline is not None:
                            await asyncio.sleep(DEBUG_RETRY_INTERVAL)
                        await self.prepare_capture(clu.id, deadline is not None)
                        await self._stream(clu, accepted)
                        raise ConnectionError("CLU closed the Telnet stream")
                except (OSError, HomeAssistantError) as error:
                    if not ready.done():
                        raise
                    if timeout.expired():
                        _LOGGER.warning(
                            "[%s] Telnet logging did not reconnect within %s seconds. "
                            "Check for another Telnet listener and enable capture again.",
                            clu.name,
                            DEBUG_RECOVERY_TIMEOUT,
                        )
                        return
                    if deadline is None:
                        deadline = loop.time() + DEBUG_RECOVERY_TIMEOUT
                        self._status[clu.id] = "reconnecting"
                        _LOGGER.warning(
                            "[%s] Telnet logging disconnected: %s. Retrying for up to %s seconds.",
                            clu.name,
                            error,
                            DEBUG_RECOVERY_TIMEOUT,
                        )
                        self.notify(clu.id)
        except Exception as error:  # noqa: BLE001 - contain background failures
            if not ready.done():
                ready.set_exception(error)
            else:
                _LOGGER.exception("[%s] Telnet logging stopped", clu.name)
        finally:
            self._status.pop(clu.id, None)
            if not ready.done():
                ready.cancel()
            self.notify(clu.id)

    async def _stream(self, clu: GrentonClu, accepted: Callable[[], None]) -> None:
        lines = CluLogLines(clu)
        owner = object()
        connected = False

        def on_connected() -> None:
            nonlocal connected
            connected = True
            _enable_logger(owner)
            accepted()

        try:
            await stream_logs(clu.ip, emit=lines.feed, on_connected=on_connected)
        finally:
            lines.flush()
            if connected:
                _release_logger(owner)

    async def async_stop(self, clu_id: str) -> None:
        if task := self._tasks.get(clu_id):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def async_shutdown(self) -> None:
        self._stopping = True
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
