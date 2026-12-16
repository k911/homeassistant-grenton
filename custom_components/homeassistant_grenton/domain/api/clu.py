from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass

from ...clu_settings import DEFAULT_SUBSCRIPTION_ID, validate_subscription_id
from ...state import (
    MISSING_STATE,
    GrentonCluStateAttributeKey,
    GrentonRegistrationValue,
    GrentonValue,
)
from ..action import GrentonAction
from ..cipher import GrentonCipher
from ..clu import GrentonClu
from ..encryption import GrentonEncryption
from .clu_health import CluConnectionHealth
from .clu_messages import (
    GrentonCluApiActionRequest,
    GrentonCluApiClientDestroyRequest,
    GrentonCluApiClientDestroyResponse,
    GrentonCluApiClientRegisterRequest,
    GrentonCluApiClientRegisterResponse,
    GrentonCluApiFetchValuesRequest,
    GrentonCluApiFetchValuesResponse,
    GrentonCluApiGetValueRequest,
    GrentonCluApiGetValueResponse,
    GrentonCluApiPingRequest,
)
from .clu_transport import GrentonCluApiProtocol, StateKey

_LOGGER = logging.getLogger(__name__)

# A conservative key budget, not a firmware limit on UDP datagram size.
MAX_KEYS_PER_REGISTER = 30
# Client policy, not a firmware maximum; AES-CBC always adds PKCS#7 padding.
MAX_STATE_REQUEST_BYTES = 1200
SUBSCRIPTION_CLEANUP_TIMEOUT = 2.0
MAX_SUBSCRIPTION_ID = 65535
REPORT_BIND_ATTEMPTS = 8

class _RequestGate:
    """Ordinary requests may overlap; a large read runs on its own.

    Holding the FIFO turnstile while waiting for active requests to finish
    prevents later pings or writes from overtaking a queued large read.
    """

    def __init__(self) -> None:
        self._turnstile = asyncio.Lock()
        self._active = 0
        self._idle = asyncio.Event()
        self._idle.set()

    @asynccontextmanager
    async def access(self, *, exclusive: bool) -> AsyncIterator[None]:
        if exclusive:
            async with self._turnstile:
                await self._idle.wait()
                yield
            return
        async with self._turnstile:
            self._active += 1
            self._idle.clear()
        try:
            yield
        finally:
            # No await between decrementing and waking the exclusive waiter:
            # cancellation cannot leave the gate permanently occupied.
            self._active -= 1
            if not self._active:
                self._idle.set()


@dataclass
class _SubscriptionGroup:
    """Keys belonging to one identity on the shared report listener.

    registered tracks a request that may have reached the CLU, even if its reply
    was lost. confirmed records a validated registration reply.
    """

    keys: list[StateKey]
    subscription_id: int
    registered: bool = False
    confirmed: bool = False
    report_address: tuple[str, int] | None = None


