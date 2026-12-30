"""Export controller health and inventory without project identifiers."""

from typing import Literal, TypedDict

from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.loader import IntegrationNotLoaded, async_get_loaded_integration

from .const import DOMAIN
from .coordinator import SubscriptionDiagnostics
from .discovery.physical import CONF_PHYSICAL_MODULES
from .domain.api.clu_health import CommunicationDiagnostics
from .domain.api.firmware_catalog import (
    firmware_display_version,
    module_version_key,
    version_key,
)
from .domain.clu import GrentonClu
from .domain.module_inventory import (
    CluModule,
    inventory_firmware,
    inventory_number,
)
from .domain.native_discovery import (
    NativeModuleBus,
    NativeModuleRecord,
    interface_container,
    native_methods,
)
from .entities.modules.physical_devices import NativeModule
from .entity_groups import PHYSICAL
from .firmware.inventory import CONF_CLU_INVENTORY, CluProfile, merge_clu_profiles
from .integration_config import GrentonConfigEntry
from .interface_updates import catalog_version
from .restarts import UptimeDiagnostics

ISSUE_KEYS_TO_REDACT = {"clu_name"}
_HARDWARE_FIELDS: tuple[Literal["hardware_type", "hardware_revision", "firmware_type", "firmware_api"], ...] = (
    "hardware_type", "hardware_revision", "firmware_type", "firmware_api",
)


class InventoryDiagnostics(TypedDict):
    bus: NativeModuleBus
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


class TfBusModuleDiagnostics(TypedDict):
    inventory: InventoryDiagnostics
    catalog_match: bool | None
    object_classes: list[int]
    selected: bool
    present: bool | None


class CluDiagnostics(TypedDict):
    label: str
    model: str | None
    hardware_type: int | None
    hardware_revision: int | None
    firmware_type: int | None
    firmware_api: int | None
    firmware: str | None
    connected: bool | None
    uptime: UptimeDiagnostics
    communication: CommunicationDiagnostics
    subscriptions: SubscriptionDiagnostics
    tfbus_inventory_available: bool
    tfbus_devices: list[TfBusModuleDiagnostics]


class ConfigEntryDiagnostics(TypedDict):
    integration_version: str | None
    interface_catalog_version: str | None
    clus: list[CluDiagnostics]


class DeviceDiagnostics(TypedDict):
    model: str | None
    model_id: str | None
    firmware: str | None


def _firmware(value: object) -> str | None:
    """Include version strings without forwarding arbitrary report text."""
    if (firmware := inventory_firmware(value)) is None:
        return None
    try:
        if "-" in firmware:
            version_key(firmware)
        else:
            module_version_key(firmware)
    except ValueError:
        return None
    return firmware_display_version(firmware)


def _module_inventory(record: NativeModuleRecord) -> InventoryDiagnostics:
    return {
        "bus": record["bus"],
        "model": record.get("model"),
        "hardware_type": inventory_number(record.get("hardware_type")),
        "hardware_revision": inventory_number(record.get("hardware_revision")),
        "firmware_type": inventory_number(record.get("firmware_type")),
        "firmware_api": inventory_number(record.get("firmware_api")),
        "firmware": _firmware(record.get("firmware")),
    }


def _reported_inventory(record: CluModule) -> InventoryDiagnostics:
    return {
        "bus": record["bus"],
        "model": None,
        "hardware_type": inventory_number(record.get("hwType")),
        "hardware_revision": inventory_number(record.get("hwVer")),
        "firmware_type": inventory_number(record.get("fwType")),
        "firmware_api": inventory_number(record.get("fwApiVer")),
        "firmware": _firmware(record.get("fwVer")),
    }


def _object_classes(record: NativeModuleRecord) -> list[int]:
    return sorted({obj["class"] for obj in record.get("objects", ())})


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
        "inventory": _module_inventory(record),
        "catalog_match": module is not None,
        "object_classes": _object_classes(record),
        "interfaces": interfaces,
    }


def _saved_modules(config_entry: GrentonConfigEntry) -> dict[str, NativeModuleRecord]:
    physical = next(
        (subentry for subentry in config_entry.subentries.values() if subentry.subentry_type == PHYSICAL),
        None,
    )
    return physical.data.get(CONF_PHYSICAL_MODULES, {}) if physical else {}


def _tfbus_report(profile: CluProfile | None) -> list[CluModule] | None:
    return profile.get("modules", profile.get("tfbus_modules")) if profile else None


