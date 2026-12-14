"""Discover native module bindings without importing a mobile interface again."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant

from .domain.clu import GrentonClu
from .domain.encryption import GrentonEncryption
from .domain.native_discovery import (
    catalog_model,
    has_native_entities,
    inventory_devices,
    module_catalog,
    native_object_bindings,
    objects_for_device,
    read_project,
)
from .dto.clu import GrentonCluDto
from .dto.encryption import GrentonEncryptionDto
from .firmware_inventory import CluProfile, clu_profile, read_controller_inventory
from .interface_updates import CATALOG_ERRORS, async_get_interface_catalog
from .variable_inventory import (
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


def module_name(module: dict) -> str:
    return " ".join(filter(None, (module["bus"], module.get("model"), module["serial"])))


@dataclass
class PhysicalDiscovery:
    modules: dict[str, dict] = field(default_factory=dict)
    profiles: dict[str, CluProfile] = field(default_factory=dict)
    complete_clus: set[str] = field(default_factory=set)
    warning: str | None = None
    variables: dict[str, CluVariableInventory] = field(default_factory=dict)
    unsupported_modules: set[str] = field(default_factory=set)

    def candidates(self, previous: dict[str, dict]) -> dict[str, dict]:
        candidates = dict(self.modules)
        for key, module in previous.items():
            if key in self.unsupported_modules or not module.get("objects"):
                continue
            if module["clu_id"] not in self.complete_clus:
                candidates[key] = module
            elif key not in candidates:
                candidates[key] = {**module, "present": False}
        return candidates


def _bind_modules(
    clu: GrentonClu, devices: list[dict], project_source: bytes, catalog: Path,
) -> tuple[dict[str, dict], set[str]]:
    descriptors = module_catalog(catalog, devices)
    project = read_project(project_source)
    name_counts = Counter(obj["id"] for obj in project.objects)
    serial_counts = Counter(device["serial"] for device in devices)
    modules = {}
    unsupported = set()
    for device in devices:
        serial, bus = device["serial"], device["bus"]
        if not serial or not serial.isascii() or not serial.isdecimal() or not serial.strip("0"):
            continue
        if serial_counts[serial] != 1:
            continue
        identifier = module_identifier(clu.id, bus, serial)
        try:
            objects = objects_for_device(project, device)
        except ValueError:
            _LOGGER.debug("Could not match module %s to the saved CLU project", serial)
            unsupported.add(identifier)
            continue
        channels = Counter((obj["class"], obj["channel"]) for obj in objects)
        module = {
            **device,
            "clu_id": clu.id,
            "clu_serial": clu.serial_number,
            "present": True,
            "model": catalog_model(descriptors, device),
            "objects": [
                obj for obj in objects
                if name_counts[obj["id"]] == 1 and channels[obj["class"], obj["channel"]] == 1
            ],
        }
        if has_native_entities(native_object_bindings(descriptors, module)):
            modules[identifier] = module
        else:
            unsupported.add(identifier)
    return modules, unsupported


def _unsupported_saved_modules(catalog: Path, modules: dict[str, dict]) -> set[str]:
    descriptors = module_catalog(catalog, modules.values())
    return {
        identifier for identifier, module in modules.items()
        if not has_native_entities(native_object_bindings(descriptors, module))
    }


async def _scan_clu(
    hass: HomeAssistant, clu: GrentonClu, encryption: GrentonEncryption, catalog: Path,
) -> PhysicalDiscovery:
    discovered = PhysicalDiscovery()
    devices = None
    try:
        async with asyncio.timeout(12):
            report = await read_controller_inventory(clu, encryption)
            devices = inventory_devices(report)
    except (OSError, ValueError) as error:
        _LOGGER.debug("Could not discover modules on CLU %s (%s)", clu.id, error)
    else:
        try:
            discovered.profiles[clu.id] = clu_profile(clu, report)
        except (KeyError, ValueError):
            pass

    source = await async_read_clu_project(clu, encryption)
    if source is not None:
        if variables := await hass.async_add_executor_job(read_variable_inventory, clu, source):
            discovered.variables[clu.id] = variables
    if devices is None or (devices and source is None):
        discovered.warning = "physical_controller_unavailable"
    else:
        discovered.complete_clus.add(clu.id)
        if devices and source is not None:
            discovered.modules, discovered.unsupported_modules = await hass.async_add_executor_job(
                _bind_modules, clu, devices, source, catalog,
            )
            if profile := discovered.profiles.get(clu.id):
                for module in discovered.modules.values():
                    module["read_at"] = profile["read_at"]
    return discovered


async def async_discover_physical_devices(
    hass: HomeAssistant, interface: dict[str, Any], previous: dict[str, dict] | None = None,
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
        discovered.complete_clus.update(result.complete_clus)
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
