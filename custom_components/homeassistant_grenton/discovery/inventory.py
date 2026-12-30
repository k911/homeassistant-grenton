"""Share one controller scan between physical configuration and rCLU."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from ..const import DOMAIN
from ..domain.api.clu import GrentonCluApi
from ..domain.native_discovery import NativeModuleRecord
from ..integration_config import GrentonConfigEntry
from ..interface_updates import CATALOG_ERRORS, InterfaceCatalogCoordinator
from ..restarts import clu_restart_signal
from .physical import (
    PhysicalDiscovery,
    _unsupported_saved_modules,
    async_discover_physical_devices,
    async_scan_clu_inventory,
)
from .variables import CluVariableInventory, async_collect_clu_variables

if TYPE_CHECKING:
    from ..rclu.subscriptions import EventObject

_LOGGER = logging.getLogger(__name__)
_RETAINED = f"{DOMAIN}_retained_controller_inventory"
type _ManualRefresh = tuple[Path | None, dict[str, CluVariableInventory]]


@dataclass(frozen=True)
class _Survey:
    catalog: Path | None
    physical: PhysicalDiscovery
    events: dict[str, EventObject] | None = None


@dataclass(frozen=True)
class _RetainedPhysical:
    endpoint: tuple[str, str, int]
    catalog: Path
    modules: dict[str, NativeModuleRecord]


def _endpoint(api: GrentonCluApi) -> tuple[str, str, int]:
    clu = api.clu
    return clu.serial_number, clu.ip, clu.port


class ControllerInventory:
    """Keep derived inventory in memory and coalesce concurrent scans."""

    def __init__(
        self,
        hass: HomeAssistant,
        catalog: InterfaceCatalogCoordinator | None,
        apis: dict[str, GrentonCluApi],
        retained: dict[str, _RetainedPhysical],
    ) -> None:
        self._hass = hass
        self._catalog = catalog
        self._apis = apis
        self._retained = retained
        self._physical: dict[str, PhysicalDiscovery] = {}
        self._events: dict[str, dict[str, EventObject]] = {}
        self._tasks: dict[str, asyncio.Task[_Survey]] = {}
        self._manual: asyncio.Task[_ManualRefresh] | None = None
        self.closed = False
        installed = catalog.data.installed if catalog else None
        for clu_id, stored in tuple(retained.items()):
            if (
                (api := apis.get(clu_id)) is not None
                and stored.endpoint == _endpoint(api)
                and stored.catalog == installed
            ):
                self._physical[clu_id] = PhysicalDiscovery(modules=dict(stored.modules))
            else:
                del retained[clu_id]

    @callback
    def prefetch(self, clu_id: str | None = None) -> None:
        if self.closed:
            return
        for key in self._apis if clu_id is None else (clu_id,):
            if key in self._apis and key not in self._events:
                self._scan_task(key)

    def cached_events(self, clu_id: str) -> dict[str, EventObject] | None:
        return self._events.get(clu_id)

    async def async_events(self, clu_id: str) -> dict[str, EventObject]:
        if self.closed or clu_id not in self._apis:
            raise OSError("Grenton controller inventory is unavailable")
        if (events := self.cached_events(clu_id)) is not None:
            return events
        survey = await self._await_scan(clu_id, self._scan_task(clu_id))
        if survey.catalog is None:
            raise ValueError("No installed Grenton interface catalog")
        if survey.events is None:
            raise OSError("Controller event inventory unavailable")
        return survey.events

    def cached_discovery(self) -> PhysicalDiscovery:
        discovered = PhysicalDiscovery(in_progress=(
            any(not task.done() for task in self._tasks.values())
            or (self._manual is not None and not self._manual.done())
        ))
        for result in self._physical.values():
            discovered.modules.update(result.modules)
            discovered.profiles.update(result.profiles)
            discovered.variables.update(result.variables)
            discovered.complete_buses.update(result.complete_buses)
            discovered.unsupported_modules.update(result.unsupported_modules)
            if result.warning:
                discovered.warning = result.warning
        return discovered

    async def async_refresh(
        self, previous: dict[str, NativeModuleRecord], interface: dict[str, Any],
    ) -> PhysicalDiscovery:
        if self._manual is None or self._manual.done():
            self._manual = self._hass.async_create_background_task(
                self._refresh_all(interface), "Refresh Grenton controller inventory"
            )
            self._manual.add_done_callback(self._refreshed)
        catalog, variables = await asyncio.shield(self._manual)
        result = self.cached_discovery()
        if catalog is None:
            result.warning = "physical_catalog_unavailable"
            result.variables = variables
            result.profiles.clear()
        elif unchecked := {
            key: module for key, module in previous.items()
            if key not in result.modules and key not in result.unsupported_modules
        }:
            result.unsupported_modules.update(await self._hass.async_add_executor_job(
                _unsupported_saved_modules, catalog, unchecked,
            ))
        return result

    async def _refresh_all(self, interface: dict[str, Any]) -> _ManualRefresh:
        pending = dict(self._tasks)
        try:
            catalog = await self._catalog.async_ensure_catalog() if self._catalog is not None else None
        except CATALOG_ERRORS as error:
            _LOGGER.debug("Could not load the Grenton interface catalog (%s)", error)
            catalog = None
        if catalog is None:
            return None, await async_collect_clu_variables(self._hass, interface, {})

        async def refresh(clu_id: str) -> None:
            task = self._tasks.get(clu_id) or pending.get(clu_id) or self._scan_task(clu_id, catalog)
            result = await self._await_scan(clu_id, task, catalog)
            if result.catalog != catalog:
                await self._await_scan(clu_id, self._scan_task(clu_id, catalog), catalog)

        await asyncio.gather(*(refresh(clu_id) for clu_id in self._apis))
        return catalog, {}

    def _refreshed(self, task: asyncio.Task[_ManualRefresh]) -> None:
        if self._manual is task:
            self._manual = None

    def _scan_task(self, clu_id: str, catalog: Path | None = None) -> asyncio.Task[_Survey]:
        if (task := self._tasks.get(clu_id)) is not None:
            return task
        self._mark_stale(clu_id)
        task = self._hass.async_create_background_task(
            self._run_scan(clu_id, catalog), f"Grenton controller inventory {clu_id}", eager_start=False,
        )
        self._tasks[clu_id] = task
        return task

    async def _run_scan(self, clu_id: str, catalog: Path | None) -> _Survey:
        task = asyncio.current_task()
        try:
            survey = await self._scan(self._apis[clu_id], catalog)
            if self._tasks.get(clu_id) is task:
                self._publish_scan(clu_id, survey)
            return survey
        finally:
            if self._tasks.get(clu_id) is task:
                del self._tasks[clu_id]

    async def _await_scan(
        self, clu_id: str, task: asyncio.Task[_Survey], catalog: Path | None = None
    ) -> _Survey:
        while True:
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                # Restart invalidation can replace the scan while a form is waiting.
                caller = asyncio.current_task()
                if (
                    self.closed or self._tasks.get(clu_id) is task
                    or (caller is not None and caller.cancelling())
                ):
                    raise
                task = self._scan_task(clu_id, catalog)

    async def _scan(self, api: GrentonCluApi, catalog: Path | None) -> _Survey:
        if catalog is None and self._catalog is not None:
            try:
                catalog = await self._catalog.async_load_installed()
            except CATALOG_ERRORS as error:
                _LOGGER.debug("Could not load the Grenton interface catalog (%s)", error)
        if catalog is None:
            return _Survey(None, PhysicalDiscovery(warning="physical_catalog_unavailable"))
        try:
            scan = await async_scan_clu_inventory(self._hass, api.clu, api.encryption, catalog)
        except (OSError, ValueError) as error:
            _LOGGER.debug("Could not scan CLU %s inventory (%s)", api.clu.id, error)
            return _Survey(catalog, PhysicalDiscovery(warning="physical_controller_unavailable"))
        events = None
        if scan.project is not None:
            from ..rclu.subscriptions import event_objects

            try:
                events = await self._hass.async_add_executor_job(event_objects, scan.project)
            except (OSError, ValueError) as error:
                _LOGGER.debug("Could not match CLU %s events (%s)", api.clu.id, error)
        return _Survey(catalog, scan.physical, events)

    def _publish_scan(self, clu_id: str, survey: _Survey) -> None:
        result = survey.physical
        previous = self._physical.get(clu_id)
        retained = self._retained.get(clu_id)
        if previous is not None and (
            retained is None or survey.catalog is None or retained.catalog == survey.catalog
        ):
            complete = result.complete_buses.get(clu_id, ())
            stale = {
                key: module for key, module in previous.modules.items()
                if module["bus"] not in complete and key not in result.unsupported_modules
            }
            result = replace(result, modules={**stale, **result.modules})
        self._physical[clu_id] = result
        if survey.catalog is not None:
            self._retained[clu_id] = _RetainedPhysical(
                _endpoint(self._apis[clu_id]), survey.catalog, result.modules,
            )
        if survey.events is not None:
            self._events[clu_id] = survey.events

    def _mark_stale(self, clu_id: str) -> None:
        self._events.pop(clu_id, None)
        if (previous := self._physical.get(clu_id)) is not None:
            self._physical[clu_id] = replace(previous, complete_buses={})

    @callback
    def controller_restarted(self, clu_id: str) -> None:
        self._mark_stale(clu_id)
        if (task := self._tasks.pop(clu_id, None)) is not None:
            task.cancel()
        self.prefetch(clu_id)

    @callback
    def close(self) -> None:
        self.closed = True
        if self._manual is not None:
            self._manual.cancel()
        for task in self._tasks.values():
            task.cancel()
        self._tasks.clear()
        self._events.clear()
        self._physical.clear()


@callback
def async_controller_inventory(hass: HomeAssistant, entry: GrentonConfigEntry) -> ControllerInventory:
    runtime = entry.runtime_data
    if (inventory := runtime.controller_inventory) is not None:
        return inventory
    all_retained: WeakKeyDictionary[GrentonConfigEntry, dict[str, _RetainedPhysical]] = (
        hass.data.setdefault(_RETAINED, WeakKeyDictionary())
    )
    inventory = runtime.controller_inventory = ControllerInventory(
        hass, runtime.interface_catalog, runtime.coordinator._apis, all_retained.setdefault(entry, {}),
    )

    @callback
    def restarted(clu_id: str) -> None:
        inventory.controller_restarted(clu_id)
        if listener := runtime.rclu_listener:
            listener.controller_restarted(clu_id)

    entry.async_on_unload(inventory.close)
    entry.async_on_unload(async_dispatcher_connect(hass, clu_restart_signal(entry.entry_id), restarted))
    return inventory


def cached_device_discovery(entry: GrentonConfigEntry) -> PhysicalDiscovery:
    runtime = getattr(entry, "runtime_data", None)
    if runtime is None or runtime.controller_inventory is None:
        return PhysicalDiscovery()
    return runtime.controller_inventory.cached_discovery()


async def async_refresh_device_inventory(
    hass: HomeAssistant, entry: GrentonConfigEntry, previous: dict[str, NativeModuleRecord]
) -> PhysicalDiscovery:
    if getattr(entry, "runtime_data", None) is None:
        return await async_discover_physical_devices(hass, entry.data["interface"], previous)
    inventory = async_controller_inventory(hass, entry)
    if inventory.closed:
        return await async_discover_physical_devices(hass, entry.data["interface"], previous)
    return await inventory.async_refresh(previous, entry.data["interface"])
