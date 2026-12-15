"""Manage config subentries and route entities to Home Assistant platforms."""

from collections.abc import Iterator
from types import MappingProxyType

from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.translation import async_get_translations

from .const import DOMAIN
from .integration_config import GrentonConfigEntry, RuntimeData
from .platforms import PLATFORM_ENTITY_TYPES

WIDGETS = "widgets"
PHYSICAL = "physical_devices"
GROUP_TITLES = {WIDGETS: "Widgets and virtual objects", PHYSICAL: "Physical devices"}


def grouped_entities(runtime: RuntimeData) -> Iterator[tuple[str, Entity]]:
    for device in runtime.devices:
        for entity in device.entities:
            yield WIDGETS, entity
    for physical_entity in runtime.clu_entities:
        yield PHYSICAL, physical_entity
    for physical_entity in runtime.physical_entities:
        yield PHYSICAL, physical_entity


@callback
def async_add_platform_entities(
    entry: GrentonConfigEntry,
    add_entities: AddConfigEntryEntitiesCallback,
    platform: Platform,
) -> None:
    subentry_ids = {
        subentry.subentry_type: subentry.subentry_id
        for subentry in entry.subentries.values()
    }
    entity_type = PLATFORM_ENTITY_TYPES[platform]
    groups: dict[str | None, list[Entity]] = {}
    for group, entity in grouped_entities(entry.runtime_data):
        if isinstance(entity, entity_type):
            groups.setdefault(subentry_ids.get(group), []).append(entity)
    for subentry_id, entities in groups.items():
        if subentry_id is None:
            add_entities(entities)
        else:
            add_entities(entities, config_subentry_id=subentry_id)


async def async_prepare_entity_groups(
    hass: HomeAssistant, entry: GrentonConfigEntry
) -> dict[str, str]:
    subentry_ids = {
        subentry.subentry_type: subentry.subentry_id
        for subentry in entry.subentries.values()
    }
    if GROUP_TITLES.keys() - subentry_ids.keys():
        translations = await async_get_translations(
            hass, hass.config.language, "config_subentries", {DOMAIN}
        )
        for group, default_title in GROUP_TITLES.items():
            if group in subentry_ids:
                continue
            subentry = ConfigSubentry(
                data=MappingProxyType({}),
                subentry_type=group,
                title=translations.get(
                    f"component.{DOMAIN}.config_subentries.{group}.title", default_title
                ),
                unique_id=group,
            )
            hass.config_entries.async_add_subentry(entry, subentry)
            subentry_ids[group] = subentry.subentry_id

    return subentry_ids
