"""Shared TCP and UDP sockets with a separate session for each controller."""

import asyncio
import logging
import re
from collections import OrderedDict, deque
from datetime import timedelta
from functools import partial
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from ..const import DOMAIN
from ..domain.api.clu import GrentonCluApi
from ..telnet_logging import LOG_LOGGER_NAME
from .inventory import EventInventory
from .protocol import FRAME_SIZE, decode, dispatch
from .subscriptions import SubscriptionState, watch

_LOGGER = logging.getLogger(__name__)


class _Receipts(logging.Handler):
    """Only copy the library's fixed response vocabulary from the chosen CLU."""

    pattern = re.compile(r"RCLU HA1 ([RAE]) (true|false|number|nil|error)$")

    def __init__(self, listener: Listener) -> None:
        super().__init__()
        self.listener = listener
        self.prefixes = {
            f"[{api.clu.name} / {api.clu.id}] ": api.clu.name
            for api in listener.apis.values()
        }

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage().rstrip()
        source = next(
            (
                name
                for prefix, name in self.prefixes.items()
                if message.startswith(prefix)
            ),
            None,
        )
        if source and (match := self.pattern.search(message)):
            kind = {"R": "read", "A": "action", "E": "event"}[match[1]]
            self.listener.hass.loop.call_soon_threadsafe(
                self.listener.status.record,
                f"{source} · CLU {kind} result · {match[2]}",
            )


class ListenerStatus(SensorEntity):
    """Bounded diagnostic activity. Retain neither packets nor script arguments."""

    _attr_has_entity_name = True
    _attr_translation_key = "rclu_status"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:access-point"
    _attr_should_poll = False
    _attr_native_value = "stopped"
    _unrecorded_attributes = frozenset({"activity"})

    def __init__(self, entry_id: str, apis: dict[str, GrentonCluApi]) -> None:
        self._attr_unique_id = f"{entry_id}_rclu_listener"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"rclu_{entry_id}")},
            name="HA_RCLU",
            model="Virtual CLU",
            manufacturer="Home Assistant",
        )
        self.attached = False
        self.lines: deque[str] = deque(maxlen=15)
        self.stats: dict[str, Any] = {
            "controllers": [api.clu.name for api in apis.values()],
            "connected_controllers": [],
            "subscription_status": {},
            "listen_ip": None,
            "tcp_port": None,
            "udp_ports": [],
            "tcp_connected": False,
            "expires_at": None,
            "reads": 0,
            "events": 0,
            "actions": 0,
            "rejected": 0,
        }

    async def async_added_to_hass(self) -> None:
        self.attached = True
        self.async_on_remove(lambda: setattr(self, "attached", False))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {**self.stats, "activity": list(self.lines)}

    def record(self, message: str, state: str | None = None) -> None:
        if state is not None:
            self._attr_native_value = state
        self.lines.appendleft(f"{dt_util.now():%H:%M:%S}  {message}")
        _LOGGER.info("%s", message)
        if self.attached:
            self.async_write_ha_state()


