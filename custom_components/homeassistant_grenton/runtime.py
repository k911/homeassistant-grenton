"""Assemble the Home Assistant runtime for one Grenton config entry."""

import logging
from typing import cast

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .coordinator import GrentonCoordinator
from .discovery.physical import CONF_PHYSICAL_MODULES
from .discovery.variables import (
    CONF_CLU_VARIABLE_INVENTORY,
    async_collect_clu_variables,
)
from .domain.clu import GrentonClu
from .domain.encryption import GrentonEncryption
from .dto.mobile_interface import GrentonMobileInterfaceDto
from .entities.clu.clu_state import clu_entities as create_clu_entities
from .entities.modules.physical_devices import (
    NativeModule,
    load_native_definitions,
    native_entities,
)
from .entities.widgets.devices.thermostat_v2 import GrentonDeviceThermostatV2
from .entities.widgets.thermostat_limit_sensor import GrentonThermostatLimitSensor
from .entity_groups import PHYSICAL
from .firmware.checks import FirmwareChecks
from .integration_config import GrentonConfigEntry, GrentonConfigEntryData, RuntimeData
from .interface_updates import async_get_interface_catalog
from .mappers.device_mapper import DeviceMapper
from .update import (
    GrentonFirmwareUpdate,
    GrentonInterfaceCatalogUpdate,
    GrentonModuleFirmwareUpdate,
)

_LOGGER = logging.getLogger(__name__)


async def async_build_runtime(
    hass: HomeAssistant, config_entry: GrentonConfigEntry,
) -> tuple[RuntimeData, bool]:
    """Build entities and report whether it is safe to remove stale registry rows."""
    config_data = cast(GrentonConfigEntryData, config_entry.data)

    validation: dict[str, bool] = {}
    mobile_interface_dto = GrentonMobileInterfaceDto.model_validate(
        config_data["interface"], context=validation
    )

    encryption = GrentonEncryption.from_dto(mobile_interface_dto.encryption)
    clus = [GrentonClu.from_dto(clu) for clu in mobile_interface_dto.clus]
    saved_variables = config_data.get(CONF_CLU_VARIABLE_INVENTORY, {})
    variable_inventory = await async_collect_clu_variables(
        hass, config_data["interface"], saved_variables,
    )
    if variable_inventory != saved_variables:
        hass.config_entries.async_update_entry(
            config_entry, data={**config_entry.data, CONF_CLU_VARIABLE_INVENTORY: variable_inventory},
        )
    coordinator = GrentonCoordinator(hass, config_entry, clus, encryption)

    _LOGGER.debug("Loaded interface with %d CLU(s)", len(clus))
    _LOGGER.debug("CLU details:")
    for clu in clus:
        _LOGGER.debug("- CLU %s (%s) at %s:%d", clu.name, clu.serial_number, clu.ip, clu.port)

    devices = DeviceMapper.from_mobile_interface(mobile_interface_dto, coordinator)
    thermostats = [device for device in devices if isinstance(device, GrentonDeviceThermostatV2)]
    if thermostats:
        registered_sensors = {
            row.unique_id
            for row in er.async_entries_for_config_entry(
                er.async_get(hass), config_entry.entry_id
            )
            if row.platform == DOMAIN and row.domain == Platform.SENSOR
        }
        # Keep read-only thermostat bounds for existing dashboards and automations.
        for thermostat in thermostats:
            thermostat.entities = [
                entity
                for entity in thermostat.entities
                if not isinstance(entity, GrentonThermostatLimitSensor)
                or entity.unique_id in registered_sensors
            ]

    _LOGGER.debug("Mapped %d device(s) from mobile interface", len(devices))
    _LOGGER.debug("Device details:")
    for device in devices:
        _LOGGER.debug("- Device %s (%s) with %d entity(ies)", device.type, device.id, len(device.entities))
        _LOGGER.debug("  Entities:")
        for entity in device.entities:
            _LOGGER.debug("  - Entity %s", entity.name)

    clu_entities = [
        entity for clu in clus for entity in create_clu_entities(coordinator, clu)
    ]
    firmware_checks = FirmwareChecks(hass, config_entry, coordinator, clus, encryption)
    clu_entities.extend(
        GrentonFirmwareUpdate(firmware_checks, clu)
        for clu in firmware_checks.clus.values()
    )
    catalog = async_get_interface_catalog(hass) if clus else None
    physical_entities: list[Entity] = []
    native_modules: dict[str, NativeModule] = {}
    physical = next((subentry for subentry in config_entry.subentries.values() if subentry.subentry_type == PHYSICAL), None)
    if catalog is not None:
        physical_entities.append(GrentonInterfaceCatalogUpdate(catalog, config_entry))
        modules = physical.data.get(CONF_PHYSICAL_MODULES, {}) if physical else {}
        serials = {clu.id: clu.serial_number for clu in clus}
        modules = {
            key: module for key, module in modules.items()
            if serials.get(module["clu_id"]) == module["clu_serial"]
        }
        cached_path = await catalog.async_load_installed()
        try:
            native_modules, controllers = await hass.async_add_executor_job(
                load_native_definitions, cached_path, modules, firmware_checks.profiles,
            )
        except (OSError, ValueError) as error:
            _LOGGER.warning("Could not load Grenton's cached interfaces (%s)", error)
            native_modules, controllers = {}, {}
        physical_entities.extend(native_entities(coordinator, clus, clu_entities, native_modules, controllers))
        physical_entities.extend(
            GrentonModuleFirmwareUpdate(firmware_checks, module)
            for module in native_modules.values()
            if module.inventory["bus"] == "TF-BUS"
        )
    can_cleanup = not validation.get("has_invalid_widgets") and all(device.entities for device in devices)
    runtime = RuntimeData(
        coordinator=coordinator, devices=devices, clu_entities=clu_entities,
        firmware_checks=firmware_checks, physical_entities=physical_entities,
        native_modules=native_modules, interface_catalog=catalog,
    )
    return runtime, can_cleanup
