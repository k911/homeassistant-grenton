"""Discover native module bindings without importing a mobile interface again."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant

from .domain.api.clu_files import download_file
from .domain.api.interface_catalog import MAX_INTERFACE_FILE_BYTES
from .domain.clu import GrentonClu
from .domain.encryption import GrentonEncryption
from .domain.native_discovery import (
    catalog_model,
    inventory_devices,
    module_catalog,
    objects_for_device,
    read_project,
)
from .dto.clu import GrentonCluDto
from .dto.encryption import GrentonEncryptionDto
from .firmware_inventory import CluProfile, clu_profile, read_controller_inventory
from .interface_updates import CATALOG_ERRORS, async_get_interface_catalog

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

    def candidates(self, previous: dict[str, dict]) -> dict[str, dict]:
        candidates = dict(self.modules)
        for key, module in previous.items():
            if module["clu_id"] not in self.complete_clus:
                candidates[key] = module
            elif key not in candidates:
                candidates[key] = {**module, "present": False}
        return candidates


def _bind_modules(
    clu: GrentonClu, devices: list[dict], project_source: bytes | None, catalog: Path,
) -> dict[str, dict]:
    descriptors = module_catalog(catalog, devices)
    project = read_project(project_source) if project_source is not None else None
    name_counts = Counter(obj["id"] for obj in project.objects) if project else Counter()
    serial_counts = Counter(device["serial"] for device in devices)
    modules = {}
    for device in devices:
        serial, bus = device["serial"], device["bus"]
        if not serial or not serial.isascii() or not serial.isdecimal() or not serial.strip("0"):
            continue
        if serial_counts[serial] != 1:
            continue
        objects = []
        if project is not None:
            try:
                objects = objects_for_device(project, device)
            except ValueError:
                _LOGGER.debug("Could not match module %s to the saved CLU project", serial)
        channels = Counter((obj["class"], obj["channel"]) for obj in objects)
        modules[module_identifier(clu.id, bus, serial)] = {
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
    return modules


async def _scan_clu(
    hass: HomeAssistant, clu: GrentonClu, encryption: GrentonEncryption, catalog: Path,
) -> tuple[dict[str, dict], CluProfile | None, bool]:
    try:
        async with asyncio.timeout(12):
            report = await read_controller_inventory(clu, encryption)
            devices = inventory_devices(report)
    except (OSError, ValueError) as error:
        _LOGGER.debug("Could not discover modules on CLU %s (%s)", clu.id, error)
        return {}, None, False

    try:
        profile = clu_profile(clu, report)
    except (KeyError, ValueError):
        profile = None
    if not devices:
        return {}, profile, True

    source = None
    try:
        async with asyncio.timeout(8):
            source = await download_file(
                clu, encryption, r"a:\OM.LUA", timeout=4, max_bytes=MAX_INTERFACE_FILE_BYTES,
            )
    except (OSError, ValueError) as error:
        _LOGGER.debug("Could not read the project on CLU %s (%s)", clu.id, error)

    modules = await hass.async_add_executor_job(_bind_modules, clu, devices, source, catalog)
    return modules, profile, source is not None


async def async_discover_physical_devices(
    hass: HomeAssistant, interface: dict[str, Any],
) -> PhysicalDiscovery:
    clus = [GrentonClu.from_dto(GrentonCluDto.model_validate(clu)) for clu in interface.get("clus", [])]
    if not clus:
        return PhysicalDiscovery()
    try:
        catalog = await async_get_interface_catalog(hass).async_ensure_catalog()
    except CATALOG_ERRORS as error:
        _LOGGER.debug("Could not load the Grenton interface catalog (%s)", error)
        return PhysicalDiscovery(warning="physical_catalog_unavailable")

    encryption = GrentonEncryption.from_dto(GrentonEncryptionDto.model_validate(interface["encryption"]))
    discovered = PhysicalDiscovery()
    for clu, (modules, profile, complete) in zip(clus, await asyncio.gather(*(
        _scan_clu(hass, clu, encryption, catalog) for clu in clus
    ))):
        discovered.modules.update(modules)
        if profile is not None:
            discovered.profiles[clu.id] = profile
        if complete:
            discovered.complete_clus.add(clu.id)
        else:
            discovered.warning = "physical_controller_unavailable"
    return discovered
