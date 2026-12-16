"""Built-in CLU diagnostics and cloud configuration."""

from math import isfinite
from typing import Any, ClassVar

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import (
    EntityCategory,
    UnitOfElectricPotential,
    UnitOfTime,
)
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from ...coordinator import GrentonCoordinator
from ...domain.action import GrentonActionAttribute
from ...domain.api.firmware_catalog import firmware_display_version
from ...domain.clu import GrentonClu
from ...domain.device_types import attribute_index
from ...domain.enums import GrentonActionEventType
from ...domain.state_object import GrentonAttributeValueObject
from ...state import GrentonValue
from ..base import GrentonStateEntity
from .clu import GrentonCluEntity, clu_device_info
from .clu_diagnostics import connection_diagnostics
from .clu_variables import custom_variable_entities


def _boolean(value: GrentonValue) -> bool | None:
    """Treat missing or invalid values as unknown, rather than disconnected."""
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("true", "1"):
            return True
        if normalized in ("false", "0"):
            return False
    return None


class GrentonCluStateEntity(GrentonStateEntity):
    """A built-in attribute belonging to the existing CLU device."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: GrentonCoordinator,
        clu: GrentonClu,
        attribute: str,
        key: str,
        *,
        read_mode: str = "realtime",
    ) -> None:
        super().__init__(coordinator)
        self.clu = clu
        if (index := attribute_index(clu.device_type, attribute)) is None:
            raise ValueError(f"CLU {clu.id} does not support {attribute}")
        self.state_object = GrentonAttributeValueObject(clu.id, clu.object_name, index)
        self._attr_unique_id = f"clu_{clu.id}_{key.removeprefix('clu_')}"
        self._attr_translation_key = key
        self._attr_device_info = clu_device_info(clu)
        coordinator.register_component_state(self.state_object, read_mode=read_mode)

    @property
    def _value(self) -> GrentonValue:
        return self.coordinator.get_value_for_component(self.state_object)


class GrentonCluUptime(GrentonCluStateEntity, SensorEntity):
    """Elapsed running time reported by the CLU, in seconds."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: GrentonCoordinator, clu: GrentonClu) -> None:
        # Uptime changes continuously. Subscribing to it makes the CLU send
        # the entire realtime group on every tick, even if other values stay put.
        super().__init__(coordinator, clu, "Uptime", "clu_uptime", read_mode="slow")

    @property
    def native_value(self) -> int | None:
        value = self._value
        if isinstance(value, bool) or value is None:
            return None
        try:
            seconds = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if seconds < 0 or (isinstance(value, float) and seconds != value):
            return None
        return seconds


class GrentonCluCloudConnection(GrentonCluStateEntity, BinarySensorEntity):
    """Report cloud connectivity independently of the connector setting."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, coordinator: GrentonCoordinator, clu: GrentonClu) -> None:
        super().__init__(
            coordinator, clu, "CloudConnection", "clu_cloud_connection", read_mode="slow"
        )

    @property
    def is_on(self) -> bool | None:
        return _boolean(self._value)


class GrentonCluFirmwareVersion(GrentonCluStateEntity, SensorEntity):
    """Expose firmware version and keep the device metadata up to date."""

    _attr_icon = "mdi:chip"

    def __init__(self, coordinator: GrentonCoordinator, clu: GrentonClu) -> None:
        super().__init__(
            coordinator, clu, "FirmwareVersion", "clu_firmware_version", read_mode="slow"
        )

    @property
    def native_value(self) -> str | None:
        value = self._value
        return (
            firmware_display_version(str(value))
            if value is not None and value != "" and not isinstance(value, bool)
            else None
        )

    @property
    def device_info(self) -> DeviceInfo:
        info = clu_device_info(self.clu)
        if version := self.native_value:
            info.sw_version = version
        return info

    @callback
    def _handle_coordinator_update(self) -> None:
        if (
            (version := self.native_value)
            and (entry := self.registry_entry)
            and entry.device_id
        ):
            registry = dr.async_get(self.hass)
            device = registry.async_get(entry.device_id)
            if isinstance(device, dr.DeviceEntry) and device.sw_version != version:
                registry.async_update_device(device.id, sw_version=version)
        super()._handle_coordinator_update()


class GrentonCluUseCloud(GrentonCluStateEntity, SwitchEntity):
    """Configure the CLU's cloud connector through its boolean attribute."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:cloud-outline"

    def __init__(self, coordinator: GrentonCoordinator, clu: GrentonClu) -> None:
        super().__init__(
            coordinator, clu, "UseCloud", "clu_use_cloud", read_mode="slow"
        )

    @property
    def is_on(self) -> bool | None:
        return _boolean(self._value)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set_enabled(False)

    async def _set_enabled(self, enabled: bool) -> None:
        literal = "true" if enabled else "false"
        action = GrentonActionAttribute(
            clu_id=self.clu.id,
            object_name=self.state_object.object_name,
            index=self.state_object.index,
            event=GrentonActionEventType.ON if enabled else GrentonActionEventType.OFF,
            value=literal,
            lua_value=literal,
        )
        await self.coordinator.execute_action(action, raise_on_error=True)
        await self.coordinator.async_refresh_clu_state(self.clu.id)


