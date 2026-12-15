"""Expose native Grenton option controls."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity_groups import async_add_platform_entities
from .integration_config import GrentonConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: GrentonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_platform_entities(config_entry, async_add_entities, Platform.SELECT)
