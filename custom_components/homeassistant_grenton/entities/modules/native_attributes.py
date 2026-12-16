"""Map verified Grenton attributes to Home Assistant entity platforms."""

from __future__ import annotations

import re
from collections import defaultdict
from math import isclose, isfinite
from xml.etree import ElementTree as ET

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory, UnitOfElectricPotential
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo

from ...domain.action import GrentonActionAttribute
from ...domain.enums import GrentonActionEventType
from ...domain.native_discovery import (
    IDENTIFIER,
    interface_container,
    readable_features,
)
from ...domain.state_object import GrentonAttributeValueObject
from ...state import GrentonValue
from ..base import BaseGrentonEntity

_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
_RANGE = re.compile(rf"\s*({_NUMBER})\s*-\s*({_NUMBER})\s*")
_WORD_BREAK = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SENSOR_CLASSES = {
    "°C": SensorDeviceClass.TEMPERATURE,
    "V": SensorDeviceClass.VOLTAGE,
    "W": SensorDeviceClass.POWER,
    "mA": SensorDeviceClass.CURRENT,
    "A": SensorDeviceClass.CURRENT,
    "lx": SensorDeviceClass.ILLUMINANCE,
    "hPa": SensorDeviceClass.PRESSURE,
    "ms": SensorDeviceClass.DURATION,
    "s": SensorDeviceClass.DURATION,
}
_UNITLESS = {"", "-", "number", "num", "bool", "string", "scaled", "hex"}
_CONTROLLER_DIAGNOSTICS = {
    "uptime", "firmwareversion", "state", "islocalpower", "busvoltage",
    "cloudconnection", "resetreason", "log", "lastmeasurementsendtime",
    "date", "time", "day", "month", "year", "dayofweek", "hour", "minute", "localtime", "unixtime",
}
_OBJECT_DIAGNOSTICS = {
    "powersupplyvoltage": {"value", "value%"},
    "zwavebattery": {"batterylevel", "battery", "batterypercent"},
    "zwaveconfig": {"nodeid", "failcount", "banned", "repeaters", "repeaterslist", "rssi"},
    "wakeup": {"lastwakeup"},
    "zwavewakeup": {"lastwakeup"},
    "zwaveled": {"overcurrentprotection"},
    "zwaveledrgb": {"overcurrentprotection"},
}
_CHANNEL_CONTROLS = {
    "analogout": {"value"},
    "zwavethermostat": {"mode", "pointvalue", "valveposition"},
    "zwavergbwled": {"red", "green", "blue", "white"},
}


def _numeric_value(value: object) -> float | int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value if value.bit_length() <= 1023 else None
    if isinstance(value, float) and isfinite(value):
        return value
    return None


class NativeAttribute(BaseGrentonEntity):
    """Use the same coordinator and disabled-entity policy as widget bindings."""

    entity_domain: str

    def __init__(self, coordinator, uid, name, device_info, state, *, primary, category, present):
        super().__init__(coordinator, uid, name, device_info)
        self.state_object = state
        self.present = present
        self._attr_entity_registry_enabled_default = primary
        self._attr_entity_category = category
        if present:
            realtime = primary and self.entity_domain in ("binary_sensor", "switch")
            coordinator.register_component_state(
                state, read_mode="realtime" if realtime else "slow", large_value=state.preserve_text,
            )

    @property
    def available(self) -> bool:
        return self.present and super().available and self.coordinator.is_state_fresh(self.state_object)

    def _read_value(self) -> GrentonValue:
        return self.coordinator.get_value_for_component(self.state_object)


class NativeReadout(NativeAttribute, SensorEntity):
    entity_domain = "sensor"

    def __init__(self, *args, unit: str, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.state_object.preserve_text and unit.casefold() not in _UNITLESS:
            self._attr_native_unit_of_measurement = unit
            self._attr_device_class = _SENSOR_CLASSES.get(unit)
            if self._attr_device_class == SensorDeviceClass.VOLTAGE:
                self._attr_suggested_display_precision = 2
            if self._attr_device_class is not None and self.entity_category is None:
                self._attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self):
        value = self._read_value()
        if self.state_object.preserve_text:
            return str(value)[:255] if value is not None else None
        return _numeric_value(value)


