"""Download the native definitions behind a configured physical module."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry

from .const import DOMAIN
from .integration_config import GrentonConfigEntry


async def async_get_device_diagnostics(
    hass: HomeAssistant, config_entry: GrentonConfigEntry, device: DeviceEntry,
) -> dict:
    modules = config_entry.runtime_data.native_modules
    for domain, identifier in device.identifiers:
        if domain == DOMAIN and (module := modules.get(identifier)) is not None:
            return module.diagnostics()
    return {"model": device.model, "model_id": device.model_id, "firmware": device.sw_version}
