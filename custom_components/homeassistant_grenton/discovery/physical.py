"""Discover native module bindings without importing a mobile interface again."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant

from ..domain.clu import GrentonClu
from ..domain.encryption import GrentonEncryption
from ..domain.module_inventory import InventoryModule, parse_module_inventory
from ..domain.native_discovery import (
    ONE_WIRE_BUS,
    ONE_WIRE_HARDWARE,
    ONE_WIRE_MODEL,
    NativeModuleBus,
    NativeModuleRecord,
    catalog_model,
    has_native_entities,
    module_catalog,
    native_object_bindings,
    objects_for_device,
    project_one_wire_sensors,
    read_project,
)
from ..dto.clu import GrentonCluDto
from ..dto.encryption import GrentonEncryptionDto
from ..firmware.inventory import CluProfile, clu_profile, read_controller_inventory
from ..interface_updates import CATALOG_ERRORS, async_get_interface_catalog
from .variables import (
    CluVariableInventory,
    async_collect_clu_variables,
    async_read_clu_project,
    read_variable_inventory,
)

_LOGGER = logging.getLogger(__name__)
CONF_PHYSICAL_MODULES = "modules"
MODULE_ID_PREFIX = "module_"


def module_identifier(clu_id: str, bus: str, serial: str) -> str:
    return f"{MODULE_ID_PREFIX}{clu_id}_{bus}_{serial}"


def module_name(module: NativeModuleRecord) -> str:
    if module["bus"] == ONE_WIRE_BUS and module["objects"]:
        obj = module["objects"][0]
        return f"{obj['name'] or obj['id']} · One Wire Sensor ({module['serial']})"
    return " ".join(filter(None, (module["bus"], module.get("model"), module["serial"])))


@dataclass
class PhysicalDiscovery:
    modules: dict[str, NativeModuleRecord] = field(default_factory=dict)
    profiles: dict[str, CluProfile] = field(default_factory=dict)
    complete_buses: dict[str, frozenset[NativeModuleBus]] = field(default_factory=dict)
    warning: str | None = None
    variables: dict[str, CluVariableInventory] = field(default_factory=dict)
    unsupported_modules: set[str] = field(default_factory=set)

    def candidates(self, previous: dict[str, NativeModuleRecord]) -> dict[str, NativeModuleRecord]:
        candidates = dict(self.modules)
        for key, module in previous.items():
            if key in candidates or key in self.unsupported_modules or not module.get("objects"):
                continue
            if module["bus"] in self.complete_buses.get(module["clu_id"], ()):
                candidates[key] = {**module, "present": False}
            else:
                candidates[key] = module
        return candidates


@dataclass(frozen=True)
class CluInventoryScan:
    physical: PhysicalDiscovery
    source: bytes | None
    report: dict[str, object] | None


def _bind_modules(
    clu: GrentonClu, devices: list[InventoryModule], project_source: bytes, catalog: Path,
    report: dict[str, object] | None = None,
) -> tuple[dict[str, NativeModuleRecord], set[str]]:
    project = read_project(project_source)
    one_wire_sensors = project_one_wire_sensors(project, report) if report is not None else {}
    descriptors = module_catalog(catalog, devices, include_project_one_wire=bool(one_wire_sensors))
    name_counts = Counter(obj["id"] for obj in project.objects)
    modules: dict[str, NativeModuleRecord] = {}
    unsupported: set[str] = set()
    for device in devices:
        serial, bus = device["serial"], device["bus"]
        identifier = module_identifier(clu.id, bus, serial)
        try:
            objects = objects_for_device(project, device)
        except ValueError:
            _LOGGER.debug("Could not match module %s to the saved CLU project", serial)
            unsupported.add(identifier)
            continue
        channels = Counter((obj["class"], obj["channel"]) for obj in objects)
        module = NativeModuleRecord(
            bus=bus,
            serial=serial,
            hardware_type=device["hardware_type"],
            hardware_revision=device["hardware_revision"],
            firmware_type=device["firmware_type"],
            firmware_api=device["firmware_api"],
            firmware=device["firmware"],
            status=device["status"],
            clu_id=clu.id,
            clu_serial=clu.serial_number,
            present=True,
            model=catalog_model(descriptors, device),
            objects=[
                obj for obj in objects
                if name_counts[obj["id"]] == 1 and channels[obj["class"], obj["channel"]] == 1
            ],
        )
        if has_native_entities(native_object_bindings(descriptors, module)):
            modules[identifier] = module
        else:
            unsupported.add(identifier)
    for serial, obj in one_wire_sensors.items():
        identifier = module_identifier(clu.id, ONE_WIRE_BUS, serial)
        record = NativeModuleRecord(
            bus=ONE_WIRE_BUS,
            serial=serial,
            hardware_type=ONE_WIRE_HARDWARE,
            hardware_revision=None,
            firmware_type=None,
            firmware_api=None,
            firmware=None,
            status=None,
            clu_id=clu.id,
            clu_serial=clu.serial_number,
            present=True,
            model=ONE_WIRE_MODEL,
            objects=[obj],
        )
        if has_native_entities(native_object_bindings(descriptors, record)):
            modules[identifier] = record
        else:
            unsupported.add(identifier)
    return modules, unsupported


def _unsupported_saved_modules(catalog: Path, modules: dict[str, NativeModuleRecord]) -> set[str]:
    descriptors = module_catalog(catalog, modules.values())
    return {
        identifier for identifier, module in modules.items()
        if not has_native_entities(native_object_bindings(descriptors, module))
    }


async def async_scan_clu_inventory(
    hass: HomeAssistant, clu: GrentonClu, encryption: GrentonEncryption, catalog: Path,
) -> CluInventoryScan:
    """Use one read of the controller report and project for native discovery."""
    discovered = PhysicalDiscovery()
    inventory = None
    report: dict[str, object] | None
    try:
        async with asyncio.timeout(12):
            report = await read_controller_inventory(clu, encryption)
            if not isinstance(report, dict) or str(report.get("sn")) != clu.serial_number:
                raise ValueError("Unexpected controller serial")
            inventory = parse_module_inventory(report)
    except (OSError, ValueError) as error:
        report = None
        _LOGGER.debug("Could not discover modules on CLU %s (%s)", clu.id, error)
    else:
        try:
            discovered.profiles[clu.id] = clu_profile(clu, report, modules=inventory)
        except (KeyError, ValueError):
            pass

    source = await async_read_clu_project(clu, encryption)
    if source is not None:
        if variables := await hass.async_add_executor_job(read_variable_inventory, clu, source):
            discovered.variables[clu.id] = variables
    if inventory is None or (inventory.modules and source is None):
        discovered.warning = "physical_controller_unavailable"
    else:
        discovered.complete_buses[clu.id] = inventory.buses
        if source is not None:
            discovered.complete_buses[clu.id] |= {ONE_WIRE_BUS}
            discovered.modules, discovered.unsupported_modules = await hass.async_add_executor_job(
                _bind_modules, clu, inventory.modules, source, catalog, report,
            )
            if profile := discovered.profiles.get(clu.id):
                for module in discovered.modules.values():
                    module["read_at"] = profile["read_at"]
    return CluInventoryScan(discovered, source, report)


async def _scan_clu(
    hass: HomeAssistant, clu: GrentonClu, encryption: GrentonEncryption, catalog: Path,
) -> PhysicalDiscovery:
    return (await async_scan_clu_inventory(hass, clu, encryption, catalog)).physical


async def async_discover_physical_devices(
    hass: HomeAssistant, interface: dict[str, Any], previous: dict[str, NativeModuleRecord] | None = None,
) -> PhysicalDiscovery:
    clus = [GrentonClu.from_dto(GrentonCluDto.model_validate(clu)) for clu in interface.get("clus", [])]
    if not clus:
        return PhysicalDiscovery()
    try:
        catalog = await async_get_interface_catalog(hass).async_ensure_catalog()
    except CATALOG_ERRORS as error:
        _LOGGER.debug("Could not load the Grenton interface catalog (%s)", error)
        return PhysicalDiscovery(
            warning="physical_catalog_unavailable",
            variables=await async_collect_clu_variables(hass, interface, {}),
        )

    encryption = GrentonEncryption.from_dto(GrentonEncryptionDto.model_validate(interface["encryption"]))
    discovered = PhysicalDiscovery()
    for result in await asyncio.gather(*(
        _scan_clu(hass, clu, encryption, catalog) for clu in clus
    )):
        discovered.modules.update(result.modules)
        discovered.profiles.update(result.profiles)
        discovered.variables.update(result.variables)
        discovered.complete_buses.update(result.complete_buses)
        discovered.unsupported_modules.update(result.unsupported_modules)
        if result.warning:
            discovered.warning = result.warning
    unchecked = {
        identifier: module for identifier, module in (previous or {}).items()
        if identifier not in discovered.modules and identifier not in discovered.unsupported_modules
    }
    if unchecked:
        discovered.unsupported_modules.update(await hass.async_add_executor_job(
            _unsupported_saved_modules, catalog, unchecked,
        ))
    return discovered