class GrentonCluApi:
    """One control socket and one shared notification listener per CLU."""

    def __init__(
        self,
        clu: GrentonClu,
        encryption: GrentonEncryption,
        *,
        health: CluConnectionHealth | None = None,
        subscription_id: int = DEFAULT_SUBSCRIPTION_ID,
    ):
        self.clu = clu
        self.encryption = encryption
        self.cipher = GrentonCipher(encryption)
        self.health = health if health is not None else CluConnectionHealth()
        self._subscription_id = validate_subscription_id(subscription_id)
        self._group_base_id = self._subscription_id
        self._next_subscription_id = self._subscription_id
        self._used_subscription_ids: set[int] = set()
        self._report_address_history: set[tuple[str, int]] = set()
        self._rebase_requested = False
        self._action_lock = asyncio.Lock()
        self._request_gate = _RequestGate()
        self._send_lock = asyncio.Lock()
        self._next_send_at = 0.0
        self._connect_lock = asyncio.Lock()
        self._disconnect_lock = asyncio.Lock()
        self._registration_lock = asyncio.Lock()
        self._registration_waiters = 0
        self._registrations_idle = asyncio.Event()
        self._registrations_idle.set()
        self._generation = 0
        self._opening_protocols: set[GrentonCluApiProtocol] = set()
        self.large_value_keys: set[StateKey] = set()
        self.text_value_keys: set[StateKey] = set()
        self._oversized_state_keys: set[StateKey] = set()
        self._closed = False
        self._closing = False
        self._closing_callbacks: set[asyncio.Task] = set()

        self.transport: asyncio.DatagramTransport | None = None
        self.protocol: GrentonCluApiProtocol | None = None
        self.report_transport: asyncio.DatagramTransport | None = None
        self.report_protocol: GrentonCluApiProtocol | None = None
        self._report_address: tuple[str, int] | None = None
        self._groups: list[_SubscriptionGroup] = []
        self._groups_by_id: dict[int, _SubscriptionGroup] = {}
        self._retired_groups: dict[int, _SubscriptionGroup] = {}
        self.last_ping_summary = "no completed ping cycle"
        self.on_subscription_report: (
            Callable[[list[StateKey], list[GrentonValue]], Awaitable[None]] | None
        ) = None

    @property
    def subscription_id(self) -> int:
        """First identity to allocate when this CLU's groups are created."""
        return self._subscription_id

    async def async_set_subscription_id(self, value: int) -> None:
        value = validate_subscription_id(value)
        async with self._registration_lock:
            if self._subscription_id != value:
                self._subscription_id = value
                self._rebase_requested = True

    @property
    def subscription_count(self) -> int:
        """Count confirmed groups on the current report listener."""
        if self.report_protocol is None or not self.report_protocol.active:
            return 0
        return sum(group.confirmed for group in self._groups)

    @property
    def log_identity(self) -> str:
        return f"{self.clu.name}/{self.clu.id}"

    def diagnostic_context(self) -> str:
        return (
            f"remote={self.clu.ip}:{self.clu.port}; "
            f"subscriptions={self.subscription_count}/{len(self._groups)} ready; "
            f"pending_removals={len(self._retired_groups)}; "
            f"last_clu_response={self.health.describe_last_response()}; "
            f"total_timeouts={self.health.request_timeouts}; "
            f"read_busy={self._registration_lock.locked()}; "
            f"action_busy={self._action_lock.locked()}"
        )

    def _current(self, generation: int) -> bool:
        return not self._closed and not self._closing and generation == self._generation

    async def connect(self) -> bool:
        """Connect UDP locally so its selected route supplies our report IP."""
        generation = self._generation
        async with self._connect_lock:
            if self._closing or generation != self._generation:
                return False
            if (
                self.transport is not None
                and self.protocol is not None
                and self.protocol.active
            ):
                return True
            await self._close_socket(self.transport, self.protocol)
            if self._closing or generation != self._generation:
                return False
            self.transport = None
            self._closed = False
            protocol = GrentonCluApiProtocol(self)
            self.protocol = protocol
            self._opening_protocols.add(protocol)
            try:
                (
                    transport,
                    _,
                ) = await asyncio.get_running_loop().create_datagram_endpoint(
                    lambda: protocol,
                    local_addr=("0.0.0.0", 0),
                    remote_addr=(self.clu.ip, self.clu.port),
                )
                if protocol.transport is None and not protocol.closed:
                    protocol.connection_made(transport)
                if not self._current(generation) or protocol.closed:
                    await self._close_socket(transport, protocol)
                    if self.protocol is protocol:
                        self.protocol = None
                    return False
                self.transport = transport
                _LOGGER.debug("[%s] Opened control UDP socket", self.log_identity)
                return True
            except BaseException as error:
                await self._close_socket(protocol.transport, protocol)
                if self.protocol is protocol:
                    self.protocol = None
                if not isinstance(error, Exception):
                    raise
                _LOGGER.error(
                    "[%s] Failed to open control UDP socket: %s",
                    self.log_identity,
                    error,
                )
                return False
            finally:
                self._opening_protocols.discard(protocol)

    @staticmethod
    def _stop_socket(transport, protocol) -> GrentonCluApiProtocol | None:
        owned = None
        if isinstance(protocol, GrentonCluApiProtocol):
            owned = protocol.transport
            protocol.close()
        if (
            transport is not None
            and transport is not owned
            and not transport.is_closing()
        ):
            transport.close()
        return protocol if isinstance(protocol, GrentonCluApiProtocol) else None

    @staticmethod
    async def _close_socket(transport, protocol) -> None:
        if owned := GrentonCluApi._stop_socket(transport, protocol):
            await owned.wait_closed()

    async def _close_sockets(self, sockets) -> None:
        protocols = set()
        # Close every local port synchronously before awaiting callback cleanup.
        for transport, protocol in sockets:
            try:
                if owned := self._stop_socket(transport, protocol):
                    protocols.add(owned)
            except Exception as error:  # noqa: BLE001 - still close the other ports
                _LOGGER.error(
                    "[%s] Error closing UDP socket: %s", self.log_identity, error
                )
        for protocol in protocols:
            await protocol.wait_closed()

    def _retire_groups(self) -> None:
        for group in self._groups:
            group.confirmed = False
            if group.registered:
                self._retired_groups[group.subscription_id] = group
        self._groups = []
        self._groups_by_id.clear()

    async def _cleanup_retired_groups(self) -> bool:
        """Bound the entire cleanup attempt, not each individual request."""
        if not self._retired_groups:
            return True
        protocol = self.protocol
        if protocol is None or not protocol.active:
            return False
        try:
            async with asyncio.timeout(SUBSCRIPTION_CLEANUP_TIMEOUT):
                for group in list(self._retired_groups.values()):
                    if group.report_address is None:
                        continue
                    report_ip, report_port = group.report_address
                    try:
                        wire = await protocol.send_request(
                            GrentonCluApiClientDestroyRequest(
                                group.subscription_id,
                                report_ip=report_ip,
                                report_port=report_port,
                            )
                        )
                        if wire is None:
                            continue
                        GrentonCluApiClientDestroyResponse(wire, group.subscription_id)
                    except (ConnectionError, ValueError):
                        continue
                    if self._retired_groups.get(group.subscription_id) is group:
                        self._retired_groups.pop(group.subscription_id)
        except TimeoutError:
            pass
        if self._retired_groups:
            _LOGGER.warning(
                "[%s] Removal of %d owned subscription(s) is unconfirmed",
                self.log_identity,
                len(self._retired_groups),
            )
        return not self._retired_groups

    async def _close_report_listener(self) -> None:
        transport, protocol = self.report_transport, self.report_protocol
        self.report_transport = self.report_protocol = None
        self._report_address = None
        await self._close_socket(transport, protocol)

    async def disconnect(self) -> None:
        """Best-effort remote cleanup, then always close our local UDP ports."""
        # A callback cancelled by an existing disconnect must not wait for it.
        if self._closing and asyncio.current_task() in self._closing_callbacks:
            return
        async with self._disconnect_lock:
            if (
                self._closed
                and self.transport is None
                and self.report_transport is None
            ):
                return
            self._closing = True
            self._closing_callbacks = {
                task
                for protocol in (self.protocol, self.report_protocol)
                if protocol is not None
                for task in getattr(protocol, "_report_tasks", ())
            }
            self.on_subscription_report = None
            self._retire_groups()
            try:
                await self._cleanup_retired_groups()
            finally:
                self._closed = True
                self._generation += 1
                sockets = [
                    (self.transport, self.protocol),
                    (self.report_transport, self.report_protocol),
                    *((item.transport, item) for item in self._opening_protocols),
                ]
                self.transport = self.protocol = None
                self.report_transport = self.report_protocol = None
                self._report_address = None
                self._groups = []
                self._groups_by_id.clear()
                self._retired_groups.clear()
                try:
                    await self._close_sockets(sockets)
                finally:
                    self._closing = False
                    self._closing_callbacks.clear()

    async def ping(self) -> bool:
        """Check only the control socket; subscriptions renew independently."""
        if self._closed or self._closing:
            self.last_ping_summary = "not attempted: API is closed"
            return False
        if (
            self.protocol is None or not self.protocol.active
        ) and not await self.connect():
            self.last_ping_summary = "not attempted: control socket could not be opened"
            return False
        protocol = self.protocol
        if protocol is None:
            self.last_ping_summary = "not attempted: control socket was closed"
            return False
        try:
            wire = await protocol.send_request(GrentonCluApiPingRequest())
        except ConnectionError:
            wire = None
        succeeded = wire is not None
        self.last_ping_summary = f"{int(succeeded)}/1 endpoints replied"
        if not succeeded:
            self.last_ping_summary += "; failed=control: no reply"
        return succeeded

    async def _ensure_report_listener(self) -> bool:
        """Bind a shared listener to the control socket's routed local IP."""
        if self._closed or self._closing:
            return False
        if self.report_protocol is not None and self.report_protocol.active:
            return True
        generation = self._generation
        self._retire_groups()
        if not await self._cleanup_retired_groups() or not self._current(generation):
            return False
        await self._close_report_listener()
        if not self._current(generation):
            return False
        if (
            self.protocol is None or not self.protocol.active
        ) and not await self.connect():
            return False
        address = self.transport.get_extra_info("sockname") if self.transport else None
        if (
            not isinstance(address, tuple)
            or len(address) < 2
            or address[0] == "0.0.0.0"
        ):
            _LOGGER.error(
                "[%s] Cannot determine a routable report address", self.log_identity
            )
            return False
        return await self._bind_report_listener(address[0], generation)

    async def _bind_report_listener(self, local_ip: str, generation: int) -> bool:
        """Never reuse an old wire destination in this API instance.

        A new listener may reuse subscription IDs, so its OS-assigned port must
        also be new. Otherwise delayed reports could match unrelated new keys.
        """
        for _ in range(REPORT_BIND_ATTEMPTS):
            protocol = GrentonCluApiProtocol(self, report_listener=True)

            def make_protocol(
                candidate: GrentonCluApiProtocol = protocol,
            ) -> GrentonCluApiProtocol:
                return candidate

            self._opening_protocols.add(protocol)
            try:
                (
                    transport,
                    _,
                ) = await asyncio.get_running_loop().create_datagram_endpoint(
                    make_protocol, local_addr=(local_ip, 0)
                )
                if protocol.transport is None and not protocol.closed:
                    protocol.connection_made(transport)
                if not self._current(generation) or protocol.closed:
                    await self._close_socket(transport, protocol)
                    return False
                bound = transport.get_extra_info("sockname")
                if not isinstance(bound, tuple) or len(bound) < 2 or not bound[1]:
                    raise ValueError("Report listener has no bound UDP port")
                report_address = (bound[0], bound[1])
                if report_address in self._report_address_history:
                    await self._close_socket(transport, protocol)
                    continue
                self._report_address_history.add(report_address)
                self.report_transport, self.report_protocol = transport, protocol
                self._report_address = report_address
                self._used_subscription_ids = set(self._retired_groups)
                self._next_subscription_id = self.subscription_id
                _LOGGER.debug(
                    "[%s] Opened shared UDP report listener", self.log_identity
                )
                return True
            except BaseException as error:
                await self._close_socket(protocol.transport, protocol)
                if not isinstance(error, Exception):
                    raise
                _LOGGER.error(
                    "[%s] Failed to open report listener: %s", self.log_identity, error
                )
                return False
            finally:
                self._opening_protocols.discard(protocol)
        _LOGGER.error(
            "[%s] Could not obtain an unused report listener port after %d attempts",
            self.log_identity,
            REPORT_BIND_ATTEMPTS,
        )
        return False

    def _allocate_subscription_id(self) -> int:
        for _ in range(MAX_SUBSCRIPTION_ID):
            candidate = self._next_subscription_id
            self._next_subscription_id = candidate % MAX_SUBSCRIPTION_ID + 1
            if candidate not in self._used_subscription_ids:
                self._used_subscription_ids.add(candidate)
                return candidate
        raise RuntimeError("No unused subscription IDs remain on this listener")

    def state_read_batches(self, keys: list[StateKey]) -> list[list[StateKey]]:
        """Bound UTF-8 request bytes as well as key count; isolate large values.

        Budget the larger registration envelope with maximum IPv4/port/ID
        widths. Returned value sizes are unknown here, so this does not bound
        replies. Known long values still need singleton/on-demand reads.
        """
        unique = [
            key for key in dict.fromkeys(keys) if key not in self._oversized_state_keys
        ]
        ordinary = [key for key in unique if key not in self.large_value_keys]
        batches: list[list[StateKey]] = []
        batch: list[StateKey] = []

        def fits(candidate: list[StateKey]) -> bool:
            request = GrentonCluApiClientRegisterRequest(
                candidate, 65535, "00000000", subscription_id=65535,
                report_ip="255.255.255.255",
            )
            plaintext_bytes = len(request.raw.encode("utf-8"))
            return 16 * (plaintext_bytes // 16 + 1) <= MAX_STATE_REQUEST_BYTES

        def reject(key: StateKey) -> None:
            self._oversized_state_keys.add(key)
            _LOGGER.warning(
                "[%s] Skipping state binding that exceeds the encrypted request byte budget",
                self.log_identity,
            )

        for key in ordinary:
            if (
                batch and len(batch) < MAX_KEYS_PER_REGISTER and fits([*batch, key])
            ):
                batch.append(key)
                continue
            if not fits([key]):
                reject(key)
                continue
            if batch:
                batches.append(batch)
            batch = [key]
        if batch:
            batches.append(batch)
        for key in unique:
            if key in self.large_value_keys:
                if not fits([key]):
                    reject(key)
                    continue
                batches.append([key])
        return batches

    async def register_component_states(
        self, keys: list[StateKey], *, required_keys: set[StateKey] | None = None
    ) -> Sequence[GrentonRegistrationValue] | None:
        """Renew groups using fresh request IDs, with priority over slow batches."""
        generation = self._generation
        self._registration_waiters += 1
        self._registrations_idle.clear()
        try:
            async with self._registration_lock:
                if not self._current(generation):
                    return None
                eligible = set(keys) - self._oversized_state_keys
                if not eligible:
                    self._retire_groups()
                    await self._cleanup_retired_groups()
                    return [MISSING_STATE] * len(keys)
                if not await self._ensure_report_listener() or not self._current(
                    generation
                ):
                    return [MISSING_STATE] * len(keys)

                subscribed = {key for group in self._groups for key in group.keys}
                rebase = (
                    self._rebase_requested
                    or self._group_base_id != self.subscription_id
                )
                rebuild = (
                    rebase
                    or subscribed != eligible
                    or any(
                        len(group.keys) > 1
                        and not self.large_value_keys.isdisjoint(group.keys)
                        for group in self._groups
                    )
                )
                if rebuild:
                    # Validate the new mapping before removing working groups.
                    chunks = self.state_read_batches(keys)
                    if not rebase and [group.keys for group in self._groups] == chunks:
                        rebuild = False
                if rebuild:
                    self._retire_groups()
                    if not await self._cleanup_retired_groups() or not self._current(
                        generation
                    ):
                        return [MISSING_STATE] * len(keys)
                    if rebase:
                        # Reusing a previous base requires a new listener lifetime.
                        if self.subscription_id in self._used_subscription_ids:
                            await self._close_report_listener()
                            if not await self._ensure_report_listener():
                                return [MISSING_STATE] * len(keys)
                        self._next_subscription_id = self.subscription_id
                        self._group_base_id = self.subscription_id
                    if len(chunks) > MAX_SUBSCRIPTION_ID:
                        raise ValueError("Too many subscription groups")
                    if (
                        len(self._used_subscription_ids) + len(chunks)
                        > MAX_SUBSCRIPTION_ID
                    ):
                        await self._close_report_listener()
                        if not await self._ensure_report_listener():
                            return [MISSING_STATE] * len(keys)
                    if not self._current(generation):
                        return None
                    self._groups = [
                        _SubscriptionGroup(chunk, self._allocate_subscription_id())
                        for chunk in chunks
                    ]
                    self._groups_by_id = {
                        group.subscription_id: group for group in self._groups
                    }
                    self._rebase_requested = False

                values_by_key: dict[StateKey, GrentonRegistrationValue] = {}
                for group in self._groups.copy():
                    if not self._current(generation):
                        return None
                    if required_keys is not None and required_keys.isdisjoint(
                        group.keys
                    ):
                        continue
                    values = await self._register_group(group)
                    if not self._current(generation):
                        return None
                    values_by_key.update(zip(group.keys, values))
                return [values_by_key.get(key, MISSING_STATE) for key in keys]
        finally:
            self._registration_waiters -= 1
            if not self._registration_waiters:
                self._registrations_idle.set()

    async def _register_group(
        self, group: _SubscriptionGroup
    ) -> list[GrentonRegistrationValue]:
        protocol, address = self.protocol, self._report_address
        generation = self._generation
        if not self._current(generation) or protocol is None or address is None:
            return [MISSING_STATE] * len(group.keys)
        group.registered = True
        group.report_address = address
        wire = None
        try:
            wire = await protocol.send_request(
                GrentonCluApiClientRegisterRequest(
                    group.keys,
                    0,
                    subscription_id=group.subscription_id,
                    report_ip=address[0],
                    report_port=address[1],
                )
            )
        except ConnectionError:
            pass
        if (
            not self._current(generation)
            or protocol is not self.protocol
            or wire is None
        ):
            return [MISSING_STATE] * len(group.keys)
        try:
            response = GrentonCluApiClientRegisterResponse(
                wire, group.keys, self.clu, self.text_value_keys
            )
            if response.session_id != group.subscription_id:
                raise ValueError("Unexpected subscription ID")
            if len(response.values) != len(group.keys):
                raise ValueError("Incomplete subscription registration reply")
            group.confirmed = True
            return list(response.values)
        except ValueError as error:
            _LOGGER.warning(
                "[%s] Invalid subscription registration reply for ID %d: %s",
                self.log_identity,
                group.subscription_id,
                error,
            )
            return [MISSING_STATE] * len(group.keys)

    async def _deliver_group_report(
        self,
        protocol: GrentonCluApiProtocol,
        group: _SubscriptionGroup,
        values: list[GrentonValue],
    ) -> None:
        if (
            self._current(protocol._generation)
            and self.report_protocol is protocol
            and self._groups_by_id.get(group.subscription_id) is group
            and self.on_subscription_report is not None
        ):
            await self.on_subscription_report(group.keys, values)

    async def fetch_component_states(
        self, keys: list[StateKey]
    ) -> list[GrentonRegistrationValue]:
        """Release scheduling locks between batches so renewals cannot starve."""
        generation = self._generation
        values_by_key: dict[StateKey, GrentonRegistrationValue] = {}
        for chunk in self.state_read_batches(keys):
            while True:
                await self._registrations_idle.wait()
                async with self._registration_lock:
                    if not self._current(generation):
                        return [MISSING_STATE] * len(keys)
                    if self._registration_waiters:
                        continue
                    wire = None
                    protocol = self.protocol
                    key = chunk[0]
                    request: (
                        GrentonCluApiGetValueRequest | GrentonCluApiFetchValuesRequest
                    )
                    if (
                        len(chunk) == 1
                        and key in self.large_value_keys
                        and isinstance(key, GrentonCluStateAttributeKey)
                    ):
                        try:
                            request = GrentonCluApiGetValueRequest(key)
                        except ValueError as error:
                            _LOGGER.warning(
                                "[%s] Invalid direct read target: %s",
                                self.log_identity,
                                error,
                            )
                            break
                    else:
                        request = GrentonCluApiFetchValuesRequest(chunk)
                    if protocol is not None:
                        try:
                            async with self._action_lock:
                                if self._current(generation):
                                    wire = await protocol.send_request(request)
                        except ConnectionError:
                            pass
                    if not self._current(generation):
                        return [MISSING_STATE] * len(keys)
                    values: list[GrentonRegistrationValue] = [MISSING_STATE] * len(
                        chunk
                    )
                    if wire is not None:
                        try:
                            response = (
                                GrentonCluApiGetValueResponse(
                                    wire, request.key, self.clu
                                )
                                if isinstance(request, GrentonCluApiGetValueRequest)
                                else GrentonCluApiFetchValuesResponse(
                                    wire, chunk, self.clu, self.text_value_keys
                                )
                            )
                            values = list(response.values)
                        except ValueError as error:
                            _LOGGER.warning(
                                "[%s] Invalid %s reply: %s",
                                self.log_identity,
                                "get"
                                if isinstance(request, GrentonCluApiGetValueRequest)
                                else "fetchValues",
                                error,
                            )
                    values_by_key.update(zip(chunk, values))
                    break
            await asyncio.sleep(0)
        return [values_by_key.get(key, MISSING_STATE) for key in keys]

    async def poll_component_states(
        self, keys: list[StateKey]
    ) -> list[GrentonRegistrationValue]:
        return await self.fetch_component_states(keys)

    async def execute_action(self, action: GrentonAction) -> bool:
        if self._closed or self._closing or self.protocol is None:
            return False
        request = GrentonCluApiActionRequest.from_action(action)
        generation = self._generation
        async with self._action_lock:
            if not self._current(generation) or self.protocol is None:
                return False
            wire = await self.protocol.send_request(request)
        return wire is not None
