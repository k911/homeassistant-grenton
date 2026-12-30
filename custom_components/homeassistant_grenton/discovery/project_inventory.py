"""Match validated project objects and catalog descriptors for both inventory views."""

import logging
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from ..domain.module_inventory import InventoryModule, ModuleInventory
from ..domain.native_discovery import (
    CatalogObject,
    ProjectDeclarations,
    ProjectObject,
    catalog_model,
    hardware_profile,
    module_catalog,
    native_object,
    objects_for_device,
    project_one_wire_sensors,
)

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProjectModule:
    device: InventoryModule
    model: str | None
    objects: list[ProjectObject]
    bindings: list[tuple[ProjectObject, CatalogObject]]


@dataclass(frozen=True)
class ProjectInventory:
    modules: list[ProjectModule]
    one_wire_sensors: dict[str, ProjectObject]
    one_wire_descriptor: CatalogObject | None


def analyze_project_inventory(
    project: ProjectDeclarations, inventory: ModuleInventory, catalog: Path,
) -> ProjectInventory:
    """Share catalog lookup and object identity checks without filtering views."""
    names = Counter(obj["id"] for obj in project.objects)
    unique_ids = {name for name, count in names.items() if count == 1}
    sensors = project_one_wire_sensors(project, inventory.reported_serials, unique_ids)
    descriptors = module_catalog(catalog, inventory.modules, include_project_one_wire=bool(sensors))
    modules = []
    for device in inventory.modules:
        try:
            objects = objects_for_device(project, device)
        except ValueError:
            _LOGGER.debug("Could not match module %s to the saved CLU project", device["serial"])
            objects = []
        channels = Counter((obj["class"], obj["channel"]) for obj in objects)
        objects = [
            obj for obj in objects
            if obj["id"] in unique_ids and channels[obj["class"], obj["channel"]] == 1
        ]
        profile = hardware_profile(device)
        interfaces = descriptors.objects.get(profile, {}) if profile is not None else {}
        bindings = [
            (obj, native) for obj in objects if (native := native_object(interfaces, obj)) is not None
        ]
        modules.append(ProjectModule(device, catalog_model(descriptors, device), objects, bindings))
    return ProjectInventory(modules, sensors, descriptors.one_wire_sensor)
