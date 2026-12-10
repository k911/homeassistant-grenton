import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.entity import Entity

from .coordinator import GrentonCoordinator
from .domain.clu import GrentonClu
from .domain.encryption import GrentonEncryption
from .domain.entities.clu import GrentonCluEntity
from .domain.entities.clu_state import clu_entities as create_clu_entities
from .domain.entities.clu_variables import (
    GrentonCluVariableSensor,
    GrentonCluVariableSwitch,
)
from .domain.entities.on_off import GrentonEntityOnOff
from .domain.entities.value_v2 import ValueV2Configuration, configured_value_v2_type
from .dto.mobile_interface import GrentonMobileInterfaceDto
from .entity_groups import async_prepare_entity_groups, async_track_entity_reads
from .firmware import MODULE_ID_PREFIX, FirmwareChecks
from .firmware_inventory import CONF_CLU_INVENTORY, async_register_clu_mac
from .frontend import async_register_scene_editor
from .integration_config import GrentonConfigEntry, GrentonConfigEntryData, RuntimeData
from .mappers.device_mapper import DeviceMapper
from .services import async_setup_services
from .update import GrentonFirmwareUpdate

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SWITCH, Platform.SENSOR, Platform.LIGHT, Platform.BINARY_SENSOR, Platform.BUTTON, Platform.NUMBER, Platform.COVER, Platform.CAMERA, Platform.CLIMATE, Platform.UPDATE]

