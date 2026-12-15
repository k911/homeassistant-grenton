"""Send CLU datagrams and route replies and subscription notifications."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from time import monotonic
from typing import TYPE_CHECKING, cast

from ...state import (
    GrentonCluStateAttributeKey,
    GrentonCluStateVariableKey,
    GrentonValue,
)
from .clu_health import CluConnectionHealth
from .clu_messages import (
    GrentonCluApiClientDestroyRequest,
    GrentonCluApiClientRegisterRequest,
    GrentonCluApiClientReportNotification,
    GrentonCluApiFetchValuesRequest,
    GrentonCluApiGetValueRequest,
    GrentonCluApiMessageParser,
    GrentonCluApiPingRequest,
    GrentonCluApiRequest,
)

if TYPE_CHECKING:
    from .clu import GrentonCluApi, _SubscriptionGroup

_LOGGER = logging.getLogger(__name__)
MIN_SEND_INTERVAL = 0.02

StateKey = GrentonCluStateVariableKey | GrentonCluStateAttributeKey


def _diagnostic_targets(keys: Sequence[StateKey]) -> list[str]:
    """Identify a batch without logging its state values or a long key list."""
    targets = [
        f"{key.object_name}.{key.name}"
        if isinstance(key, GrentonCluStateAttributeKey)
        else f"var:{key.name}"
        for key in keys[:3]
    ]
    if len(keys) > 3:
        targets.append(f"+{len(keys) - 3} more")
    return targets


class GrentonCluApiProtocol(asyncio.DatagramProtocol):
    """One owned UDP endpoint, its reply waiters and notification tasks."""

    def __init__(self, api: GrentonCluApi, *, report_listener: bool = False):
        self.api = api
        self.report_listener = report_listener
        self._generation = api._generation
        self.transport: asyncio.DatagramTransport | None = None
        self._pending: dict[str, asyncio.Future[str]] = {}
        self._response_timeout = 5.0
        self.health = CluConnectionHealth()
        self._local_address = "unbound"
        self._sent_requests = 0
        self._received_replies = 0
        self._received_reports = 0
        self._received_report_datagrams = 0
        self._discarded_packets: Counter[str] = Counter()
        self._last_udp_error: str | None = None
        self._last_udp_error_at: float | None = None
        self.closed = False
        self._report_tasks: set[asyncio.Task] = set()
        self.subscription_keys: list[StateKey] | None = None
        self.subscription_callback: (
            Callable[[list[GrentonValue]], Awaitable[None]] | None
        ) = None

    def diagnostic_context(self) -> str:
        """Identify this socket even if another socket still receives replies."""
        role = "reports" if self.report_listener else "control"
        discarded = (
            ",".join(
                f"{reason}:{count}" for reason, count in self._discarded_packets.items()
            )
            or "none"
        )
        pending = sum(not future.done() for future in self._pending.values())
        udp_error = self._last_udp_error or "none"
        if self._last_udp_error_at is not None:
            udp_error += (
                f" ({max(0.0, monotonic() - self._last_udp_error_at):.1f}s ago)"
            )
        return (
            f"endpoint={role}; local={self._local_address}; active={self.active}; "
            f"last_endpoint_response={self.health.describe_last_response()}; "
            f"sent={self._sent_requests}, replies={self._received_replies}, reports={self._received_reports}, "
            f"endpoint_timeouts={self.health.request_timeouts}, pending={pending}; "
            f"discarded={discarded}; last_udp_error={udp_error}; "
            f"{self.api.diagnostic_context()}"
        )

    def _record_response(self) -> None:
        self.health.record_response()
        self.api.health.record_response()

    @property
    def active(self) -> bool:
        """A detached socket cannot resume when the same API reconnects."""
        return (
            not self.closed
            and not self.api._closed
            and self._generation == self.api._generation
        )

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        if not self.active:
            transport.close()
            return
        self.transport = cast(asyncio.DatagramTransport, transport)
        address = transport.get_extra_info("sockname")
        if isinstance(address, tuple) and len(address) >= 2:
            self._local_address = f"{address[0]}:{address[1]}"
        _LOGGER.debug("[%s] UDP connection established", self.api.clu.name)

    def close(self) -> None:
        """Stop dispatch synchronously, including before connection_lost runs."""
        if self.closed:
            return
        self.closed = True
        self.subscription_callback = None
        transport, self.transport = self.transport, None
        futures, self._pending = list(self._pending.values()), {}
        for future in futures:
            if not future.done():
                future.set_exception(
                    ConnectionError(
                        f"UDP connection closed for CLU {self.api.clu.name}"
                    )
                )
        for task in self._report_tasks:
            if task is not asyncio.current_task():
                task.cancel()
        if transport is not None:
            transport.close()

    async def wait_closed(self) -> None:
        tasks = [
            task for task in self._report_tasks if task is not asyncio.current_task()
        ]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if addr != (self.api.clu.ip, self.api.clu.port):
            self._discarded_packets["wrong_peer"] += 1
            _LOGGER.debug(
                "[%s] Ignoring datagram from unexpected peer %s", self.api.clu.id, addr
            )
            return
        self._handle_incoming_data(data)

    def _handle_incoming_data(self, data: bytes) -> None:
        if not self.active:
            return
        decrypted = self.api.cipher.decrypt(data)
        if decrypted is None:
            self._discarded_packets["decryption"] += 1
            _LOGGER.warning(
                "[%s] Failed to decrypt CLU message; %s",
                self.api.log_identity,
                self.diagnostic_context(),
            )
            return
        try:
            # PKCS7 padding was removed by the cipher. A direct get reply is
            # an unquoted scalar, so trailing whitespace belongs to its value.
            plaintext = decrypted.decode()
        except UnicodeDecodeError:
            self._discarded_packets["encoding"] += 1
            _LOGGER.warning(
                "[%s] Failed to decode CLU message; %s",
                self.api.log_identity,
                self.diagnostic_context(),
            )
            return
        self._process_response(plaintext)

    def _report_values(self, wire_message: str) -> list[GrentonValue]:
        notification = GrentonCluApiClientReportNotification(
            wire_message, self.subscription_keys, self.api.clu, self.api.text_value_keys
        )
        if self.subscription_keys is not None and len(notification.values) != len(
            self.subscription_keys
        ):
            raise ValueError("Incomplete subscription report")
        return notification.values

    async def _deliver_report(self, values: list[GrentonValue]) -> None:
        try:
            if self.active and self.subscription_callback is not None:
                await self.subscription_callback(values)
        except Exception as error:  # noqa: BLE001 - a bad consumer must not break other reports
            _LOGGER.error(
                "[%s] Could not process subscription report: %s", self.api.clu.id, error
            )

    async def _deliver_group_report(
        self, group: _SubscriptionGroup, values: list[GrentonValue]
    ) -> None:
        try:
            if self.active:
                await self.api._deliver_group_report(self, group, values)
        except Exception as error:  # noqa: BLE001 - one consumer must not stop reports
            _LOGGER.error(
                "[%s] Could not process subscription report: %s",
                self.api.log_identity,
                error,
            )

    def _process_response(self, wire_message: str) -> None:
        if not self.active:
            return
        response = GrentonCluApiMessageParser.parse_response(wire_message)
        if response is None:
            self._discarded_packets["invalid_message"] += 1
            _LOGGER.debug("[%s] Received unsupported message", self.api.clu.name)
            return
        message_id = response.msg_id
        _LOGGER.debug(
            "[%s] Received CLU %s (%d characters)",
            self.api.clu.name,
            "report" if response.is_client_report else "reply",
            len(wire_message),
        )
        future = self._pending.pop(message_id, None)
        if future is not None and not future.done():
            self._received_replies += 1
            self._record_response()
            future.set_result(wire_message)
            return
        if not response.is_client_report:
            self._discarded_packets["unmatched_reply"] += 1
            return
        self._received_report_datagrams += 1
        group: _SubscriptionGroup | None = None
        try:
            if self.report_listener:
                header = response.payload.split(":", 2)
                try:
                    subscription_id = int(header[1])
                except (ValueError, IndexError):
                    raise ValueError("Invalid clientReport subscription ID") from None
                group = self.api._groups_by_id.get(subscription_id)
                if group is None or not group.registered:
                    reason = (
                        "retired_subscription"
                        if subscription_id in self.api._used_subscription_ids
                        else "unknown_subscription"
                    )
                    self._discarded_packets[reason] += 1
                    return
                notification = GrentonCluApiClientReportNotification(
                    wire_message, group.keys, self.api.clu, self.api.text_value_keys
                )
                values = notification.values
                if len(values) != len(group.keys):
                    raise ValueError("Incomplete subscription report")
            else:
                if self.subscription_callback is None:
                    self._discarded_packets["unmatched_reply"] += 1
                    return
                values = self._report_values(wire_message)
        except ValueError as error:
            self._discarded_packets["invalid_report"] += 1
            _LOGGER.error(
                "[%s] Failed to parse client report: %s; %s",
                self.api.log_identity,
                error,
                self.diagnostic_context(),
            )
            return
        task = asyncio.create_task(
            self._deliver_group_report(group, values)
            if group is not None
            else self._deliver_report(values)
        )
        self._received_reports += 1
        self._record_response()
        self._report_tasks.add(task)
        task.add_done_callback(self._report_tasks.discard)

    def _can_send(self, request: GrentonCluApiRequest) -> bool:
        return (
            self.active
            and self.transport is not None
            and (
                not self.api._closing
                or isinstance(request, GrentonCluApiClientDestroyRequest)
            )
        )

    def _is_large_read(self, request: GrentonCluApiRequest) -> bool:
        return isinstance(
            request, (GrentonCluApiFetchValuesRequest, GrentonCluApiGetValueRequest)
        ) and (not self.api.large_value_keys.isdisjoint(request.keys))

    async def send_request(self, request: GrentonCluApiRequest) -> str | None:
        """Pace requests and keep large reads exclusive until their reply."""
        if not self._can_send(request):
            return None
        queued_at = asyncio.get_running_loop().time()
        async with self.api._request_gate.access(
            exclusive=self._is_large_read(request)
        ):
            return await self._send_request(request, queued_at)

    async def _send_request(
        self, request: GrentonCluApiRequest, queued_at: float
    ) -> str | None:
        if not self._can_send(request):
            return None
        msg_id = request.msg_id
        encrypted = self.api.cipher.encrypt(request.raw.encode())
        if encrypted is None:
            _LOGGER.error(
                "[%s][%s] Failed to encrypt request; %s",
                self.api.log_identity,
                msg_id,
                self.diagnostic_context(),
            )
            return None
        future: asyncio.Future[str] | None = None
        loop = asyncio.get_running_loop()
        sent_at: float | None = None
        reports_at_send = self._received_reports
        replies_at_send = self._received_replies
        other_requests_at_send = 0
        try:
            async with self.api._send_lock:
                delay = self.api._next_send_at - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                transport = self.transport
                if not self._can_send(request) or transport is None:
                    return None
                if msg_id in self._pending:
                    _LOGGER.warning(
                        "[%s][%s] Duplicate in-flight request ID; %s",
                        self.api.log_identity,
                        msg_id,
                        self.diagnostic_context(),
                    )
                    return None
                # Do not accept stale replies while waiting for the send gate.
                reports_at_send = self._received_reports
                replies_at_send = self._received_replies
                other_requests_at_send = sum(
                    not pending.done() for pending in self._pending.values()
                )
                future = loop.create_future()
                self._pending[msg_id] = future
                transport.sendto(encrypted, (self.api.clu.ip, self.api.clu.port))
                self._sent_requests += 1
                sent_at = loop.time()
                self.api._next_send_at = loop.time() + MIN_SEND_INTERVAL
            _LOGGER.debug(
                "[%s][%s] Sent %s (%d bytes)",
                self.api.clu.name,
                msg_id,
                type(request).__name__,
                len(encrypted),
            )
            return await asyncio.wait_for(future, timeout=self._response_timeout)
        except TimeoutError:
            self.api.health.request_timeouts += 1
            self.health.request_timeouts += 1
            if isinstance(
                request, (GrentonCluApiFetchValuesRequest, GrentonCluApiGetValueRequest)
            ):
                large = self._is_large_read(request)
                operation = (
                    f"{'large' if large else 'slow'} read ({len(request.keys)} keys)"
                )
                method = (
                    "get"
                    if isinstance(request, GrentonCluApiGetValueRequest)
                    else "fetchValues"
                )
                operation += (
                    f" [method={method}, large={large}, "
                    f"targets={_diagnostic_targets(request.keys)!r}]"
                )
            elif isinstance(request, GrentonCluApiClientRegisterRequest):
                operation = (
                    f"subscription registration ({len(request.keys)} keys) "
                    f"[subscription_id={request.subscription_id}, "
                    f"targets={_diagnostic_targets(request.keys)!r}]"
                )
            elif isinstance(request, GrentonCluApiClientDestroyRequest):
                operation = "subscription destruction"
            elif isinstance(request, GrentonCluApiPingRequest):
                operation = "ping"
            else:
                operation = "action write"
            _LOGGER.warning(
                "[%s][%s] Request timeout during %s after %.2fs "
                "(limit=%.2fs, queued=%.3fs); reports_during_wait=%d, "
                "other_replies_during_wait=%d, other_requests_in_flight_at_send=%d; %s",
                self.api.log_identity,
                msg_id,
                operation,
                loop.time() - sent_at if sent_at is not None else 0,
                self._response_timeout,
                sent_at - queued_at if sent_at is not None else loop.time() - queued_at,
                self._received_reports - reports_at_send,
                self._received_replies - replies_at_send,
                other_requests_at_send,
                self.diagnostic_context(),
            )
            return None
        except (ConnectionError, asyncio.CancelledError):
            raise
        except Exception as error:  # noqa: BLE001 - contain transport errors; never replay writes
            _LOGGER.error(
                "[%s][%s] Failed to send request: %s: %s; %s",
                self.api.log_identity,
                msg_id,
                type(error).__name__,
                error,
                self.diagnostic_context(),
            )
            return None
        finally:
            if future is not None:
                if self._pending.get(msg_id) is future:
                    self._pending.pop(msg_id)
                if not future.done():
                    future.cancel()
                elif not future.cancelled():
                    # A close during send/pacing can fail the waiter before it
                    # is awaited. Always retrieve its exception during cleanup.
                    future.exception()

    def error_received(self, exc: Exception) -> None:
        self._last_udp_error = f"{type(exc).__name__}: {exc}"
        self._last_udp_error_at = monotonic()
        _LOGGER.error(
            "[%s] UDP error: %s; %s",
            self.api.log_identity,
            self._last_udp_error,
            self.diagnostic_context(),
        )

    def connection_lost(self, exc: Exception | None) -> None:
        self.transport = None
        self.close()
        if exc:
            self._last_udp_error = f"{type(exc).__name__}: {exc}"
            self._last_udp_error_at = monotonic()
            _LOGGER.error(
                "[%s] UDP connection lost: %s; %s",
                self.api.log_identity,
                self._last_udp_error,
                self.diagnostic_context(),
            )
        else:
            _LOGGER.debug("[%s] UDP connection closed", self.api.clu.name)
