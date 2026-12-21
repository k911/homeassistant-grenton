from typing import cast

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.helpers.device_registry import DeviceInfo

from ..base import BaseGrentonEntity
from .thermostat_v2 import GrentonEntityThermostatV2


class GrentonThermostatTargetSensor(BaseGrentonEntity, SensorEntity):
    _attr_translation_key = "thermostat_target_temperature"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_entity_registry_enabled_default = False
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, thermostat: GrentonEntityThermostatV2, id: str) -> None:
        super().__init__(
            thermostat.coordinator,
            id,
            thermostat.label,
            cast(DeviceInfo | None, thermostat.device_info),
        )
        self.thermostat = thermostat
        self.state_object = thermostat.states["targetTemperature"]

    @property
    def native_value(self) -> float | None:
        return self.thermostat.native_target_temperature
