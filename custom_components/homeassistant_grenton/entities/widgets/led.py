from dataclasses import replace
from typing import Any

from homeassistant.components.light import ATTR_BRIGHTNESS, ATTR_HS_COLOR, LightEntity
from homeassistant.components.light.const import ColorMode
from homeassistant.helpers.device_registry import DeviceInfo

from ...coordinator import GrentonCoordinator
from ...domain.action import GrentonAction
from ...domain.state_object import GrentonStateObject
from ...domain.utils.ranges import map_range
from ..base import BaseGrentonEntity


class GrentonEntityLed(BaseGrentonEntity, LightEntity): # pyright: ignore[reportIncompatibleVariableOverride]
    """LED light entity."""

    _attr_supported_color_modes = {ColorMode.HS}
    _attr_color_mode = ColorMode.HS

    def __init__(
        self,
        coordinator: GrentonCoordinator,
        id: str,
        label: str,
        state_object: GrentonStateObject,
        action_on: GrentonAction,
        action_off: GrentonAction,
        hue_action: GrentonAction,
        hue_state_object: GrentonStateObject,
        hue_range: tuple[float, float],
        saturation_action: GrentonAction,
        saturation_state_object: GrentonStateObject,
        saturation_range: tuple[float, float],
        brightness_action: GrentonAction,
        brightness_state_object: GrentonStateObject,
        brightness_range: tuple[float, float],
        device_info: DeviceInfo | None = None,
    ) -> None:
        """Initialize dimmer light entity."""
        LightEntity.__init__(self)
        BaseGrentonEntity.__init__(self, coordinator, id, label, device_info)
        self.min = min
        self.max = max
        self.state_object = state_object
        self.action_on = action_on
        self.action_off = action_off
        self.hue_action = hue_action
        self.hue_state_object = hue_state_object
        self.hue_range = hue_range
        self.saturation_action = saturation_action
        self.saturation_state_object = saturation_state_object
        self.saturation_range = saturation_range
        self.brightness_action = brightness_action
        self.brightness_state_object = brightness_state_object
        self.brightness_range = brightness_range
        self._command_lock = coordinator.light_command_lock(hue_action)
        
        # Register state with coordinator
        coordinator.register_component_state(state_object)
        coordinator.register_component_state(hue_state_object)
        coordinator.register_component_state(saturation_state_object)
        coordinator.register_component_state(brightness_state_object)

    @property
    def state_sources(self) -> list[GrentonStateObject]:
        return [self.state_object, self.hue_state_object,
                self.saturation_state_object, self.brightness_state_object]

    @property
    def is_on(self) -> bool | None: # pyright: ignore[reportIncompatibleVariableOverride]
        """Return whether the light is on."""
        value = self.coordinator.get_value_for_component(self.state_object)
        if value is None:
            return None
        return bool(value)

    @property
    def brightness(self) -> int | None: # pyright: ignore[reportIncompatibleVariableOverride]
        """Return the brightness of the light (0-255)."""
        value = self.coordinator.get_value_for_component(self.brightness_state_object)
        if value is None:
            return None
        # Convert from device range to Home Assistant range (0-255)
        return int(map_range(self.brightness_range, (0, 255), float(value)))
    
    @property
    def hs_color(self) -> tuple[float, float] | None: # pyright: ignore[reportIncompatibleVariableOverride]
        hue_value = self.coordinator.get_value_for_component(self.hue_state_object)
        saturation_value = self.coordinator.get_value_for_component(self.saturation_state_object)
        if hue_value is None or saturation_value is None:
            return None
        hue = map_range(self.hue_range, (0, 360), float(hue_value))
        saturation = map_range(self.saturation_range, (0, 100), float(saturation_value))
        return (hue, saturation)

    async def async_turn_on(self, **kwargs: Any):
        """Turn the light on."""
        async with self._command_lock:
            if ATTR_HS_COLOR in kwargs:
                hue, saturation = kwargs[ATTR_HS_COLOR]
                hue_value = map_range((0, 360), self.hue_range, hue)
                saturation_value = map_range((0, 100), self.saturation_range, saturation)
                await self.coordinator.execute_action(
                    replace(self.hue_action, value=str(round(hue_value, 2)))
                )
                await self.coordinator.execute_action(
                    replace(self.saturation_action, value=str(round(saturation_value, 2)))
                )
            if ATTR_BRIGHTNESS in kwargs:
                value = map_range((0, 255), self.brightness_range, kwargs[ATTR_BRIGHTNESS])
                await self.coordinator.execute_action(
                    replace(self.brightness_action, value=str(round(value, 2)))
                )
            await self.coordinator.execute_action(self.action_on)

    async def async_turn_off(self, **kwargs: Any):
        """Turn the light off."""
        async with self._command_lock:
            await self.coordinator.execute_action(self.action_off)