class Listener:
    def __init__(
        self,
        hass: HomeAssistant,
        apis: dict[str, GrentonCluApi],
        settings: dict,
        entry_id: str,
        inventory: EventInventory,
    ) -> None:
        self.hass = hass
        self.apis = apis
        self.settings = settings
        self.inventory = inventory
        self.status = ListenerStatus(entry_id, apis)
        self.signal = f"{DOMAIN}_rclu_running_{entry_id}"
        self.lock = asyncio.Lock()
        self.endpoint: Endpoint | None = None
        self.timer: asyncio.TimerHandle | None = None
        self.subscription_states: dict[str, SubscriptionState] = {}
        self.closed = False
        self.receipts = _Receipts(self)

    def controller_restarted(self, clu_id: str) -> None:
        if self.closed:
            return
        for host, api in self.apis.items():
            if api.clu.id == clu_id:
                self.subscription_states.pop(host, None)
                if self.endpoint is not None:
                    self.endpoint.refresh_subscription(host)
                return

    async def start(self, minutes: int = 0) -> None:
        async with self.lock:
            if self.closed or self.endpoint:
                raise HomeAssistantError("RCLU listener unavailable or already started")
            endpoint = Endpoint(self)
            ip = self.settings["listen_ip"]
            try:
                for port in set(endpoint.ports.values()):
                    udp, _ = await self.hass.loop.create_datagram_endpoint(
                        partial(_Datagrams, endpoint, port),
                        local_addr=(ip, port),
                    )
                    endpoint.udp[port] = udp
                endpoint.tcp = await asyncio.start_server(
                    endpoint.stream,
                    ip,
                    self.settings["tcp_port"],
                    limit=1024,
                    backlog=2,
                )
                if self.closed:
                    raise HomeAssistantError("RCLU listener unloaded")
            except OSError as err:
                self.status.record(f"Bind failed (socket error {err.errno})", "error")
                raise HomeAssistantError(f"Cannot bind RCLU listener: {err}") from err
            finally:
                if self.closed or endpoint.tcp is None:
                    endpoint.close()
            self.endpoint = endpoint
            endpoint.start_subscriptions()
            logging.getLogger(LOG_LOGGER_NAME).addHandler(self.receipts)
            if minutes:
                self.timer = self.hass.loop.call_later(minutes * 60, self.stop)
                self.status.stats["expires_at"] = (
                    dt_util.now() + timedelta(minutes=minutes)
                ).isoformat()
            tcp_port = endpoint.tcp.sockets[0].getsockname()[1]
            udp_ports = sorted(
                udp.get_extra_info("sockname")[1] for udp in endpoint.udp.values()
            )
            self.status.stats.update(
                listen_ip=ip, tcp_port=tcp_port, udp_ports=udp_ports
            )
            self.status.record(
                f"Listening on {ip} · TCP {tcp_port} · UDP {', '.join(map(str, udp_ports))}",
                "listening",
            )
            async_dispatcher_send(self.hass, self.signal)

    def stop(self) -> None:
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.endpoint:
            logging.getLogger(LOG_LOGGER_NAME).removeHandler(self.receipts)
            self.endpoint.close()
            self.endpoint = None
        self.status.stats.update(
            tcp_connected=False,
            connected_controllers=[],
            subscription_status={},
            expires_at=None,
            listen_ip=None,
            tcp_port=None,
            udp_ports=[],
        )
        self.status.record("Stopped", "stopped")
        async_dispatcher_send(self.hass, self.signal)

    def shutdown(self) -> None:
        self.closed = True
        self.stop()


class _Datagrams(asyncio.DatagramProtocol):
    def __init__(self, endpoint: Endpoint, port: int) -> None:
        self.endpoint = endpoint
        self.port = port

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.endpoint.ports.get(addr[0]) == self.port and len(data) == FRAME_SIZE:
            self.endpoint.listener.hass.async_create_task(self._answer(data, addr))

    async def _answer(self, data: bytes, addr: tuple[str, int]) -> None:
        reply = await self.endpoint.receive(data, addr[0], "UDP")
        if reply and self.endpoint.listener.endpoint is self.endpoint:
            self.endpoint.udp[self.port].sendto(reply, addr)