def _tfbus_diagnostics(
    clu: GrentonClu,
    profile: CluProfile | None,
    saved: dict[str, NativeModuleRecord],
    modules: dict[str, NativeModule],
) -> list[TfBusModuleDiagnostics]:
    snapshots = {
        record["serial"]: (module.inventory if (module := modules.get(identifier)) else record, module)
        for identifier, record in saved.items()
        if record["bus"] == "TF-BUS"
        and record["clu_id"] == clu.id
        and record["clu_serial"] == clu.serial_number
    }
    report_rows = _tfbus_report(profile)
    reported = {row["sn"]: row for row in report_rows or () if row["bus"] == "TF-BUS"}
    result: list[TfBusModuleDiagnostics] = []
    for serial, (snapshot, module) in snapshots.items():
        present = snapshot.get("present")
        observed = reported.pop(serial, None)
        inventory = _module_inventory(snapshot)
        catalog_match: bool | None = module is not None
        classes = _object_classes(snapshot)
        if profile and report_rows is not None and profile["read_at"] >= snapshot.get("read_at", ""):
            present = observed is not None
            if observed is not None:
                latest = _reported_inventory(observed)
                if any(
                    latest[key] is not None and inventory[key] is not None and latest[key] != inventory[key]
                    for key in _HARDWARE_FIELDS
                ):
                    catalog_match = None
                    classes = []
                else:
                    latest["model"] = inventory["model"]
                    for key in _HARDWARE_FIELDS:
                        if latest[key] is None:
                            latest[key] = inventory[key]
                inventory = latest
        result.append({
            "inventory": inventory,
            "catalog_match": catalog_match,
            "object_classes": classes,
            "selected": snapshot.get("enabled", False),
            "present": present,
        })
    result.extend({
        "inventory": _reported_inventory(record),
        "catalog_match": None,
        "object_classes": [],
        "selected": False,
        "present": True,
    } for record in reported.values())
    return result


def _clu_diagnostics(
    config_entry: GrentonConfigEntry,
    clu: GrentonClu,
    number: int,
    saved: dict[str, NativeModuleRecord],
) -> CluDiagnostics:
    runtime = config_entry.runtime_data
    coordinator = runtime.coordinator
    checks = runtime.firmware_checks
    profiles = merge_clu_profiles(
        {clu.id: clu.serial_number},
        config_entry.data.get(CONF_CLU_INVENTORY, {}),
        checks.profiles if checks else {},
    )
    profile = profiles.get(clu.id)
    firmware = _firmware(checks.installed(clu.id)) if checks else None
    health = coordinator.connection_health.get(clu.id)
    return {
        "label": f"CLU {number}",
        "model": clu.device_type,
        "hardware_type": inventory_number(profile.get("hwType")) if profile else None,
        "hardware_revision": inventory_number(profile.get("hwVer")) if profile else None,
        "firmware_type": inventory_number(profile.get("fwType")) if profile else None,
        "firmware_api": inventory_number(profile.get("fwApiVer")) if profile else None,
        "firmware": firmware or (_firmware(profile.get("fwVer")) if profile else None),
        "connected": health.connected if health else None,
        "uptime": coordinator.restarts.diagnostics(clu.id),
        "communication": coordinator.communication_diagnostics(clu.id),
        "subscriptions": coordinator.subscription_diagnostics(clu.id),
        "tfbus_inventory_available": _tfbus_report(profile) is not None,
        "tfbus_devices": _tfbus_diagnostics(clu, profile, saved, runtime.native_modules),
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, config_entry: GrentonConfigEntry,
) -> ConfigEntryDiagnostics:
    """Export cached health and known TF-BUS modules for every CLU."""
    try:
        version = async_get_loaded_integration(hass, DOMAIN).version
    except (IntegrationNotLoaded, KeyError):
        version = None
    integration_version = str(version) if version is not None else None
    runtime = getattr(config_entry, "runtime_data", None)
    if runtime is None:
        return {
            "integration_version": integration_version,
            "interface_catalog_version": None,
            "clus": [],
        }
    saved = _saved_modules(config_entry)
    catalog = runtime.interface_catalog
    installed = catalog.data.installed if catalog else None
    return {
        "integration_version": integration_version,
        "interface_catalog_version": _firmware(catalog_version(installed.name)) if installed else None,
        "clus": [
            _clu_diagnostics(config_entry, clu, number, saved)
            for number, clu in enumerate(runtime.coordinator.clus, start=1)
        ],
    }


async def async_get_device_diagnostics(
    hass: HomeAssistant, config_entry: GrentonConfigEntry, device: DeviceEntry,
) -> ModuleDiagnostics | CluDiagnostics | DeviceDiagnostics:
    runtime = getattr(config_entry, "runtime_data", None)
    modules = runtime.native_modules if runtime else {}
    saved = _saved_modules(config_entry)
    for domain, identifier in device.identifiers:
        if domain != DOMAIN:
            continue
        if (module := modules.get(identifier)) is not None:
            return _module_diagnostics(module.inventory, module)
        if (record := saved.get(identifier)) is not None:
            return _module_diagnostics(record, None)
        if runtime is not None and identifier.startswith("clu_"):
            for number, clu in enumerate(runtime.coordinator.clus, start=1):
                if identifier == f"clu_{clu.id}":
                    return _clu_diagnostics(config_entry, clu, number, saved)
    return {"model": device.model, "model_id": device.model_id, "firmware": _firmware(device.sw_version)}
