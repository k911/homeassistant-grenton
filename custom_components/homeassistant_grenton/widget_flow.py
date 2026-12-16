"""Configuration flow for entities imported from the mobile interface."""

from typing import Any

import probatio as vol
from homeassistant.config_entries import SubentryFlowResult
from homeassistant.exceptions import HomeAssistantError

from .entities.base import BaseGrentonEntity
from .entities.configurable import ConfigurableEntity
from .entities.widgets.roller_shutter_v3 import GrentonEntityRollerShutterV3
from .entity_picker import GrentonEntitySelector
from .frontend import async_register_scene_editor
from .roller_shutter_options import RollerShutterOptionsMixin
from .subentry_flow import GrentonSettingsFlow


class GrentonWidgetsFlow(RollerShutterOptionsMixin, GrentonSettingsFlow):
    """Configure widgets without re-importing the mobile interface."""

    selected_entity_uid: str | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        return await self.async_step_manage()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        return await self.async_step_manage()

    async def async_step_manage(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        # A browser can open configuration before integration setup has registered its selectors.
        await async_register_scene_editor(self.hass, notify_clients=True)
        return self.async_show_menu(step_id="manage", menu_options=["entity_list"])

    async def async_step_entity_list(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """List configurable widget entities registered in Home Assistant."""
        entities = self._get_configurable_entities()
        entity_ids = [e.entity_id for e in entities if e.entity_id]

        if not entity_ids:
            return self.async_abort(reason="no_configurable_entities")

        if user_input is not None:
            # User selected an entity to configure (entity_id)
            selected = user_input.get("entity")
            if selected:
                # Resolve to unique_id for stable internal reference
                matched = next((e for e in entities if e.entity_id == selected), None)
                if not matched:
                    return self.async_abort(reason="entity_not_found")
                self.selected_entity_uid = matched.unique_id
                self.entity_config = None
                self.current_step_index = 0
                if isinstance(matched, GrentonEntityRollerShutterV3):
                    return await self.async_step_shutter()
                return await self.async_step_configure_entity()

        # The selector filters locally while retaining HA's native entity search.
        return self.async_show_form(
            step_id="entity_list",
            last_step=False,
            data_schema=vol.Schema(
                {
                    # HA cannot infer an initial value for a custom selector.
                    vol.Required(
                        "entity", description={"suggested_value": ""}
                    ): GrentonEntitySelector({"include_entities": sorted(entity_ids)}),
                }
            ),
        )

    async def async_step_configure_entity(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Open or continue the selected entity's configuration form."""
        entity = next(
            (e for e in self._get_configurable_entities() if e.unique_id == self.selected_entity_uid),
            None,
        )
        if not isinstance(entity, ConfigurableEntity):
            return self.async_abort(reason="entity_not_found")

        errors: dict[str, str] = {}
        if self.entity_config is None:
            self.entity_config = {}
            self.current_step_index = 0
            try:
                await entity.async_prepare_configuration()
            except HomeAssistantError:
                errors["base"] = "cannot_read_configuration"

        schema = entity.configuration_schema
        if schema is None or not (steps := schema.steps):
            return self.async_abort(reason="entity_not_configurable")
        return await self._async_edit_configuration(
            steps,
            entity.configuration,
            entity.name or entity.label,
            entity.apply_configuration,
            entity.reload_after_configuration,
            user_input,
            errors,
        )

    def _get_configurable_entities(self) -> list[BaseGrentonEntity]:
        """Get configurable widgets from the loaded integration."""
        runtime_data = getattr(self.config_entry, "runtime_data", None)
        if runtime_data is None:
            return []

        return [
            entity
            for device in runtime_data.devices
            for entity in device.entities
            if isinstance(entity, ConfigurableEntity) and isinstance(entity, BaseGrentonEntity)
        ]

    # Form IDs are used by Home Assistant's flow dispatcher and translations.
    async_step_configure_sensor_class = async_step_configure_entity
    async_step_configure_sensor_unit = async_step_configure_entity
    async_step_configure_binary_sensor_class = async_step_configure_entity
    async_step_configure_dimmer_state = async_step_configure_entity
    async_step_configure_dimmer_on_action = async_step_configure_entity
    async_step_configure_dimmer_off_action = async_step_configure_entity
    async_step_configure_dimmer_brightness_action = async_step_configure_entity
    async_step_configure_on_off_state = async_step_configure_entity
    async_step_configure_on_off_on_action = async_step_configure_entity
    async_step_configure_on_off_off_action = async_step_configure_entity
    async_step_configure_scene_action = async_step_configure_entity
    async_step_configure_shutter_settings = async_step_configure_entity
    async_step_configure_slider_mode = async_step_configure_entity
    async_step_configure_slider_class = async_step_configure_entity
    async_step_configure_slider_unit = async_step_configure_entity
    async_step_configure_thermostat = async_step_configure_entity
    async_step_configure_value_v2_binary = async_step_configure_entity
    async_step_configure_value_v2_type = async_step_configure_entity
