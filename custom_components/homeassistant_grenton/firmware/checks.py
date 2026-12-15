"""Schedule read-only firmware checks for an integration entry."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from time import monotonic
from typing import TYPE_CHECKING

import aiohttp
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.event import (
    async_track_time_change,
    async_track_time_interval,
)

from ..const import DOMAIN
from ..domain.api.firmware_catalog import (
    FirmwareCatalog,
    HardwareSignature,
    VersionKey,
    compatible_release,
    fetch_versions,
    version_key,
)
from ..domain.device_types import CLU_GATE_HTTP
from ..domain.module_inventory import inventory_firmware
from ..domain.native_discovery import NativeModuleRecord
from ..domain.state_object import GrentonAttributeValueObject
from .inventory import (
    CONF_CLU_INVENTORY,
    CluProfile,
    async_register_clu_mac,
    firmware_check_index,
    merge_clu_profiles,
    profile_signature,
    read_clu_profile,
    same_version,
)
from .schedule import FirmwareSchedule

if TYPE_CHECKING:
    from ..coordinator import GrentonCoordinator
    from ..domain.clu import GrentonClu
    from ..domain.encryption import GrentonEncryption
    from ..integration_config import GrentonConfigEntry

_CATALOG_CACHE = f"{DOMAIN}_firmware_catalog"
_LOGGER = logging.getLogger(__name__)
RESTART_DELAY = 120
VERSION_RETRY_DELAY = 300
INVENTORY_RETRY_DELAY = 86400
CATALOG_TIMER_SLACK = 30


@dataclass(frozen=True)
class FirmwareCheckResult:
    catalog_available: bool
    checked_clus: frozenset[str]


class CatalogCache:
    """Share one bounded HTTP request, including failed attempts, across entries."""

    def __init__(self) -> None:
        self.catalog: FirmwareCatalog | None = None
        self._attempted = float("-inf")
        self._lock = asyncio.Lock()

    async def refresh(
        self, hass: HomeAssistant, hours: int, *, force: bool = False,
    ) -> FirmwareCatalog | None:
        # A check already holding the lock is fetching the index for this request too.
        fetch_now = force and not self._lock.locked()
        async with self._lock:
            # A scheduled tick can run slightly before the original request's
            # start time plus the full interval. Still refresh on that tick.
            if fetch_now or self._attempted == float("-inf") or (
                hours and monotonic() - self._attempted >= hours * 3600 - CATALOG_TIMER_SLACK
            ):
                self._attempted = monotonic()
                try:
                    self.catalog = await fetch_versions(async_get_clientsession(hass), 10)
                except (aiohttp.ClientError, OSError, ValueError):
                    _LOGGER.debug("Grenton's stable firmware catalog is unavailable")
                    self.catalog = None
                except asyncio.CancelledError:
                    self._attempted = float("-inf")
                    raise
            return self.catalog


class FirmwareChecks:
    def __init__(
        self,
        hass: HomeAssistant,
        entry: GrentonConfigEntry,
        coordinator: GrentonCoordinator,
        clus: list[GrentonClu],
        encryption: GrentonEncryption,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self.encryption = encryption
        self.states = {
            clu.id: GrentonAttributeValueObject(clu.id, clu.object_name, index)
            for clu in clus
            if (index := firmware_check_index(clu.device_type)) is not None
        }
        self.clus = {clu.id: clu for clu in clus if clu.id in self.states}
        self.profiles: dict[str, CluProfile] = {
            clu_id: profile
            for clu_id, profile in entry.data.get(CONF_CLU_INVENTORY, {}).items()
            if clu_id in self.clus and profile.get("sn") == self.clus[clu_id].serial_number
        }
        self.schedule = FirmwareSchedule.from_options(entry.options)
        self.signal = f"{DOMAIN}_firmware_{entry.entry_id}"
        self.catalog: FirmwareCatalog | None = None
        self._versions: dict[str, str] = {}
        self._confirmed_offers: dict[str, tuple[HardwareSignature, VersionKey]] = {}
        self._restarts: dict[str, datetime] = {}
        self._recovery_at: dict[str, float] = {}
        self._version_retry_at: dict[str, float] = {}
        self._retry_at: dict[str, float] = {}
        self._scheduled: set[str] = set()
        self._listeners: list[Callable[[], None]] = []
        self._timers: list[Callable[[], None]] = []
        self._catalog_task: asyncio.Task | None = None
        self._inventory_task: asyncio.Task | None = None
        self._inventory_lock = asyncio.Lock()
        self._manual_task: asyncio.Task[FirmwareCheckResult] | None = None
        self._stop_listener: Callable[[], None] | None = None
        self._started = False

    def installed(self, clu_id: str) -> str | None:
        if clu_id in self._versions:
            return self._versions[clu_id]
        if profile := self.profiles.get(clu_id):
            return profile["fwVer"]
        return None

    def _compatible(self, clu_id: str) -> str | None:
        profile = self.profiles.get(clu_id)
        if not self.catalog or not profile:
            return None
        installed = (
            self._versions.get(clu_id) if self.clus[clu_id].device_type == CLU_GATE_HTTP
            else self.installed(clu_id)
        )
        if installed and same_version(profile["fwVer"], installed):
            return compatible_release(self.catalog, profile_signature(profile), installed)
        return None

    def latest(self, clu_id: str) -> str | None:
        if clu_id in self._recovery_at or not (latest := self._compatible(clu_id)):
            return None
        if version_key(latest) <= version_key(self.installed(clu_id) or ""):
            return latest
        if self._confirmed_offers.get(clu_id) == (
            profile_signature(self.profiles[clu_id]), version_key(latest)
        ):
            return latest
        return None

    def module_installed(
        self, inventory: NativeModuleRecord, signature: HardwareSignature, *, allow_cached: bool = True,
    ) -> str | None:
        """Use the newest inventory for this module on its owning CLU."""
        profile = self.profiles.get(inventory["clu_id"])
        serial = inventory.get("clu_serial")
        if profile and (serial is None or profile["sn"] == serial) and (
            profile["read_at"] >= inventory.get("read_at", "")
        ):
            modules = profile.get("modules")
            if modules is None and inventory["bus"] == "TF-BUS":
                modules = profile.get("tfbus_modules")
            if modules is not None:
                matches = [module for module in modules if module["sn"] == inventory["serial"]]
                if len(matches) != 1 or matches[0]["bus"] != inventory["bus"]:
                    return None
                module = matches[0]
                if "hwType" in module:
                    if (module["hwType"], module.get("hwVer"), module.get("fwType")) == signature:
                        return inventory_firmware(module.get("fwVer"))
                    return None
                # Older saved profiles did not include hardware identity.
        return inventory_firmware(inventory.get("firmware")) if allow_cached else None

    @callback
    def start(self) -> None:
        if not self.clus:
            return
        self._started = True
        self._stop_listener = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, self._stop
        )
        self._listeners = [
            async_dispatcher_connect(
                self.hass, self.coordinator.health_update_signal(clu_id),
                partial(self._observe, clu_id),
            )
            for clu_id in self.clus
        ]
        self.set_schedule(self.schedule)
        for clu_id in self.clus:
            self._observe(clu_id)

    @callback
    def set_schedule(self, schedule: FirmwareSchedule) -> None:
        self.schedule = schedule
        if not self._started:
            return
        for cancel in self._timers:
            cancel()
        self._timers.clear()
        self._scheduled.clear()
        if schedule.catalog_hours:
            self._timers.append(async_track_time_interval(
                self.hass, self._check_catalog, timedelta(hours=schedule.catalog_hours)
            ))
            self._check_catalog(None)
        else:
            self.catalog = None
            async_dispatcher_send(self.hass, self.signal)
        if schedule.inventory_interval != "off":
            clock = schedule.refresh_time
            self._timers.append(async_track_time_change(
                self.hass, self._schedule_inventory, hour=clock.hour,
                minute=clock.minute, second=clock.second,
            ))

    @callback
    def _check_catalog(self, _now: datetime | None) -> None:
        if (
            self._started
            and (self._manual_task is None or self._manual_task.done())
            and (self._catalog_task is None or self._catalog_task.done())
        ):
            self._catalog_task = self.hass.async_create_background_task(
                self._refresh_catalog(), "Grenton firmware catalog"
            )

    async def _refresh_catalog(self) -> None:
        hours = self.schedule.catalog_hours
        if not hours:
            return
        cache = self.hass.data.setdefault(_CATALOG_CACHE, CatalogCache())
        catalog = await cache.refresh(self.hass, hours)
        if self.schedule.catalog_hours:
            self.catalog = catalog
            async_dispatcher_send(self.hass, self.signal)
            self._start_inventory()

    async def async_check_now(self) -> FirmwareCheckResult:
        """Refresh offers regardless of the periodic schedule or retry window."""
        if not self._started:
            return FirmwareCheckResult(False, frozenset())
        if self._manual_task is None or self._manual_task.done():
            self._manual_task = self.hass.async_create_background_task(
                self._check_now(), "Grenton manual firmware check",
            )
        return await asyncio.shield(self._manual_task)

    async def _check_now(self) -> FirmwareCheckResult:
        cache = self.hass.data.setdefault(_CATALOG_CACHE, CatalogCache())
        catalog = await cache.refresh(self.hass, self.schedule.catalog_hours, force=True)
        self.catalog = catalog
        async_dispatcher_send(self.hass, self.signal)
        if catalog is None:
            return FirmwareCheckResult(False, frozenset())
        return FirmwareCheckResult(True, await self._refresh_inventory(force=True))

    @callback
    def _schedule_inventory(self, now: datetime) -> None:
        if self.schedule.inventory_interval == "off":
            return
        if self.schedule.inventory_interval == "weekly" and now.weekday() != self.schedule.weekday:
            return
        self._scheduled.update(
            clu_id for clu_id in self.clus
            if self.coordinator.connection_health[clu_id].connected is True
            and monotonic() >= self._retry_at.get(clu_id, 0)
        )
        self._start_inventory()

    def _version_sample(self, clu_id: str) -> str | None:
        value = self.coordinator.get_value_for_component(self.states[clu_id])
        return value.strip() if isinstance(value, str) and value.strip() else None

    @callback
    def _observe(self, clu_id: str) -> None:
        if self.coordinator.connection_health[clu_id].connected is False:
            self._scheduled.discard(clu_id)
        record = self.coordinator.restarts.records[clu_id]
        detected = record.detected_at
        changed = False
        if detected is not None and detected != self._restarts.get(clu_id):
            self._restarts[clu_id] = detected
            self._recovery_at[clu_id] = monotonic() + RESTART_DELAY
            self._version_retry_at.pop(clu_id, None)
            self._retry_at.pop(clu_id, None)
            changed = True
        if (version := self._version_sample(clu_id)) and version != self._versions.get(clu_id):
            if (previous := self.installed(clu_id)) and not same_version(previous, version):
                self._retry_at.pop(clu_id, None)
            self._versions[clu_id] = version
            changed = True
        if changed:
            async_dispatcher_send(self.hass, self.signal)
        self._start_inventory()

    def _needs_inventory(self, clu_id: str) -> bool:
        profile = self.profiles.get(clu_id)
        installed = self.installed(clu_id)
        return (
            clu_id in self._scheduled
            or profile is None
            or bool(installed and not same_version(profile["fwVer"], installed))
            or (self._compatible(clu_id) is not None and self.latest(clu_id) is None)
        )

    def _ready(self, clu_id: str, *, force: bool = False) -> bool:
        now = monotonic()
        if (
            self.coordinator.connection_health[clu_id].connected is not True
            or now < self._recovery_at.get(clu_id, 0)
        ):
            return False
        if force:
            return True
        if clu_id in self._recovery_at:
            return now >= self._version_retry_at.get(
                clu_id, 0
            ) or self._post_boot_version(clu_id, self._restarts[clu_id]) is not None
        return now >= self._retry_at.get(clu_id, 0)

    def _post_boot_version(self, clu_id: str, boot: datetime | None) -> str | None:
        stamp = self.coordinator.last_polled(self.states[clu_id])
        if stamp and boot and datetime.fromisoformat(stamp) >= boot:
            return self._version_sample(clu_id)
        return None

    @callback
    def _start_inventory(self) -> None:
        if (
            not self._started
            or (self._manual_task is not None and not self._manual_task.done())
            or (self._inventory_task is not None and not self._inventory_task.done())
        ):
            return
        if any(
            self._ready(clu_id)
            and (clu_id in self._recovery_at or self._needs_inventory(clu_id))
            for clu_id in self.clus
        ):
            self._inventory_task = self.hass.async_create_background_task(
                self._refresh_inventory(), "Grenton controller firmware inventory"
            )

    async def _read_version(self, clu_id: str) -> str | None:
        try:
            async with asyncio.timeout(8):
                if await self.coordinator.async_refresh_clu_state(
                    clu_id, required_states=[self.states[clu_id]]
                ):
                    return self._version_sample(clu_id)
        except TimeoutError:
            pass
        return None

    async def _refresh_inventory(self, *, force: bool = False) -> frozenset[str]:
        """Run manual, scheduled and event-driven inventory reads serially."""
        checked = set()
        async with self._inventory_lock:
            for clu_id, clu in self.clus.items():
                if not self._ready(clu_id, force=force):
                    continue
                if not (force or clu_id in self._recovery_at or self._needs_inventory(clu_id)):
                    continue
                boot = self._restarts.get(clu_id)
                if await self._refresh_clu(clu_id, clu, boot, force=force):
                    checked.add(clu_id)
                async_dispatcher_send(self.hass, self.signal)
        return frozenset(checked)

    async def _refresh_clu(
        self, clu_id: str, clu: GrentonClu, boot: datetime | None, *, force: bool = False,
    ) -> bool:
        recovered_version = None
        if clu_id in self._recovery_at:
            recovered_version = self._post_boot_version(clu_id, boot) or await self._read_version(clu_id)
            if boot != self._restarts.get(clu_id):
                return False
            if recovered_version is None:
                self._version_retry_at[clu_id] = monotonic() + VERSION_RETRY_DELAY
                return False
            self._versions[clu_id] = recovered_version
            self._recovery_at.pop(clu_id, None)
            self._version_retry_at.pop(clu_id, None)
        if not force and (monotonic() < self._retry_at.get(clu_id, 0) or not self._needs_inventory(clu_id)):
            return False

        self._scheduled.discard(clu_id)
        profile = await read_clu_profile(clu, self.encryption)
        if profile is not None:
            observed = self._version_sample(clu_id) or recovered_version
            # A manual check must confirm Gate HTTP's cached CONFIG.JSON against a live read.
            needs_live_confirmation = clu.device_type == CLU_GATE_HTTP and (
                observed is None or (force and recovered_version is None)
            )
            if needs_live_confirmation or (observed and not same_version(observed, profile["fwVer"])):
                observed = await self._read_version(clu_id)
                if observed is None or not same_version(observed, profile["fwVer"]):
                    profile = None
        if boot != self._restarts.get(clu_id):
            return False
        if profile is None:
            self._confirmed_offers.pop(clu_id, None)
            self._retry_at[clu_id] = monotonic() + INVENTORY_RETRY_DELAY
            return False

        saved = self.entry.data.get(CONF_CLU_INVENTORY, {})
        merged = merge_clu_profiles({clu_id: clu.serial_number}, saved, {clu_id: profile})
        profile = merged[clu_id]
        self.profiles[clu_id] = profile
        self._versions[clu_id] = profile["fwVer"]
        self._scheduled.discard(clu_id)
        self._retry_at.pop(clu_id, None)
        if latest := self._compatible(clu_id):
            self._confirmed_offers[clu_id] = (profile_signature(profile), version_key(latest))
        profiles = saved | merged
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, CONF_CLU_INVENTORY: profiles}
        )
        async_register_clu_mac(self.hass, self.entry.entry_id, clu, profile)
        return True

    async def _stop(self, _event) -> None:
        self._stop_listener = None
        await self.async_shutdown()

    async def async_shutdown(self) -> None:
        self._started = False
        if self._stop_listener is not None:
            self._stop_listener()
            self._stop_listener = None
        for cancel in (*self._timers, *self._listeners):
            cancel()
        self._timers.clear()
        self._listeners.clear()
        tasks = [task for task in (self._catalog_task, self._inventory_task, self._manual_task) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
