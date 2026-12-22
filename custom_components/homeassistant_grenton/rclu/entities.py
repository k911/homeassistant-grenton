"""Status sensors and controls for the virtual HA_RCLU device."""

import re
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.components.button import ButtonEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from ..const import DOMAIN
from ..coordinator import GrentonCoordinator
from ..domain.clu import GrentonClu
from ..domain.state_object import GrentonVariableValueObject
from ..entities.base import GrentonStateEntity
from ..entities.clu.clu import clu_device_info
from .listener import Listener
from .subscriptions import VERSION_VARIABLE as VERSION_VARIABLE

SERVICE = "rclu_listener"


class ListenerRunning(BinarySensorEntity):
    """Report socket ownership even if no controller is currently connected."""

    _attr_has_entity_name = True
    _attr_translation_key = "rclu_running"
    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_should_poll = False

    def __init__(self, listener: Listener) -> None:
        self.listener = listener
        self._attr_device_info = listener.status.device_info
        self._attr_unique_id = f"{listener.status.unique_id}_running"

    @property
    def is_on(self) -> bool:
        return self.listener.endpoint is not None

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                self.listener.signal,
                self.async_write_ha_state,
            )
        )


class ListenerButton(ButtonEntity):
    """Forward the caller's context so the admin service checks permissions."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    def __init__(self, listener: Listener, command: str) -> None:
        self.command = command
        self._attr_device_info = listener.status.device_info
        self._attr_unique_id = f"{listener.status.unique_id}_{command}"
        self._attr_translation_key = f"rclu_{command}"
        self._attr_icon = "mdi:play" if command == "start" else "mdi:stop"

    async def async_press(self) -> None:
        await self.hass.services.async_call(
            DOMAIN,
            SERVICE,
            {"command": self.command},
            blocking=True,
            context=self._context,
        )


class _LibraryStatus(GrentonStateEntity):
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: GrentonCoordinator,
        clu: GrentonClu,
        state: GrentonVariableValueObject,
        unique_id: str,
    ) -> None:
        super().__init__(coordinator)
        self.clu = clu
        self._attr_device_info = clu_device_info(clu)
        self._attr_unique_id = unique_id
        self.state_object = state

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.coordinator.is_state_fresh(self.state_object)
            and self.coordinator.connection_health[self.clu.id].connected is not False
        )

    @property
    def _version(self) -> str | None:
        if not self.available:
            return None
        version = self.coordinator.state.get_value_for_component(self.state_object)
        if version is None:
            return "not_initialized"
        if isinstance(version, str) and re.fullmatch(
            r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", version
        ):
            return version
        return None

    @property
    def _installed(self) -> bool | None:
        version = self._version
        return version != "not_initialized" if version is not None else None


class LibraryVersion(_LibraryStatus, SensorEntity):
    _attr_translation_key = "rclu_library_version"
    _attr_icon = "mdi:script-text-outline"

    @property
    def native_value(self) -> str | None:
        return self._version

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "controller": self.clu.name,
            "clu_id": self.clu.id,
            "initialized": self._installed,
            "last_polled": self.coordinator.last_polled(self.state_object),
        }


class LibraryInstalled(_LibraryStatus, BinarySensorEntity):
    _attr_translation_key = "rclu_library_installed"
    _attr_icon = "mdi:script-check-outline"

    @property
    def is_on(self) -> bool | None:
        return self._installed


def library_entities(
    coordinator: GrentonCoordinator, clu: GrentonClu, entry_id: str
) -> tuple[LibraryVersion, LibraryInstalled]:
    state = GrentonVariableValueObject(clu.id, "", VERSION_VARIABLE, preserve_text=True)
    coordinator.register_component_state(state, read_mode="slow")
    prefix = f"{entry_id}_rclu_listener_{clu.id}"
    return (
        LibraryVersion(coordinator, clu, state, f"{prefix}_version"),
        LibraryInstalled(coordinator, clu, state, f"{prefix}_installed"),
    )