class GrentonCluBusVoltage(GrentonCluStateEntity, SensorEntity):
    """Monitor bus voltage on CLU types that provide this attribute."""

    _attr_device_class = SensorDeviceClass.VOLTAGE
    _attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: GrentonCoordinator, clu: GrentonClu) -> None:
        super().__init__(
            coordinator, clu, "BusVoltage", "clu_bus_voltage", read_mode="slow"
        )

    @property
    def native_value(self) -> float | None:
        value = self._value
        if value is None or isinstance(value, bool) or value == "":
            return None
        try:
            voltage = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return voltage if isfinite(voltage) else None


def _integer(value: GrentonValue) -> int | None:
    """Parse an integer code without coercing booleans or fractional numbers."""
    if value is None or isinstance(value, bool):
        return None
    try:
        code = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if isinstance(value, float) and code != value:
        return None
    return code


class _GrentonCluEnum(GrentonCluStateEntity, SensorEntity):
    """Translate known codes while retaining unknown raw values for diagnosis."""

    _attr_device_class = SensorDeviceClass.ENUM
    codes: ClassVar[dict[int, str]]

    def __init__(
        self, coordinator: GrentonCoordinator, clu: GrentonClu, attribute: str, key: str,
    ) -> None:
        super().__init__(coordinator, clu, attribute, key, read_mode="slow")
        self._attr_options = list(self.codes.values())

    @property
    def native_value(self) -> str | None:
        code = _integer(self._value)
        return self.codes.get(code) if code is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"raw_value": self._value}


class GrentonCluNativeState(_GrentonCluEnum):
    """Native CLU state, including emergency and module failure states."""

    _attr_icon = "mdi:state-machine"
    codes: ClassVar[dict[int, str]] = {
        0: "system_starting", 1: "system_ok", 2: "telnet_logging", 3: "emergency",
        4: "critical_error", 5: "monitor", 6: "module_not_responding",
        7: "zwave_inclusion", 8: "zwave_exclusion", 9: "zwave_busy",
        10: "zwave_error", 11: "zwave_success",
    }

    def __init__(self, coordinator: GrentonCoordinator, clu: GrentonClu) -> None:
        super().__init__(coordinator, clu, "State", "clu_state")


class GrentonCluTelnetLogLevel(_GrentonCluEnum):
    """Native verbosity setting, independent of the single Telnet connection."""

    _attr_icon = "mdi:format-list-bulleted"
    codes: ClassVar[dict[int, str]] = {0: "off", 1: "error", 2: "warning", 3: "info", 4: "debug"}

    def __init__(self, coordinator: GrentonCoordinator, clu: GrentonClu) -> None:
        super().__init__(coordinator, clu, "TelnetLogLevel", "clu_telnet_log_level")


class GrentonCluResetReason(_GrentonCluEnum):
    """Reported reset classification on controller families that expose it."""

    _attr_icon = "mdi:restart-alert"
    codes: ClassVar[dict[int, str]] = {
        0: "power_on", 1: "external_reset", 2: "configuration_reload", 3: "system_exception",
    }

    def __init__(self, coordinator: GrentonCoordinator, clu: GrentonClu) -> None:
        super().__init__(coordinator, clu, "ResetReason", "clu_reset_reason")


class GrentonCluDebugLogging(GrentonCluStateEntity, SwitchEntity):
    """Enable native DEBUG output, or disable native logging with OFF."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:bug-outline"

    def __init__(self, coordinator: GrentonCoordinator, clu: GrentonClu) -> None:
        super().__init__(
            coordinator, clu, "TelnetLogLevel", "clu_debug_logging", read_mode="slow",
        )

    @property
    def is_on(self) -> bool | None:
        level = _integer(self._value)
        return level == 4 if level in GrentonCluTelnetLogLevel.codes else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set_level(4)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set_level(0)

    async def _set_level(self, level: int) -> None:
        literal = str(level)
        action = GrentonActionAttribute(
            clu_id=self.clu.id,
            object_name=self.state_object.object_name,
            index=self.state_object.index,
            event=GrentonActionEventType.ON if level else GrentonActionEventType.OFF,
            value=literal,
            lua_value=literal,
        )
        await self.coordinator.execute_action(action, raise_on_error=True)
        await self.coordinator.async_refresh_clu_state(
            self.clu.id, required_states=[self.state_object],
        )


def clu_entities(coordinator: GrentonCoordinator, clu: GrentonClu) -> list[Entity]:
    """Discover built-in entities independently of mobile-interface widgets."""
    controller = GrentonCluEntity(coordinator, clu)
    entities: list[Entity] = [controller]
    for attribute, entity_class in (
        ("Uptime", GrentonCluUptime),
        ("CloudConnection", GrentonCluCloudConnection),
        ("UseCloud", GrentonCluUseCloud),
        ("FirmwareVersion", GrentonCluFirmwareVersion),
        ("BusVoltage", GrentonCluBusVoltage),
        ("State", GrentonCluNativeState),
        ("TelnetLogLevel", GrentonCluTelnetLogLevel),
        ("ResetReason", GrentonCluResetReason),
        ("TelnetLogLevel", GrentonCluDebugLogging),
    ):
        if attribute_index(clu.device_type, attribute) is not None:
            entities.append(entity_class(coordinator, clu))
    entities.extend(connection_diagnostics(coordinator, clu))
    entities.extend(custom_variable_entities(coordinator, clu))
    return entities
