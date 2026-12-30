"""Share the event inventory between the listener and options flows."""

import asyncio
from functools import partial

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from ..domain.api.clu import GrentonCluApi
from ..integration_config import GrentonConfigEntry
from ..interface_updates import InterfaceCatalogCoordinator
from ..restarts import clu_restart_signal
from .subscriptions import EventObject, event_objects, load_project


class EventInventory:
    """Keep one event inventory per CLU for the lifetime of its current project."""

    def __init__(
        self, hass: HomeAssistant, catalog: InterfaceCatalogCoordinator | None
    ) -> None:
        self._hass = hass
        self._catalog = catalog
        self._objects: dict[str, dict[str, EventObject]] = {}
        self._tasks: dict[str, asyncio.Task[dict[str, EventObject]]] = {}
        self._closed = False

    def cached(self, api: GrentonCluApi) -> dict[str, EventObject] | None:
        return self._objects.get(api.clu.id)

    @callback
    def prefetch(self, api: GrentonCluApi) -> None:
        if not self._closed and api.clu.id not in self._objects:
            self._task(api)

    async def async_objects(self, api: GrentonCluApi) -> dict[str, EventObject]:
        if self._closed:
            raise OSError("Grenton event inventory is unloaded")
        if (objects := self.cached(api)) is not None:
            return objects
        return await asyncio.shield(self._task(api))

    def _task(self, api: GrentonCluApi) -> asyncio.Task[dict[str, EventObject]]:
        clu_id = api.clu.id
        if (task := self._tasks.get(clu_id)) is None:
            task = self._hass.async_create_background_task(
                self._load(api), f"Grenton event inventory {clu_id}"
            )
            self._tasks[clu_id] = task
            task.add_done_callback(partial(self._loaded, clu_id))
        return task

    async def _load(self, api: GrentonCluApi) -> dict[str, EventObject]:
        if self._catalog is None or (catalog := await self._catalog.async_load_installed()) is None:
            raise ValueError("No installed Grenton interface catalog")
        source, report = await load_project(api)
        return await self._hass.async_add_executor_job(event_objects, source, report, catalog)

    def _loaded(self, clu_id: str, task: asyncio.Task[dict[str, EventObject]]) -> None:
        is_current = self._tasks.get(clu_id) is task
        if is_current:
            del self._tasks[clu_id]
        try:
            objects = task.result()
        except (OSError, ValueError, asyncio.CancelledError):
            # A subsequent request can retry a failed prefetch.
            return
        if is_current:
            self._objects[clu_id] = objects

    @callback
    def invalidate(self, clu_id: str) -> None:
        self._objects.pop(clu_id, None)
        if task := self._tasks.pop(clu_id, None):
            task.cancel()

    @callback
    def close(self) -> None:
        self._closed = True
        for task in self._tasks.values():
            task.cancel()
        self._tasks.clear()
        self._objects.clear()


@callback
def async_event_inventory(hass: HomeAssistant, entry: GrentonConfigEntry) -> EventInventory:
    runtime = entry.runtime_data
    inventory = runtime.rclu_inventory
    if inventory is None:
        inventory = runtime.rclu_inventory = EventInventory(hass, runtime.interface_catalog)

        @callback
        def restarted(clu_id: str) -> None:
            inventory.invalidate(clu_id)
            if listener := runtime.rclu_listener:
                listener.controller_restarted(clu_id)

        entry.async_on_unload(inventory.close)
        entry.async_on_unload(
            async_dispatcher_connect(hass, clu_restart_signal(entry.entry_id), restarted)
        )
    return inventory
