"""Schedule read-only firmware checks for an integration entry."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from functools import partial
from time import monotonic
from typing import TYPE_CHECKING

import aiohttp
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.event import async_track_time_change, async_track_time_interval
from homeassistant.helpers.typing import UNDEFINED

from .const import DOMAIN
from .domain.api.firmware_catalog import (
    FirmwareCatalog,
    HardwareSignature,
    VersionKey,
    compatible_release,
    fetch_versions,
    version_key,
)
from .domain.device_types import CLU_GATE_HTTP, CLU_Z_WAVE
from .domain.state_object import GrentonAttributeValueObject
from .firmware_inventory import (
    CONF_CLU_INVENTORY,
    CluProfile,
    async_register_clu_mac,
    firmware_check_index,
    profile_signature,
    read_clu_profile,
    same_version,
)
from .firmware_schedule import FirmwareSchedule
from .physical_discovery import CONF_PHYSICAL_MODULES, module_identifier

if TYPE_CHECKING:
    from .coordinator import GrentonCoordinator
    from .domain.clu import GrentonClu
    from .domain.encryption import GrentonEncryption
    from .integration_config import GrentonConfigEntry

_CATALOG_CACHE = f"{DOMAIN}_firmware_catalog"
_LOGGER = logging.getLogger(__name__)
RESTART_DELAY = 120
VERSION_RETRY_DELAY = 300
INVENTORY_RETRY_DELAY = 86400
CATALOG_TIMER_SLACK = 30


class CatalogCache:
    """Share one bounded HTTP request, including failed attempts, across entries."""

    def __init__(self) -> None:
        self.catalog: FirmwareCatalog | None = None
        self._attempted = float("-inf")
        self._lock = asyncio.Lock()

    async def refresh(self, hass: HomeAssistant, hours: int) -> FirmwareCatalog | None:
        async with self._lock:
            # A scheduled tick can run slightly before the original request's
            # start time plus the full interval. Still refresh on that tick.
            if monotonic() - self._attempted >= hours * 3600 - CATALOG_TIMER_SLACK:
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
        self._listeners = []
        self._timers = []
        self._catalog_task: asyncio.Task | None = None
        self._inventory_task: asyncio.Task | None = None
        self._stop_listener = None
        self._started = False
        self.physical_subentry_id: str | None = None

    @callback
    def async_register_discovered_modules(self) -> None:
        if (
            self.physical_subentry_id is None
            or self.physical_subentry_id not in self.entry.subentries
            or CONF_PHYSICAL_MODULES in self.entry.subentries[self.physical_subentry_id].data
            or not self.profiles
        ):
            return
        registry = dr.async_get(self.hass)
        entry_id = self.entry.entry_id
        for clu_id, profile in self.profiles.items():
            parent = registry.async_get_device_by_identifier((DOMAIN, f"clu_{clu_id}"), entry_id)
            if parent is None:
                continue
            for module in profile.get("modules", []):
                bus, serial = module["bus"], module["sn"]
                registry.async_get_or_create_from_info(
                    config_entry_id=entry_id,
                    config_subentry_id=self.physical_subentry_id,
                    device_info=dr.DeviceInfo(
                        identifiers={(DOMAIN, module_identifier(clu_id, bus, serial))},
                        via_device_id=parent.id,
                        model=bus,
                        name=f"{bus} {serial}",
                        serial_number=serial,
                        sw_version=module.get("fwVer", UNDEFINED),
                    ),
                )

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
        if self._started and (self._catalog_task is None or self._catalog_task.done()):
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
            or (
                self.physical_subentry_id is not None
                and self.clus[clu_id].device_type == CLU_Z_WAVE
                and "modules" not in profile
            )
            or bool(installed and not same_version(profile["fwVer"], installed))
            or (self._compatible(clu_id) is not None and self.latest(clu_id) is None)
        )

    def _ready(self, clu_id: str) -> bool:
        now = monotonic()
        if (
            self.coordinator.connection_health[clu_id].connected is not True
            or now < self._recovery_at.get(clu_id, 0)
        ):
            return False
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
        if not self._started or (self._inventory_task is not None and not self._inventory_task.done()):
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

    async def _refresh_inventory(self) -> None:
        """Run weekly and event-driven reads serially, coalescing overlapping work."""
        for clu_id, clu in self.clus.items():
            if not self._ready(clu_id):
                continue
            if clu_id not in self._recovery_at and not self._needs_inventory(clu_id):
                continue
            boot = self._restarts.get(clu_id)
            await self._refresh_clu(clu_id, clu, boot)
            async_dispatcher_send(self.hass, self.signal)

    async def _refresh_clu(self, clu_id: str, clu: GrentonClu, boot: datetime | None) -> None:
        if clu_id in self._recovery_at:
            version = self._post_boot_version(clu_id, boot) or await self._read_version(clu_id)
            if boot != self._restarts.get(clu_id):
                return
            if version is None:
                self._version_retry_at[clu_id] = monotonic() + VERSION_RETRY_DELAY
                return
            self._versions[clu_id] = version
            self._recovery_at.pop(clu_id, None)
            self._version_retry_at.pop(clu_id, None)
        if monotonic() < self._retry_at.get(clu_id, 0) or not self._needs_inventory(clu_id):
            return

        self._scheduled.discard(clu_id)
        profile = await read_clu_profile(clu, self.encryption)
        if profile is not None:
            observed = self._version_sample(clu_id)
            # Gate HTTP's cached CONFIG.JSON is usable only with live version feedback.
            if (observed is None and clu.device_type == CLU_GATE_HTTP) or (
                observed is not None and not same_version(observed, profile["fwVer"])
            ):
                observed = await self._read_version(clu_id)
                if observed is None or not same_version(observed, profile["fwVer"]):
                    profile = None
        if boot != self._restarts.get(clu_id):
            return
        if profile is None:
            self._confirmed_offers.pop(clu_id, None)
            self._retry_at[clu_id] = monotonic() + INVENTORY_RETRY_DELAY
            return

        if "mac" not in profile and (mac := self.profiles.get(clu_id, {}).get("mac")):
            profile["mac"] = mac
        self.profiles[clu_id] = profile
        self._versions[clu_id] = profile["fwVer"]
        self._scheduled.discard(clu_id)
        self._retry_at.pop(clu_id, None)
        if latest := self._compatible(clu_id):
            self._confirmed_offers[clu_id] = (profile_signature(profile), version_key(latest))
        profiles = self.entry.data.get(CONF_CLU_INVENTORY, {}) | self.profiles
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, CONF_CLU_INVENTORY: profiles}
        )
        async_register_clu_mac(self.hass, self.entry.entry_id, clu, profile)
        self.async_register_discovered_modules()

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
        tasks = [task for task in (self._catalog_task, self._inventory_task) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
