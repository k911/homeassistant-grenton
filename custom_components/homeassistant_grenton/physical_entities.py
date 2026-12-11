"""Build and register entities for selected native modules and controllers."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .domain.clu import GrentonClu
from .domain.entities.clu import clu_device_info
from .domain.entities.native_attributes import native_attribute_entities
from .domain.native_discovery import (
    CatalogObject,
    catalog_model,
    clu_descriptor,
    has_native_entities,
    interface_container,
    module_catalog,
    native_methods,
    native_object_bindings,
)
from .firmware_inventory import CluProfile
from .physical_discovery import MODULE_ID_PREFIX, module_name


@dataclass(frozen=True)
class NativeModule:
    identifier: str
    inventory: dict
    objects: list[tuple[dict, CatalogObject]]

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

    def diagnostics(self) -> dict:
        return {
            "inventory": self.inventory,
            "interfaces": [
                {
                    "object": obj,
                    "descriptor": native.descriptor,
                    "features": [
                        {**feature.attrib, "options": [dict(item.attrib) for item in feature.findall("enum")]}
                        for feature in interface_container(native.element).findall("features/feature")
                    ],
                    "methods": native_methods(native.element),
                    "events": [dict(event.attrib) for event in interface_container(native.element).findall("events/event")],
                }
                for obj, native in self.objects
            ],
        }


def load_native_definitions(
    catalog: Path | None,
    modules: dict[str, dict],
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


@callback
def async_register_native_modules(
    hass: HomeAssistant, entry_id: str, subentry_id: str, clus: list[GrentonClu],
    modules: dict[str, NativeModule],
) -> None:
    registry = dr.async_get(hass)
    parents = {module.inventory["clu_id"] for module in modules.values()}
    parent_ids = {}
    for clu in clus:
        if clu.id in parents:
            parent_ids[clu.id] = registry.async_get_or_create_from_info(
                config_entry_id=entry_id, config_subentry_id=subentry_id, device_info=clu_device_info(clu),
            ).id
    for module in modules.values():
        info = module.device_info()
        info.via_device_id = parent_ids[module.inventory["clu_id"]]
        device = registry.async_get_or_create_from_info(
            config_entry_id=entry_id, config_subentry_id=subentry_id, device_info=info,
        )
        if module.enabled and module.present:
            if device.disabled_by == dr.DeviceEntryDisabler.INTEGRATION:
                registry.async_update_device(device.id, disabled_by=None)
        elif device.disabled_by is None:
            registry.async_update_device(device.id, disabled_by=dr.DeviceEntryDisabler.INTEGRATION)
    entities = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entities, entry_id):
        if entity.unique_id.startswith(MODULE_ID_PREFIX) and entity.unique_id.endswith("_inventory"):
            entities.async_remove(entity.entity_id)
    for device in dr.async_entries_for_config_entry(registry, entry_id):
        if (
            device.config_subentry_id == subentry_id
            and device.model in ("TF-BUS", "Z-WAVE")
            and any(
                domain == DOMAIN and identifier.startswith(MODULE_ID_PREFIX) and identifier not in modules
                for domain, identifier in device.identifiers
            )
        ):
            if not er.async_entries_for_device(entities, device.id, include_disabled_entities=True):
                registry.async_remove_device(device.id)
            elif device.disabled_by is None:
                registry.async_update_device(device.id, disabled_by=dr.DeviceEntryDisabler.INTEGRATION)


@callback
def async_remove_native_modules(
    hass: HomeAssistant, entry_id: str, subentry_id: str, module_ids: Collection[str],
) -> None:
    registry = dr.async_get(hass)
    for identifier in module_ids:
        if identifier.startswith(MODULE_ID_PREFIX) and (
            device := registry.async_get_device_by_identifier((DOMAIN, identifier), entry_id)
        ) is not None and device.config_subentry_id == subentry_id:
            registry.async_remove_device(device.id)