class NativeBinaryAttribute(NativeAttribute, BinarySensorEntity):
    entity_domain = "binary_sensor"

    @property
    def is_on(self) -> bool | None:
        value = self._read_value()
        return bool(value) if value in (0, 1) else None


class NativeWritableAttribute(NativeAttribute):
    async def _async_write(self, value: str, event: GrentonActionEventType) -> None:
        if not self.available:
            raise HomeAssistantError("The Grenton attribute is unavailable")
        state = self.state_object
        await self.coordinator.execute_action(GrentonActionAttribute(
            clu_id=state.clu_id, object_name=state.object_name, index=state.index,
            value=value, lua_value=value, event=event,
        ), raise_on_error=True)
        if not await self.coordinator.async_refresh_clu_state(state.clu_id, required_states=[state]):
            raise HomeAssistantError("The CLU did not confirm the new attribute value")
        raw_readback = self._read_value()
        readback = int(raw_readback) if isinstance(raw_readback, bool) else _numeric_value(raw_readback)
        if readback is None or not isclose(readback, float(value)):
            raise HomeAssistantError("The CLU returned a different attribute value")


class NativeSwitch(NativeWritableAttribute, SwitchEntity):
    entity_domain = "switch"

    @property
    def is_on(self) -> bool | None:
        value = self._read_value()
        return bool(value) if value in (0, 1) else None

    async def async_turn_on(self, **kwargs) -> None:
        await self._async_write("1", GrentonActionEventType.ON)

    async def async_turn_off(self, **kwargs) -> None:
        await self._async_write("0", GrentonActionEventType.OFF)


class NativeNumber(NativeWritableAttribute, NumberEntity):
    entity_domain = "number"
    _attr_mode = NumberMode.BOX

    def __init__(self, *args, unit: str, limits: tuple[float, float], step: float, **kwargs):
        super().__init__(*args, **kwargs)
        self._attr_native_min_value, self._attr_native_max_value = limits
        self._attr_native_step = step
        if unit.casefold() not in _UNITLESS:
            self._attr_native_unit_of_measurement = unit

    @property
    def native_value(self):
        return _numeric_value(self._read_value())

    async def async_set_native_value(self, value: float) -> None:
        if _numeric_value(value) is None or not self.native_min_value <= value <= self.native_max_value:
            raise ServiceValidationError("Value outside the Grenton attribute range")
        await self._async_write(str(value), GrentonActionEventType.ON)


class NativeSelect(NativeWritableAttribute, SelectEntity):
    entity_domain = "select"

    def __init__(self, *args, values: dict[str, str], **kwargs):
        super().__init__(*args, **kwargs)
        self._option_values = values
        self._attr_options = list(values)

    @property
    def current_option(self) -> str | None:
        value = _numeric_value(self._read_value())
        if value is None:
            return None
        return next((option for option, native in self._option_values.items() if float(native) == value), None)

    async def async_select_option(self, option: str) -> None:
        if option not in self._option_values:
            raise ServiceValidationError("Invalid Grenton attribute option")
        await self._async_write(self._option_values[option], GrentonActionEventType.ON)


def _setters(interface: ET.Element) -> dict[str, ET.Element]:
    setters: dict[str, list[ET.Element]] = defaultdict(list)
    for method in interface.findall("methods/method"):
        parameters = method.findall("param")
        if method.get("call") == "set" and len(parameters) == 1 and parameters[0].get("type") in ("num", "int"):
            setters[method.get("index", "")].append(parameters[0])
    return {index: matches[0] for index, matches in setters.items() if len(matches) == 1}


def _limits(text: str | None) -> tuple[float, float] | None:
    if text is not None and (match := _RANGE.fullmatch(text)):
        low, high = map(float, match.groups())
        if isfinite(low) and isfinite(high) and low <= high:
            return low, high
    return None


