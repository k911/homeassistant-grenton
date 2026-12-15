"""Build and register entities for selected native modules and controllers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import Entity

from ...const import DOMAIN
from ...discovery.physical import module_name
from ...domain.clu import GrentonClu
from ...domain.native_discovery import (
    CatalogObject,
    NativeModuleRecord,
    ProjectObject,
    catalog_model,
    clu_descriptor,
    has_native_entities,
    module_catalog,
    native_object_bindings,
)
from ...firmware.inventory import CluProfile
from ..clu.clu import clu_device_info
from .native_attributes import native_attribute_entities


@dataclass(frozen=True)
class NativeModule:
    identifier: str
    inventory: NativeModuleRecord
    objects: list[tuple[ProjectObject, CatalogObject]]

    def device_info(self) -> dr.DeviceInfo:
        device = self.inventory
        info = dr.DeviceInfo(
            identifiers={(DOMAIN, self.identifier)},
            name=module_name(device),
            model=device["bus"],
            serial_number=device["serial"],
        )
        model = device.get("model")
        if device["bus"] == "TF-BUS" or (model and model.startswith("ZWAVE_GRENTON_")):
            info["manufacturer"] = "Grenton"
        if model:
            info["model_id"] = model
        if version := device.get("firmware"):
            info["sw_version"] = str(version)
        if rev := device.get("hardware_revision"):
            info["hw_version"] = str(rev)
        return info

    @property
    def enabled(self) -> bool:
        return self.inventory.get("enabled", False)

    @property
    def present(self) -> bool:
        return self.inventory.get("present", True)


def load_native_definitions(
    catalog: Path | None,
    modules: dict[str, NativeModuleRecord],
    profiles: dict[str, CluProfile],
) -> tuple[dict[str, NativeModule], dict[str, ET.Element]]:
    """Resolve modules and controllers against the installed catalog in the executor."""
    if catalog is None:
        return {}, {}
    catalog_modules = module_catalog(catalog, modules.values())
    discovered = {}
    for identifier, module in modules.items():
        bindings = native_object_bindings(catalog_modules, module)
        if not has_native_entities(bindings):
            continue
        if model := catalog_model(catalog_modules, module):
            module = {**module, "model": model}
        discovered[identifier] = NativeModule(identifier, module, bindings)
    controllers = {}
    for clu_id, profile in profiles.items():
        signature = (profile["hwType"], profile["hwVer"], profile["fwType"], profile["fwApiVer"])
        if match := clu_descriptor(catalog, signature):
            controllers[clu_id] = match[1]
    return discovered, controllers


def native_entities(
    coordinator, clus: list[GrentonClu], built_ins: list[Entity],
    modules: dict[str, NativeModule], controllers: dict[str, ET.Element],
) -> list[Entity]:
    entities: list[Entity] = []
    for module in modules.values():
        info = module.device_info()
        for obj, native in module.objects:
            channel = obj["channel"]
            label = obj["name"] or f"{native.element.get('name') or obj['id']} {channel + 1}"
            entities.extend(native_attribute_entities(
                coordinator, uid=f"{module.identifier}_{obj['class']}_{channel}",
                clu_id=module.inventory["clu_id"], object_name=obj["id"], label=label,
                definition=native.element, device_info=info, present=module.present and module.enabled,
            ))
    for clu in clus:
        if (definition := controllers.get(clu.id)) is None:
            continue
        indexes = {
            state.index
            for entity in built_ins
            if (state := getattr(entity, "state_object", None)) is not None
            and state.clu_id == clu.id and state.object_name == clu.object_name
        }
        entities.extend(native_attribute_entities(
            coordinator, uid=f"clu_{clu.id}_native", clu_id=clu.id, object_name=clu.object_name,
            label="", definition=definition, device_info=clu_device_info(clu),
            controller=True, existing_indexes=indexes,
        ))
    return entities
