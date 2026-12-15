"""Expose firmware checks and installs for the local interface catalog."""

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .domain.api.firmware_catalog import (
    HardwareSignature,
    compatible_release,
    firmware_display_version,
    module_version_key,
    version_key,
)
from .domain.clu import GrentonClu
from .domain.native_discovery import hardware_profile
from .entities.clu.clu import clu_device_info
from .entities.modules.physical_devices import NativeModule
from .entity_groups import async_add_platform_entities
from .firmware.checks import FirmwareChecks
from .integration_config import GrentonConfigEntry
from .interface_updates import (
    CATALOG_ERRORS,
    InterfaceCatalogCoordinator,
    catalog_version,
)


class _GrentonFirmwareUpdate(UpdateEntity):
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_release_summary = "Install firmware updates through Grenton Object Manager."

    def __init__(self, checks: FirmwareChecks) -> None:
        self.checks = checks

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        try:
            return version_key(latest_version) > version_key(installed_version)
        except ValueError:
            return False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        translations = await async_get_translations(
            self.hass, self.hass.config.language, "common", {DOMAIN},
        )
        self._attr_release_summary = translations.get(
            f"component.{DOMAIN}.common.firmware_update_summary", self._attr_release_summary,
        )
        self.async_on_remove(async_dispatcher_connect(
            self.hass, self.checks.signal, self.async_write_ha_state
        ))


class GrentonFirmwareUpdate(_GrentonFirmwareUpdate):
    def __init__(self, checks: FirmwareChecks, clu: GrentonClu) -> None:
        super().__init__(checks)
        self.clu_id = clu.id
        self._attr_unique_id = f"clu_{clu.id}_firmware_update"
        self._attr_device_info = clu_device_info(clu)

    @property
    def installed_version(self) -> str | None:
        return firmware_display_version(self.checks.installed(self.clu_id))

    @property
    def latest_version(self) -> str | None:
        return firmware_display_version(self.checks.latest(self.clu_id))


class GrentonModuleFirmwareUpdate(_GrentonFirmwareUpdate):
    def __init__(self, checks: FirmwareChecks, module: NativeModule) -> None:
        super().__init__(checks)
        self.module = module
        profile = hardware_profile(module.inventory)
        assert profile is not None
        self.signature: HardwareSignature = profile[:3]
        self._attr_unique_id = f"{module.identifier}_firmware_update"
        self._attr_device_info = module.device_info()

    @property
    def installed_version(self) -> str | None:
        return firmware_display_version(self.checks.module_installed(self.module.inventory, self.signature))

    @property
    def latest_version(self) -> str | None:
        if (catalog := self.checks.catalog) and (installed := self.installed_version):
            return firmware_display_version(compatible_release(
                catalog, self.signature, installed, allow_release_only=True,
            ))
        return None

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        try:
            installed = module_version_key(installed_version)
            return version_key(latest_version)[:len(installed)] > installed
        except ValueError:
            return False


class GrentonInterfaceCatalogUpdate(CoordinatorEntity[InterfaceCatalogCoordinator], UpdateEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "interface_catalog"
    _attr_supported_features = UpdateEntityFeature.INSTALL
    _attr_title = "Grenton interfaces"
    _attr_release_summary = "Updates the device definitions stored in Home Assistant."

    def __init__(self, coordinator: InterfaceCatalogCoordinator, entry: GrentonConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"interface_catalog_{entry.unique_id or entry.entry_id}"

    @property
    def installed_version(self) -> str | None:
        installed = self.coordinator.data.installed
        return catalog_version(installed.name) if installed else None

    @property
    def latest_version(self) -> str | None:
        return self.coordinator.data.latest

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        try:
            return version_key(latest_version) > version_key(installed_version)
        except ValueError:
            return latest_version != installed_version

    async def async_install(self, version: str | None, backup: bool, **kwargs) -> None:
        try:
            await self.coordinator.async_install_latest()
        except CATALOG_ERRORS as error:
            raise HomeAssistantError("Could not install the Grenton interface catalog") from error


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: GrentonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_platform_entities(config_entry, async_add_entities, Platform.UPDATE)
    if firmware_checks := config_entry.runtime_data.firmware_checks:
        firmware_checks.start()
    if catalog := config_entry.runtime_data.interface_catalog:
        config_entry.async_create_background_task(hass, catalog.async_request_refresh(), "Grenton interface catalog")