def _attribute_category(
    object_type: str, feature: ET.Element, *, controller: bool, calibrated_input: bool,
) -> EntityCategory | None:
    name = feature.get("name", "").strip().casefold()
    if object_type == "zwaveconfig" and name in {"register", "value"}:
        return EntityCategory.CONFIG
    if feature.get("set") == "true":
        if not controller and (
            (name == "value" and int(feature.attrib["index"]) == 0)
            or name in _CHANNEL_CONTROLS.get(object_type, ())
        ):
            return None
        return EntityCategory.CONFIG
    if (
        (controller and name in _CONTROLLER_DIAGNOSTICS)
        or name in _OBJECT_DIAGNOSTICS.get(object_type, ())
        or (calibrated_input and name == "rawvalue")
    ):
        return EntityCategory.DIAGNOSTIC
    return None


def native_attribute_entities(
    coordinator, *, uid: str, clu_id: str, object_name: str, label: str,
    definition: ET.Element, device_info: DeviceInfo, present: bool = True,
    controller: bool = False, existing_indexes: set[str] | None = None,
) -> list[NativeAttribute]:
    if not re.fullmatch(IDENTIFIER, object_name):
        return []
    interface = interface_container(definition)
    object_type = definition.get("name", "").casefold().replace("_", "")
    features = list(readable_features(definition))
    calibrated_input = object_type == "analogin" and any(
        name == "Value" for _, name, _ in features
    )
    setters = _setters(interface) if not controller else {}
    known = set(existing_indexes or ())
    entities: list[NativeAttribute] = []
    for index, name, feature in features:
        if index in known:
            continue
        known.add(index)
        unit = feature.get("unit", "").strip(" []")
        numeric = feature.get("type") in ("num", "int")
        scaled = feature.get("divisor", "1") != "1"
        binary = numeric and unit == "bool"
        category = _attribute_category(object_type, feature, controller=controller, calibrated_input=calibrated_input)
        primary = not controller and category is None and name == "Value" and index == "0"
        kwargs = {
            "primary": primary, "category": category, "present": present,
        }
        state = GrentonAttributeValueObject(clu_id, object_name, index, preserve_text=not numeric)
        title = " ".join(filter(None, (label, None if primary else _WORD_BREAK.sub(" ", name))))
        args = coordinator, f"{uid}_{index}", title, device_info, state
        if (
            numeric and not scaled and feature.get("set") == "true"
            and feature.get("dependOn") is None and (setter := setters.get(index)) is not None
            and (not setter.get("range") or _limits(setter.get("range")) is not None)
        ):
            setter_limits = _limits(setter.get("range"))
            if binary and (setter_limits is None or setter_limits[0] <= 0 <= 1 <= setter_limits[1]):
                entities.append(NativeSwitch(*args, **kwargs))
                continue
            options = feature.get("enum", "").split(",")
            if len(options) > 1 and all(
                re.fullmatch(_NUMBER, option) and isfinite(float(option))
                and (setter_limits is None or setter_limits[0] <= float(option) <= setter_limits[1])
                for option in options
            ):
                labels = {item.get("value"): item.get("name") for item in feature.findall("enum")}
                values = {labels.get(option) or option: option for option in options}
                if len(values) != len(options):
                    values = {option: option for option in options}
                entities.append(NativeSelect(*args, values=values, **kwargs))
                continue
            if not binary and options == [""] and (limits := _limits(feature.get("range"))) is not None:
                low, high = limits
                if setter_limits is not None:
                    low, high = max(low, setter_limits[0]), min(high, setter_limits[1])
                if low < high:
                    step = 0.1 if any(not value.is_integer() for value in (low, high)) else 1.0
                    if (
                        unit == UnitOfElectricPotential.VOLT
                        and feature.get("type") == setter.get("type") == "num"
                    ):
                        step = 0.01
                    entities.append(
                        NativeNumber(*args, unit=unit, limits=(low, high), step=step, **kwargs)
                    )
                    continue
        if binary:
            entities.append(NativeBinaryAttribute(*args, **kwargs))
        else:
            entities.append(NativeReadout(*args, unit="" if scaled else unit, **kwargs))
    return entities
