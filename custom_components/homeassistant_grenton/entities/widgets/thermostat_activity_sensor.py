"""Expose the thermostat's control activity as a recordable state."""

from typing import cast

from homeassistant.components.climate import HVACAction
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.helpers.device_registry import DeviceInfo

from ...domain.state_object import GrentonStateObject
from ..base import BaseGrentonEntity
from .thermostat_v2 import GrentonEntityThermostatV2


class GrentonThermostatActivitySensor(BaseGrentonEntity, SensorEntity):
    _attr_translation_key = "thermostat_activity"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_registry_enabled_default = False
    _attr_options = ["off", "idle", "heating", "cooling"]

    def __init__(self, thermostat: GrentonEntityThermostatV2, id: str) -> None:
        super().__init__(
            thermostat.coordinator,
            id,
            thermostat.label,
            cast(DeviceInfo | None, thermostat.device_info),
        )
        self.thermostat = thermostat

    @property
    def state_sources(self) -> list[GrentonStateObject]:
        states = self.thermostat.states
        action = self.thermostat.hvac_action
        if action == HVACAction.OFF:
            return [states["state"]]
        if action == HVACAction.IDLE:
            return [states["state"], states["controlOutValue"]]
        return self.read_sources

    @property
    def read_sources(self) -> list[GrentonStateObject]:
        states = self.thermostat.states
        return [
            states[key]
            for key in ("state", "controlOutValue", "controlDirection")
            if key in states
        ]

    @property
    def native_value(self) -> str | None:
        action = self.thermostat.hvac_action
        return action.value if action is not None else None
