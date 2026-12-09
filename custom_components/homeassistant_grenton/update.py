"""Expose read-only CLU firmware availability in Home Assistant."""

from homeassistant.components.update import UpdateDeviceClass, UpdateEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .domain.api.firmware_catalog import version_key
from .domain.clu import GrentonClu
from .domain.entities.clu import clu_device_info
from .entity_groups import async_add_platform_entities
from .firmware import FirmwareChecks
from .integration_config import GrentonConfigEntry


class GrentonFirmwareUpdate(UpdateEntity):
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_release_summary = "Install firmware updates through Grenton Object Manager."

    def __init__(self, checks: FirmwareChecks, clu: GrentonClu) -> None:
        self.checks = checks
        self.clu_id = clu.id
        self._attr_unique_id = f"clu_{clu.id}_firmware_update"
        self._attr_device_info = clu_device_info(clu)

    @property
    def installed_version(self) -> str | None:
        return self.checks.installed(self.clu_id)

    @property
    def latest_version(self) -> str | None:
        return self.checks.latest(self.clu_id)

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        try:
            return version_key(latest_version) > version_key(installed_version)
        except ValueError:
            return False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(
            self.hass, self.checks.signal, self.async_write_ha_state
        ))


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: GrentonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_platform_entities(config_entry, async_add_entities, GrentonFirmwareUpdate)
    if firmware_checks := config_entry.runtime_data.firmware_checks:
        firmware_checks.start()
