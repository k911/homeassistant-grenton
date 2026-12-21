"""Configuration entities for the limits of a Grenton thermostat."""

from typing import cast

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.util.unit_conversion import TemperatureDeltaConverter

from ...domain.state_object import GrentonStateObject
from ..base import BaseGrentonEntity
from .thermostat_v2 import MAXIMUM_SCHEDULE_TEMPERATURE, GrentonEntityThermostatV2


class GrentonThermostatLimitNumber(BaseGrentonEntity, NumberEntity):
    """Change a limit through the thermostat's schedule transaction."""

    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(
        self, thermostat: GrentonEntityThermostatV2, id: str, minimum: bool
    ) -> None:
        super().__init__(
            thermostat.coordinator,
            id,
            thermostat.label,
            cast(DeviceInfo | None, thermostat.device_info),
        )
        self.thermostat = thermostat
        self._minimum = minimum
        self._binding = "minTemperature" if minimum else "maxTemperature"
        self.state_object = thermostat.states[self._binding]
        self._attr_translation_key = (
            "thermostat_minimum" if minimum else "thermostat_maximum"
        )
        self._attr_native_min_value = 0.0 if minimum else 1.5
        self._attr_native_max_value = (
            MAXIMUM_SCHEDULE_TEMPERATURE - 0.5
            if minimum
            else MAXIMUM_SCHEDULE_TEMPERATURE
        )

    @property
    def read_sources(self) -> list[GrentonStateObject]:
        return [self.state_object, self.thermostat.states["mode"]]

    @property
    def native_step(self) -> float:
        # Home Assistant uses this value as the step in the displayed unit.
        return TemperatureDeltaConverter.convert(
            0.5,
            UnitOfTemperature.CELSIUS,
            self.unit_of_measurement
            if self.hass is not None
            else UnitOfTemperature.CELSIUS,
        )

    @property
    def native_value(self) -> float | None:
        return self.thermostat._number(self._binding)

    async def async_set_native_value(self, value: float) -> None:
        await self.thermostat.async_set_temperature_limit(self._minimum, value)