class Endpoint:
    """Deduplicate across transports without blocking another CLU's replies."""

    def __init__(self, listener: Listener) -> None:
        self.listener = listener
        self.ports = {
            host: listener.settings.get("udp_port", api.clu.port)
            for host, api in listener.apis.items()
        }
        self.udp: dict[int, asyncio.DatagramTransport] = {}
        self.tcp: asyncio.Server | None = None
        self.writers: dict[str, asyncio.StreamWriter] = {}
        self.registrations: dict[str, asyncio.Task] = {}
        self.wake: dict[str, asyncio.Event] = {}
        self.cache: dict[str, OrderedDict[bytes, tuple[float, bytes]]] = {
            host: OrderedDict() for host in listener.apis
        }
        self.locks = {host: asyncio.Lock() for host in listener.apis}

    def close(self) -> None:
        for task in self.registrations.values():
            task.cancel()
        self.registrations.clear()
        for endpoint in (*self.writers.values(), self.tcp, *self.udp.values()):
            if endpoint:
                endpoint.close()

    async def receive(self, data: bytes, host: str, channel: str) -> bytes | None:
        listener = self.listener
        if not (api := listener.apis.get(host)):
            return None
        async with self.locks[host]:
            if listener.endpoint is not self:
                return None
            request = decode(api, data, host)
            if request is None:
                return None
            sid, parts = request
            cache = self.cache[host]
            now = listener.hass.loop.time()
            if (cached := cache.get(data)) and now - cached[0] < 5:
                return cached[1]
            try:
                result, message = await dispatch(
                    listener.hass, listener.settings, api.clu.name, parts
                )
                counter = {"R": "reads", "G": "reads", "A": "actions", "E": "events"}[
                    parts[0]
                ]
                if counter == "reads":
                    message += f" = {result}"
            except ValueError:
                result, message, counter = "nil", "Rejected request", "rejected"
            if listener.endpoint is not self:
                return None
            listener.status.stats[counter] += 1
            listener.status.record(f"{api.clu.name} · {channel} · {message}")
            header = (
                b"resp:" + listener.settings["listen_ip"].encode() + b":" + sid + b":"
            )
            reply = api.cipher.encrypt(header + result.encode())
            if reply:
                cache[data] = (now, reply)
                cache.move_to_end(data)
                if len(cache) > 128:
                    cache.popitem(last=False)
            return reply

    def start_subscriptions(self) -> None:
        for host in self.listener.apis:
            self.refresh_subscription(host)

    def refresh_subscription(self, host: str) -> None:
        listener = self.listener
        api = listener.apis[host]
        name = api.clu.name
        if task := self.registrations.pop(host, None):
            task.cancel()
        self.wake.pop(host, None)
        statuses = dict(listener.status.stats.get("subscription_status", {}))
        rows = listener.settings.get("subscriptions", {}).get(name)
        if rows is None:
            statuses.pop(name, None)
            listener.status.stats["subscription_status"] = statuses
            return
        statuses[name] = "pending"
        listener.status.stats["subscription_status"] = statuses
        wake = self.wake[host] = asyncio.Event()

        def report(message: str, status: str) -> None:
            if self.wake.get(host) is wake:
                listener.status.stats["subscription_status"] = {
                    **listener.status.stats["subscription_status"], name: status,
                }
                listener.status.record(message)

        state = listener.subscription_states.setdefault(host, SubscriptionState())
        self.registrations[host] = listener.hass.async_create_background_task(
            watch(api, rows, listener.inventory, wake, report, state),
            f"Grenton RCLU events {host}",
        )

    def _connection(self, host: str, message: str) -> None:
        listener = self.listener
        if host in self.writers and host in self.wake:
            self.wake[host].set()
        listener.status.stats.update(
            tcp_connected=bool(self.writers),
            connected_controllers=[listener.apis[ip].clu.name for ip in self.writers],
        )
        listener.status.record(f"{listener.apis[host].clu.name} · TCP {message}")

    async def stream(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        listener = self.listener
        if listener.endpoint is not self or not peer or peer[0] not in listener.apis:
            writer.close()
            return
        host = peer[0]
        if old := self.writers.get(host):
            old.close()
        self.writers[host] = writer
        self._connection(host, "connected")
        try:
            while self.writers.get(host) is writer and listener.endpoint is self:
                data = await reader.readexactly(FRAME_SIZE)
                if self.writers.get(host) is not writer:
                    break
                reply = await self.receive(data, host, "TCP")
                if not reply or self.writers.get(host) is not writer:
                    break
                writer.write(reply)
                await writer.drain()
        except asyncio.IncompleteReadError, ConnectionError:
            pass
        finally:
            writer.close()
            if self.writers.get(host) is writer and listener.endpoint is self:
                del self.writers[host]
                self._connection(host, "disconnected")
