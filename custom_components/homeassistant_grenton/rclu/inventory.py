"""Access the rCLU projection of the entry's controller inventory."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant, callback

from ..discovery.inventory import ControllerInventory, async_controller_inventory
from ..domain.api.clu import GrentonCluApi
from ..integration_config import GrentonConfigEntry

if TYPE_CHECKING:
    from .subscriptions import EventObject


class EventInventory:
    def __init__(self, inventory: ControllerInventory) -> None:
        self._inventory = inventory

    def cached(self, api: GrentonCluApi) -> dict[str, EventObject] | None:
        return self._inventory.cached_events(api.clu.id)

    @callback
    def invalidate(self, api: GrentonCluApi) -> None:
        self._inventory.controller_restarted(api.clu.id)

    async def async_objects(self, api: GrentonCluApi) -> dict[str, EventObject]:
        return await self._inventory.async_events(api.clu.id)


@callback
def async_event_inventory(hass: HomeAssistant, entry: GrentonConfigEntry) -> EventInventory:
    return EventInventory(async_controller_inventory(hass, entry))
