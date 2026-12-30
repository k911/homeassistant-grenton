"""Discover native module bindings without importing a mobile interface again."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant

from ..domain.clu import GrentonClu
from ..domain.encryption import GrentonEncryption
from ..domain.module_inventory import ModuleInventory, parse_module_inventory
from ..domain.native_discovery import (
    ONE_WIRE_BUS,
    ONE_WIRE_HARDWARE,
    ONE_WIRE_MODEL,
    NativeModuleBus,
    NativeModuleRecord,
    has_native_entities,
    module_catalog,
    native_object_bindings,
    read_project,
)
from ..dto.clu import GrentonCluDto
from ..dto.encryption import GrentonEncryptionDto
from ..firmware.inventory import CluProfile, clu_profile, read_controller_inventory
from ..interface_updates import CATALOG_ERRORS, async_get_interface_catalog
from .project_inventory import ProjectInventory, analyze_project_inventory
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
    in_progress: bool = False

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
    project: ProjectInventory | None


def _bind_modules(
    clu: GrentonClu, project: ProjectInventory,
) -> tuple[dict[str, NativeModuleRecord], set[str]]:
    modules: dict[str, NativeModuleRecord] = {}
    unsupported: set[str] = set()
    for member in project.modules:
        device = member.device
        identifier = module_identifier(clu.id, device["bus"], device["serial"])
        if not has_native_entities(member.bindings):
            unsupported.add(identifier)
            continue
        modules[identifier] = NativeModuleRecord(
            bus=device["bus"],
            serial=device["serial"],
            hardware_type=device["hardware_type"],
            hardware_revision=device["hardware_revision"],
            firmware_type=device["firmware_type"],
            firmware_api=device["firmware_api"],
            firmware=device["firmware"],
            status=device["status"],
            clu_id=clu.id,
            clu_serial=clu.serial_number,
            present=True,
            model=member.model,
            objects=member.objects,
        )
    descriptor = project.one_wire_descriptor
    for serial, obj in project.one_wire_sensors.items():
        identifier = module_identifier(clu.id, ONE_WIRE_BUS, serial)
        if descriptor is None or not has_native_entities([(obj, descriptor)]):
            unsupported.add(identifier)
            continue
        modules[identifier] = NativeModuleRecord(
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
    return modules, unsupported


def _unsupported_saved_modules(catalog: Path, modules: dict[str, NativeModuleRecord]) -> set[str]:
    descriptors = module_catalog(catalog, modules.values())
    return {
        identifier for identifier, module in modules.items()
        if not has_native_entities(native_object_bindings(descriptors, module))
    }


def _discover_project(
    clu: GrentonClu, source: bytes, inventory: ModuleInventory | None, catalog: Path,
) -> CluInventoryScan:
    discovered = PhysicalDiscovery()
    if inventory is None:
        variables = read_variable_inventory(clu, source)
        project = None
    else:
        declarations = read_project(source, include_variables=True)
        variables = read_variable_inventory(clu, declarations)
        project = analyze_project_inventory(declarations, inventory, catalog)
        discovered.modules, discovered.unsupported_modules = _bind_modules(clu, project)
    if variables is not None:
        discovered.variables[clu.id] = variables
    return CluInventoryScan(discovered, project)


async def async_scan_clu_inventory(
    hass: HomeAssistant, clu: GrentonClu, encryption: GrentonEncryption, catalog: Path,
) -> CluInventoryScan:
    """Use one read of the controller report and project for native discovery."""
    inventory = None
    profile = None
    try:
        async with asyncio.timeout(12):
            report = await read_controller_inventory(clu, encryption)
            if not isinstance(report, dict) or str(report.get("sn")) != clu.serial_number:
                raise ValueError("Unexpected controller serial")
            inventory = parse_module_inventory(report)
    except (OSError, ValueError) as error:
        _LOGGER.debug("Could not discover modules on CLU %s (%s)", clu.id, error)
    else:
        try:
            profile = clu_profile(clu, report, modules=inventory)
        except (KeyError, ValueError):
            pass

    source = await async_read_clu_project(clu, encryption)
    scan = (
        await hass.async_add_executor_job(_discover_project, clu, source, inventory, catalog)
        if source is not None else CluInventoryScan(PhysicalDiscovery(), None)
    )
    discovered = scan.physical
    if profile is not None:
        discovered.profiles[clu.id] = profile
        for module in discovered.modules.values():
            module["read_at"] = profile["read_at"]
    if inventory is None or (inventory.modules and source is None):
        discovered.warning = "physical_controller_unavailable"
    else:
        discovered.complete_buses[clu.id] = inventory.buses
        if scan.project is not None:
            discovered.complete_buses[clu.id] |= {ONE_WIRE_BUS}
    return scan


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
    for scan in await asyncio.gather(*(
        async_scan_clu_inventory(hass, clu, encryption, catalog) for clu in clus
    )):
        result = scan.physical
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
