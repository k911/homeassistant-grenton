import base64
import logging
from typing import Any

import probatio as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowContext,
    ConfigFlowResult,
    ConfigSubentryFlow,
)
from homeassistant.const import CONF_IP_ADDRESS, CONF_PIN, CONF_PORT
from homeassistant.core import callback

from .const import DOMAIN
from .coordinator import GrentonCoordinator
from .discovery.physical import CONF_PHYSICAL_MODULES, async_discover_physical_devices
from .discovery.variables import (
    CONF_CLU_VARIABLE_INVENTORY,
    async_collect_clu_variables,
)
from .domain.api.object_manager import (
    GrentonObjectManagerApi,
    GrentonObjectManagerAuthError,
    GrentonObjectManagerConnectionError,
    GrentonObjectManagerDataError,
)
from .domain.clu import GrentonClu
from .domain.encryption import GrentonEncryption
from .dto.mobile_interface import GrentonMobileInterfaceDto
from .entity_groups import PHYSICAL, WIDGETS
from .firmware.inventory import CONF_CLU_INVENTORY, collect_setup_inventory
from .flow_cancel import GrentonFormCancel
from .frontend import async_register_scene_editor
from .mappers.device_mapper import DeviceMapper
from .options_flow import GrentonOptionsFlow
from .physical_flow import (
    GrentonPhysicalDevicesFlow,
    PhysicalDeviceSelection,
    async_physical_title,
)
from .widget_flow import GrentonWidgetsFlow

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_IP_ADDRESS): str,
        vol.Required(CONF_PORT, default="9998"): str,
        vol.Required(CONF_PIN): str,
    }
)

class GrentonConfigFlow(
    GrentonFormCancel[ConfigFlowContext, ConfigFlowResult], ConfigFlow, domain=DOMAIN
):
    VERSION = 1

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry: ConfigEntry) -> dict[str, type[ConfigSubentryFlow]]:
        return {PHYSICAL: GrentonPhysicalDevicesFlow, WIDGETS: GrentonWidgetsFlow}
    
    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry):
        """Get the options flow for this handler."""
        return GrentonOptionsFlow()
    
    async def _validate_and_fetch(
        self, user_input: dict[str, Any], entry: ConfigEntry | None = None
    ) -> dict[str, Any]:
        ip_address = user_input[CONF_IP_ADDRESS]
        port = user_input[CONF_PORT]
        pin = "".join(user_input[CONF_PIN].split())
        if not pin.isascii() or not pin.isdecimal():
            raise InvalidAuth()
        
        base_url = f"http://{ip_address}:{port}"
        
        try:
            async with GrentonObjectManagerApi(base_url) as api:
                interface = await api.fetch_mobile_interface(pin)
        except GrentonObjectManagerAuthError:
            raise InvalidAuth()
        except GrentonObjectManagerConnectionError:
            raise CannotConnect()
        except GrentonObjectManagerDataError:
            raise InvalidData()
        try:
            candidate = GrentonMobileInterfaceDto.model_validate(
                interface, context={"validate_widgets": True}
            )
            if (
                len(base64.b64decode(candidate.encryption.key)) not in (16, 24, 32)
                or len(base64.b64decode(candidate.encryption.iv)) != 16
            ):
                raise ValueError("Invalid interface encryption")
            if entry is not None:
                coordinator = GrentonCoordinator(
                    self.hass,
                    entry,
                    [GrentonClu.from_dto(clu) for clu in candidate.clus],
                    GrentonEncryption.from_dto(candidate.encryption),
                    preflight=True,
                )
                devices = DeviceMapper.from_mobile_interface(candidate, coordinator)
                if any(not device.entities for device in devices):
                    raise ValueError("A supported widget has no entities")
        except (ValueError, TypeError, IndexError, KeyError) as error:
            _LOGGER.debug("Rejected invalid Grenton interface (%s)", type(error).__name__)
            raise InvalidData() from None
        return {**user_input, CONF_PIN: pin, "interface": interface}
        
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input:
            try:
                entry_data = await self._validate_and_fetch(user_input)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except InvalidData:
                errors["base"] = "invalid_data"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception as e:
                _LOGGER.exception("Unexpected exception: %s", e)
                errors["base"] = "unknown"
            else:
                interface_id = str(entry_data["interface"].get("id"))

                await self.async_set_unique_id(interface_id)
                self._abort_if_unique_id_configured()

                interface = entry_data["interface"]
                if not interface.get("clus"):
                    return self.async_create_entry(title=interface_id, data=entry_data)
                discovery = await async_discover_physical_devices(self.hass, interface)
                profiles = discovery.profiles
                if discovery.warning == "physical_catalog_unavailable":
                    profiles = await collect_setup_inventory(interface, {})
                if profiles:
                    entry_data[CONF_CLU_INVENTORY] = profiles
                if discovery.variables:
                    entry_data[CONF_CLU_VARIABLE_INVENTORY] = discovery.variables
                self._physical_entry_data = entry_data
                self._physical_selection = PhysicalDeviceSelection(discovery)
                return await self.async_step_physical_devices(
                    None if discovery.modules or discovery.warning else {},
                )

        if user_input is None:
            await async_register_scene_editor(self.hass, notify_clients=True)
        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
        )

    async def async_step_physical_devices(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            try:
                modules = self._physical_selection.validate(user_input)
            except ValueError:
                pass
            else:
                return self.async_create_entry(
                    title=str(self._physical_entry_data["interface"]["id"]),
                    data=self._physical_entry_data,
                    subentries=[{
                        "subentry_type": PHYSICAL,
                        "unique_id": PHYSICAL,
                        "title": await async_physical_title(self.hass),
                        "data": {CONF_PHYSICAL_MODULES: modules},
                    }],
                )
        return self.async_show_form(step_id="physical_devices", **self._physical_selection.form(user_input))

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Re-fetch the mobile interface for the existing config entry."""
        errors: dict[str, str] = {}
        entry = self._get_reconfigure_entry()

        if user_input:
            try:
                entry_data = await self._validate_and_fetch(user_input, entry)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except InvalidData:
                errors["base"] = "invalid_data"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception as e:
                _LOGGER.exception("Unexpected exception: %s", e)
                errors["base"] = "unknown"
            else:
                interface_id = str(entry_data["interface"].get("id"))

                await self.async_set_unique_id(interface_id)
                self._abort_if_unique_id_mismatch(reason="wrong_interface")

                profiles = await collect_setup_inventory(
                    entry_data["interface"], entry.data.get(CONF_CLU_INVENTORY, {})
                )
                if profiles:
                    entry_data[CONF_CLU_INVENTORY] = profiles
                variables = await async_collect_clu_variables(
                    self.hass, entry_data["interface"],
                    entry.data.get(CONF_CLU_VARIABLE_INVENTORY, {}), refresh=True,
                )
                if variables:
                    entry_data[CONF_CLU_VARIABLE_INVENTORY] = variables
                return self.async_update_reload_and_abort(
                    entry,
                    data=entry_data,
                )

        if user_input is None:
            await async_register_scene_editor(self.hass, notify_clients=True)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA,
                {
                    CONF_IP_ADDRESS: entry.data.get(CONF_IP_ADDRESS),
                    CONF_PORT: entry.data.get(CONF_PORT),
                },
            ),
            errors=errors,
        )



class CannotConnect(Exception):
    pass

class InvalidAuth(Exception):
    pass

class InvalidData(Exception):
    pass
