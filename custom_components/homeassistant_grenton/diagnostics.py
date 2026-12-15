"""Export catalog matching details without including project identifiers."""

from typing import TypedDict

from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry

from .const import DOMAIN
from .discovery.physical import CONF_PHYSICAL_MODULES
from .domain.module_inventory import ModuleBus, inventory_firmware, inventory_number
from .domain.native_discovery import (
    NativeModuleRecord,
    interface_container,
    native_methods,
)
from .entities.modules.physical_devices import NativeModule
from .entity_groups import PHYSICAL
from .integration_config import GrentonConfigEntry


class InventoryDiagnostics(TypedDict):
    bus: ModuleBus
    model: str | None
    hardware_type: int | None
    hardware_revision: int | None
    firmware_type: int | None
    firmware_api: int | None
    firmware: str | None


class InterfaceDiagnostics(TypedDict):
    object_class: int
    channel: int
    descriptor: str
    features: list[dict[str, str | list[dict[str, str]]]]
    methods: list[dict[str, str | list[dict[str, str]]]]
    events: list[dict[str, str]]


class ModuleDiagnostics(TypedDict):
    inventory: InventoryDiagnostics
    catalog_match: bool
    object_classes: list[int]
    interfaces: list[InterfaceDiagnostics]


class DeviceDiagnostics(TypedDict):
    model: str | None
    model_id: str | None
    firmware: str | None


def _module_diagnostics(
    record: NativeModuleRecord, module: NativeModule | None,
) -> ModuleDiagnostics:
    interfaces: list[InterfaceDiagnostics] = []
    if module is not None:
        for obj, native in module.objects:
            interface = interface_container(native.element)
            interfaces.append({
                "object_class": obj["class"],
                "channel": obj["channel"],
                "descriptor": native.descriptor,
                "features": [
                    {**feature.attrib, "options": [dict(item.attrib) for item in feature.findall("enum")]}
                    for feature in interface.findall("features/feature")
                ],
                "methods": native_methods(native.element),
                "events": [dict(event.attrib) for event in interface.findall("events/event")],
            })
    return {
        "inventory": {
            "bus": record["bus"],
            "model": record.get("model"),
            "hardware_type": inventory_number(record.get("hardware_type")),
            "hardware_revision": inventory_number(record.get("hardware_revision")),
            "firmware_type": inventory_number(record.get("firmware_type")),
            "firmware_api": inventory_number(record.get("firmware_api")),
            "firmware": inventory_firmware(record.get("firmware")),
        },
        "catalog_match": module is not None,
        "object_classes": sorted({obj["class"] for obj in record.get("objects", ())}),
        "interfaces": interfaces,
    }


async def async_get_device_diagnostics(
    hass: HomeAssistant, config_entry: GrentonConfigEntry, device: DeviceEntry,
) -> ModuleDiagnostics | DeviceDiagnostics:
    modules = config_entry.runtime_data.native_modules
    physical = next(
        (subentry for subentry in config_entry.subentries.values() if subentry.subentry_type == PHYSICAL),
        None,
    )
    saved: dict[str, NativeModuleRecord] = physical.data.get(CONF_PHYSICAL_MODULES, {}) if physical else {}
    for domain, identifier in device.identifiers:
        if domain != DOMAIN:
            continue
        if (module := modules.get(identifier)) is not None:
            return _module_diagnostics(module.inventory, module)
        if (record := saved.get(identifier)) is not None:
            return _module_diagnostics(record, None)
    return {"model": device.model, "model_id": device.model_id, "firmware": device.sw_version}