async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Make CLU actions available even before a config entry is loaded."""
    async_setup_services(hass)
    return True

async def async_setup_entry(hass: HomeAssistant, config_entry: GrentonConfigEntry) -> bool:
    _LOGGER.debug("Initializing Home Assistant Grenton integration")
    await async_register_scene_editor(hass)
    
    config_data: GrentonConfigEntryData = config_entry.data # type: ignore

    validation: dict[str, bool] = {}
    mobile_interface_dto = GrentonMobileInterfaceDto.model_validate(
        config_data["interface"], context=validation
    )
    
    # Create coordinator first (before devices need it)
    encryption = GrentonEncryption.from_dto(mobile_interface_dto.encryption)
    clus = [GrentonClu.from_dto(clu) for clu in mobile_interface_dto.clus]
    coordinator = GrentonCoordinator(hass, config_entry, clus, encryption)
    
    _LOGGER.debug("Loaded interface with %d CLU(s)", len(clus))
    _LOGGER.debug("CLU details:")
    for clu in clus:
        _LOGGER.debug("- CLU %s (%s) at %s:%d", clu.name, clu.serial_number, clu.ip, clu.port)
    
    # Map mobile interface DTO to devices
    devices = DeviceMapper.from_mobile_interface(mobile_interface_dto, coordinator)

    _LOGGER.debug("Mapped %d device(s) from mobile interface", len(devices))
    _LOGGER.debug("Device details:")
    for device in devices:
        _LOGGER.debug("- Device %s (%s) with %d entity(ies)", device.type, device.id, len(device.entities))
        _LOGGER.debug("  Entities:")
        for entity in device.entities:
            _LOGGER.debug("  - Entity %s", entity.name)
    
    # Store runtime data
    clu_entities = [
        entity for clu in clus for entity in create_clu_entities(coordinator, clu)
    ]
    firmware_checks = FirmwareChecks(hass, config_entry, coordinator, clus, encryption)
    clu_entities.extend(
        GrentonFirmwareUpdate(firmware_checks, clu)
        for clu in firmware_checks.clus.values()
    )
    config_entry.runtime_data = RuntimeData(
        coordinator=coordinator, devices=devices, clu_entities=clu_entities,
        firmware_checks=firmware_checks,
    )

    # Setup the coordinator
    try:
        firmware_checks.physical_subentry_id = await async_prepare_entity_groups(
            hass, config_entry
        )
        async_track_entity_reads(hass, config_entry, firmware_checks.states.values())
        await coordinator.async_setup()
        await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)
        profiles = config_entry.data.get(CONF_CLU_INVENTORY, {})
        for clu in clus:
            async_register_clu_mac(hass, config_entry.entry_id, clu, profiles.get(clu.id))
        firmware_checks.async_register_discovered_modules()
    except BaseException:
        await firmware_checks.async_shutdown()
        await coordinator.async_shutdown()
        raise

    if not validation.get("has_invalid_widgets") and all(device.entities for device in devices):
        _cleanup_orphans(hass, config_entry, devices, clu_entities)

    return True


def _cleanup_orphans(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    devices: list,
    clu_entities: list[Entity],
) -> None:
    """Remove entity/device registry entries that no longer back a widget or CLU.

    Widget and CLU IDs provide stable registry identities. After a reconfigure
    that drops either, the old rows would otherwise linger as `unavailable`.
    """
    valid_entity_uids: set[str] = {
        entity.unique_id
        for device in devices
        for entity in device.entities
        if entity.unique_id
    }
    valid_device_identifiers: set[tuple[str, str]] = {
        ("grenton", device.id) for device in devices
    }
    valid_entity_uids.update(
        entity.unique_id for entity in clu_entities if entity.unique_id
    )
    for entity in clu_entities:
        if info := entity.device_info:
            valid_device_identifiers.update(info.identifiers)

    configured_entity_domains = {
        entity.unique_id: entity.default_entity_type
        for device in devices
        for entity in device.entities
        if isinstance(entity, GrentonEntityOnOff)
    }

    configured_entity_domains.update(
        {
            entity.unique_id: configured_value_v2_type(
                entity.coordinator, entity.unique_id
            )
            for device in devices
            for entity in device.entities
            if isinstance(entity, ValueV2Configuration)
        }
    )
    configured_entity_domains.update(
        {
            entity.unique_id: "switch"
            if isinstance(entity, GrentonCluVariableSwitch)
            else "sensor"
            for entity in clu_entities
            if isinstance(entity, (GrentonCluVariableSwitch, GrentonCluVariableSensor))
        }
    )

    entity_reg = er.async_get(hass)
    for entry in er.async_entries_for_config_entry(entity_reg, config_entry.entry_id):
        if entry.unique_id not in valid_entity_uids or (
            entry.unique_id in configured_entity_domains
            and entry.domain != configured_entity_domains[entry.unique_id]
        ):
            _LOGGER.debug("Removing orphaned entity %s (uid=%s)", entry.entity_id, entry.unique_id)
            entity_reg.async_remove(entry.entity_id)

    device_reg = dr.async_get(hass)
    registered_devices = dr.async_entries_for_config_entry(device_reg, config_entry.entry_id)
    valid_device_ids = {
        device.id for device in registered_devices
        if device.identifiers & valid_device_identifiers
    }
    for device in registered_devices:
        if device.via_device_id in valid_device_ids and any(
            domain == "grenton" and identifier.startswith(MODULE_ID_PREFIX)
            for domain, identifier in device.identifiers
        ):
            continue
        if not any(identifier in valid_device_identifiers for identifier in device.identifiers):
            _LOGGER.debug("Removing orphaned device %s", device.id)
            if getattr(device, "config_entry_id", None) == config_entry.entry_id:
                # Current HA devices belong to one config entry.
                device_reg.async_remove_device(device.id)
            else:
                # Older HA versions can share a device across config entries.
                device_reg.async_update_device(device.id, remove_config_entry_id=config_entry.entry_id)
        elif (device.configuration_url or "").startswith(
            "homeassistant://grenton-configure/"
        ):
            # Clear links saved by earlier versions without changing device identity.
            device_reg.async_update_device(device.id, configuration_url=None)

async def async_unload_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    coordinator: GrentonCoordinator = config_entry.runtime_data.coordinator
    
    # Keep a working coordinator if HA cannot unload one of its platforms.
    unload_ok = await hass.config_entries.async_unload_platforms(config_entry, PLATFORMS)
    if unload_ok:
        if firmware_checks := config_entry.runtime_data.firmware_checks:
            await firmware_checks.async_shutdown()
        await coordinator.async_shutdown()
    
    return unload_ok
