"""Home Assistant entry points for the Grenton integration."""

from contextlib import AsyncExitStack

from homeassistant.core import HomeAssistant
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .discovery.inventory import async_controller_inventory
from .entity_groups import PHYSICAL, async_prepare_entity_groups
from .entity_registry import (
    async_cleanup_native_registry,
    async_cleanup_orphans,
    async_migrate_registry_entries,
    async_register_native_modules,
    async_track_entity_reads,
)
from .firmware.inventory import CONF_CLU_INVENTORY, async_register_clu_mac
from .frontend import async_register_scene_editor
from .integration_config import GrentonConfigEntry
from .platforms import PLATFORMS
from .rclu import SETTINGS, async_attach, track_options
from .rclu.config import CONFIG_SCHEMA as CONFIG_SCHEMA
from .runtime import async_build_runtime
from .services import async_setup_services


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Make CLU actions available even before a config entry is loaded."""
    settings = config.get(DOMAIN, {}).get("rclu", {})
    hass.data[SETTINGS] = settings
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, config_entry: GrentonConfigEntry) -> bool:
    """Start the CLU coordinator and load the configured entities."""
    await async_register_scene_editor(hass)
    runtime, can_cleanup = await async_build_runtime(hass, config_entry)
    config_entry.runtime_data = runtime
    coordinator = runtime.coordinator
    firmware_checks = runtime.firmware_checks
    inventory = async_controller_inventory(hass, config_entry)

    async with AsyncExitStack() as cleanup:
        cleanup.push_async_callback(coordinator.async_shutdown)
        cleanup.callback(inventory.close)
        if firmware_checks is not None:
            cleanup.push_async_callback(firmware_checks.async_shutdown)
        await async_attach(hass, config_entry)
        subentry_ids = await async_prepare_entity_groups(hass, config_entry)
        physical_subentry_id = subentry_ids[PHYSICAL]
        duplicate_clus = async_migrate_registry_entries(hass, config_entry, subentry_ids)
        async_register_native_modules(
            hass, config_entry.entry_id, physical_subentry_id,
            coordinator.clus, runtime.native_modules,
        )
        required_sources = firmware_checks.states.values() if firmware_checks else ()
        async_track_entity_reads(hass, config_entry, required_sources)
        await coordinator.async_setup()
        inventory.prefetch()

        cleanup.push_async_callback(
            hass.config_entries.async_unload_platforms, config_entry, PLATFORMS,
        )
        await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)
        profiles = config_entry.data.get(CONF_CLU_INVENTORY, {})
        for clu in coordinator.clus:
            async_register_clu_mac(hass, config_entry.entry_id, clu, profiles.get(clu.id))

        async_cleanup_native_registry(
            hass, config_entry.entry_id, physical_subentry_id, runtime.native_modules, duplicate_clus,
        )
        if can_cleanup:
            async_cleanup_orphans(
                hass, config_entry, runtime.devices, runtime.clu_entities, runtime.physical_entities,
            )
        track_options(config_entry)
        cleanup.pop_all()

    return True


async def async_unload_entry(hass: HomeAssistant, config_entry: GrentonConfigEntry) -> bool:
    """Unload platforms before shutting down their shared runtime."""
    if not await hass.config_entries.async_unload_platforms(config_entry, PLATFORMS):
        return False

    runtime = config_entry.runtime_data
    try:
        if runtime.firmware_checks is not None:
            await runtime.firmware_checks.async_shutdown()
    finally:
        await runtime.coordinator.async_shutdown()
    return True
