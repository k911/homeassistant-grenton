"""Options flow for Grenton integration."""

from collections.abc import Awaitable, Callable
from typing import Any, cast

import probatio as vol
from homeassistant.config_entries import ConfigFlowResult, OptionsFlowWithReload
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import selector

from .clu_settings import (
    CONF_REGISTRATION_INTERVAL,
    CONF_SUBSCRIPTION_ID,
    MAX_REGISTRATION_INTERVAL,
    MAX_SUBSCRIPTION_ID,
    MIN_REGISTRATION_INTERVAL,
    MIN_SUBSCRIPTION_ID,
    registration_interval,
    subscription_id,
    validate_registration_interval,
    validate_subscription_id,
)
from .domain.device_types import CLU_Z_WAVE, clu_device_type
from .entities.base import BaseGrentonEntity
from .entities.clu.clu_variables import (
    CluVariableConfigurationSchema,
    normalize_variable,
    variable_definitions,
    variable_options,
)
from .entities.configurable import ConfigurableEntity, StepDefinition
from .entities.widgets.roller_shutter_v3 import GrentonEntityRollerShutterV3
from .entity_picker import GrentonEntitySelector
from .firmware.inventory import firmware_check_index
from .firmware.schedule import (
    CATALOG_INTERVALS,
    CONF_CATALOG_INTERVAL,
    CONF_FIRMWARE_SCHEDULE,
    CONF_INVENTORY_DAY,
    CONF_INVENTORY_INTERVAL,
    CONF_INVENTORY_TIME,
    INVENTORY_INTERVALS,
    WEEKDAYS,
    FirmwareSchedule,
)
from .frontend import async_register_scene_editor
from .integration_config import GrentonConfigEntry
from .read_policy import (
    CONF_CLU_READ_SETTINGS,
    CONF_SLOW_READ_INTERVAL,
    MAX_SLOW_READ_INTERVAL,
    MIN_SLOW_READ_INTERVAL,
    slow_read_interval,
    validate_slow_read_interval,
)
from .roller_shutter_options import RollerShutterOptionsMixin


class GrentonOptionsFlow(RollerShutterOptionsMixin, OptionsFlowWithReload):
    """Handle options flow for Grenton integration."""

    automatic_reload = False

    # Persist the selected entity unique_id for stable lookup
    selected_entity_uid: str | None = None
    # Accumulated config across steps
    entity_config: dict[str, Any] | None = None
    # Current step index
    current_step_index: int = 0

    _variable_id: str | None = None

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Separate per-CLU connection settings from individual entities."""
        # Startup can precede frontend setup. Ensure selectors exist when a
        # browser actually opens configuration, including after an update.
        await async_register_scene_editor(self.hass, notify_clients=True)
        menu = ["clu_read_settings", "entity_list"]
        if any(
            firmware_check_index(clu_device_type(str(clu.get("serialNumber", "")))) is not None
            for clu in self.config_entry.data.get("interface", {}).get("clus", [])
        ):
            menu.append("firmware_checks")
        return self.async_show_menu(step_id="init", menu_options=menu)

    async def async_step_firmware_checks(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        saved = self.config_entry.options.get(CONF_FIRMWARE_SCHEDULE, {})
        if user_input is not None:
            self._firmware_schedule = {**saved, **user_input}
            if user_input[CONF_INVENTORY_INTERVAL] == "off":
                return self._save_firmware_schedule()
            return await self.async_step_firmware_check_time()
        schema = vol.Schema({
            vol.Required(CONF_CATALOG_INTERVAL, default=saved.get(CONF_CATALOG_INTERVAL, "daily")):
                selector.SelectSelector(selector.SelectSelectorConfig(
                    options=list(CATALOG_INTERVALS), translation_key="firmware_catalog_interval",
                )),
            vol.Required(CONF_INVENTORY_INTERVAL, default=saved.get(CONF_INVENTORY_INTERVAL, "weekly")):
                selector.SelectSelector(selector.SelectSelectorConfig(
                    options=list(INVENTORY_INTERVALS), translation_key="firmware_inventory_interval",
                )),
        })
        return self.async_show_form(step_id="firmware_checks", data_schema=schema)

    async def async_step_firmware_check_time(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._firmware_schedule.update(user_input)
            return self._save_firmware_schedule()
        saved = self._firmware_schedule
        fields: dict[vol.Required, selector.Selector[Any]] = {
            vol.Required(CONF_INVENTORY_TIME, default=saved.get(CONF_INVENTORY_TIME, "04:00:00")):
                selector.TimeSelector(),
        }
        if saved[CONF_INVENTORY_INTERVAL] == "weekly":
            fields = {
                vol.Required(CONF_INVENTORY_DAY, default=saved.get(CONF_INVENTORY_DAY, "sunday")):
                    selector.SelectSelector(selector.SelectSelectorConfig(
                        options=list(WEEKDAYS), translation_key="firmware_inventory_day",
                    )),
                **fields,
            }
        return self.async_show_form(
            step_id="firmware_check_time", data_schema=vol.Schema(fields), last_step=True
        )

    def _save_firmware_schedule(self) -> ConfigFlowResult:
        options = {**self.config_entry.options, CONF_FIRMWARE_SCHEDULE: self._firmware_schedule}
        runtime = getattr(self.config_entry, "runtime_data", None)
        if runtime is not None and runtime.firmware_checks is not None:
            runtime.firmware_checks.set_schedule(FirmwareSchedule.from_options(options))
        return self.async_create_entry(title="", data=options)

    def _configured_clus(self) -> dict[str, str]:
        """Allow CLU configuration even while the integration is unloaded."""
        return {
            clu["id"]: clu.get("name", clu["id"])
            for clu in self.config_entry.data.get("interface", {}).get("clus", [])
        }

    async def async_step_clu_read_settings(self, user_input=None):
        clus = self._configured_clus()
        errors = {}
        if user_input is not None:
            clu_id = user_input.get("clu_id")
            if clu_id in clus:
                self._clu_id = clu_id
                return await self.async_step_clu_configuration()
            errors["clu_id"] = "invalid_configuration"
        return self.async_show_form(
            step_id="clu_read_settings",
            data_schema=vol.Schema(
                {
                    vol.Required("clu_id"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                {"value": clu_id, "label": f"{name} ({clu_id})"}
                                for clu_id, name in clus.items()
                            ]
                        )
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_clu_configuration(self, user_input=None):
        """Group controller settings and variable management under one CLU."""
        # HA menu headers do not receive placeholders; the description names
        # the selected CLU instead.
        return self.async_show_menu(
            step_id="clu_configuration",
            menu_options=["clu_read_interval", "clu_variables"],
            description_placeholders={
                "clu_name": self._configured_clus()[self._clu_id]
            },
        )

    async def async_step_clu_read_interval(self, user_input=None):
        errors = {}
        interval = slow_read_interval(self.config_entry.options, self._clu_id)
        saved_subscription_id = subscription_id(self.config_entry.options, self._clu_id)
        selected_subscription_id = saved_subscription_id
        zwave = any(
            clu["id"] == self._clu_id
            and clu_device_type(str(clu.get("serialNumber", ""))) == CLU_Z_WAVE
            for clu in self.config_entry.data.get("interface", {}).get("clus", [])
        )
        renewal = registration_interval(self.config_entry.options, self._clu_id)
        if user_input is not None:
            try:
                interval = validate_slow_read_interval(
                    user_input.get(CONF_SLOW_READ_INTERVAL)
                )
            except vol.Invalid:
                errors[CONF_SLOW_READ_INTERVAL] = "invalid_configuration"
            try:
                selected_subscription_id = validate_subscription_id(
                    user_input.get(CONF_SUBSCRIPTION_ID, saved_subscription_id)
                )
            except vol.Invalid:
                errors[CONF_SUBSCRIPTION_ID] = "invalid_configuration"
            if zwave:
                try:
                    renewal = validate_registration_interval(
                        user_input.get(CONF_REGISTRATION_INTERVAL, renewal)
                    )
                except vol.Invalid:
                    errors[CONF_REGISTRATION_INTERVAL] = "invalid_configuration"
            if not errors:
                options = dict(self.config_entry.options)
                settings = dict(options.get(CONF_CLU_READ_SETTINGS, {}))
                settings[self._clu_id] = {
                    **settings.get(self._clu_id, {}),
                    CONF_SLOW_READ_INTERVAL: interval,
                    CONF_SUBSCRIPTION_ID: selected_subscription_id,
                }
                options[CONF_CLU_READ_SETTINGS] = settings
                if zwave:
                    settings[self._clu_id][CONF_REGISTRATION_INTERVAL] = renewal
                runtime = getattr(self.config_entry, "runtime_data", None)
                try:
                    if runtime is not None:
                        await runtime.coordinator.async_set_subscription_id(
                            self._clu_id, selected_subscription_id
                        )
                        if zwave:
                            await runtime.coordinator.async_set_registration_interval(
                                self._clu_id, renewal
                            )
                        if interval != slow_read_interval(
                            self.config_entry.options, self._clu_id
                        ):
                            await runtime.coordinator.async_set_slow_read_interval(
                                self._clu_id, interval
                            )
                except HomeAssistantError:
                    errors["base"] = "cannot_apply_configuration"
                else:
                    self.automatic_reload = False
                    return self.async_create_entry(title="", data=options)
        return self.async_show_form(
            step_id="clu_read_interval",
            last_step=True,
            errors=errors,
            description_placeholders={
                "clu_name": self._configured_clus()[self._clu_id]
            },
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SLOW_READ_INTERVAL, default=interval
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=MIN_SLOW_READ_INTERVAL,
                            max=MAX_SLOW_READ_INTERVAL,
                            step=1,
                            mode=selector.NumberSelectorMode.BOX,
                            unit_of_measurement="s",
                        )
                    ),
                    vol.Required(
                        CONF_SUBSCRIPTION_ID, default=selected_subscription_id
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=MIN_SUBSCRIPTION_ID,
                            max=MAX_SUBSCRIPTION_ID,
                            step=1,
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    **({
                        vol.Required(
                            CONF_REGISTRATION_INTERVAL, default=renewal
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=MIN_REGISTRATION_INTERVAL,
                                max=MAX_REGISTRATION_INTERVAL,
                                step=1,
                                mode=selector.NumberSelectorMode.BOX,
                                unit_of_measurement="s",
                            )
                        ),
                    } if zwave else {}),
                }
            ),
        )

    async def async_step_entity_list(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show list of configurable entities."""
        # Get all configurable entities from the integration
        entities = self._get_configurable_entities()
        # Collect only entities that have a valid entity_id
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
                self._variable_id = None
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
    ) -> ConfigFlowResult:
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

    async def _async_edit_configuration(
        self,
        steps: list[StepDefinition],
        current: dict[str, Any],
        name: str,
        apply: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
        reload: bool,
        user_input: dict[str, Any] | None,
        errors: dict[str, str],
    ) -> ConfigFlowResult:
        """Validate the visible step, then save or advance the draft."""
        index = self.current_step_index
        draft = self.entity_config or {}
        step = steps[index]
        form = step.builder(current, draft)
        candidate = draft
        ready_to_apply = form.complete
        if user_input is not None:
            try:
                values = form.schema(user_input)
                if form.validator is not None:
                    values = form.validator(values)
            except vol.Invalid as error:
                errors[str(error.path[0]) if error.path else "base"] = "invalid_configuration"
                form = step.builder({**current, **user_input}, draft)
                ready_to_apply = False
            else:
                candidate = {**draft, **values}
                next_index = index + 1
                if next_index < len(steps):
                    next_step = steps[next_index]
                    next_form = next_step.builder(current, candidate)
                    ready_to_apply = next_form.complete
                    if not ready_to_apply:
                        self.entity_config = candidate
                        self.current_step_index = index = next_index
                        step, form = next_step, next_form
                else:
                    ready_to_apply = True

        if ready_to_apply:
            try:
                options = await apply(candidate)
            except HomeAssistantError:
                # Leave the last form shown to the user open for correction or retry.
                errors["base"] = "cannot_apply_configuration"
                form = step.builder({**current, **(user_input or {})}, draft)
            else:
                self.automatic_reload = reload
                self.entity_config = None
                self.current_step_index = 0
                return self.async_create_entry(title="", data=options)

        return self.async_show_form(
            step_id=form.step_id or step.step_id,
            last_step=index == len(steps) - 1,
            data_schema=form.schema,
            description_placeholders={
                "entity_name": name,
                "step_number": str(index + 1),
                "total_steps": str(len(steps)),
                "custom_description": form.description,
                **form.placeholders,
            },
            errors=errors,
        )

    def _get_configurable_entities(self) -> list[BaseGrentonEntity]:
        """Get all configurable entities from the integration."""
        config_entry = cast(GrentonConfigEntry, self.config_entry)
        runtime_data = getattr(config_entry, "runtime_data", None)
        if runtime_data is None:
            return []

        entities: list[BaseGrentonEntity] = [
            entity
            for device in runtime_data.devices
            for entity in device.entities
            if isinstance(entity, ConfigurableEntity) and isinstance(entity, BaseGrentonEntity)
        ]
        entities.extend(
            entity for entity in getattr(runtime_data, "clu_entities", ())
            if isinstance(entity, ConfigurableEntity) and isinstance(entity, BaseGrentonEntity)
        )
        return entities

    async def async_step_clu_variables(self, user_input=None):
        """Pick an existing variable on the selected CLU."""
        variables = variable_definitions(self.config_entry, self._clu_id)
        if not variables:
            return self.async_abort(reason="no_clu_variables")
        errors = {}
        if user_input is not None:
            variable_id = user_input.get("variable_id")
            if variable_id not in variables:
                errors["variable_id"] = "invalid_configuration"
            else:
                self._variable_id = variable_id
                self._variable_current = variables[variable_id]
                self.entity_config = {}
                self.current_step_index = 0
                return await self.async_step_configure_clu_variable()
        return self.async_show_form(
            step_id="clu_variables",
            last_step=False,
            description_placeholders={"clu_name": self._configured_clus()[self._clu_id]},
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required("variable_id"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                {
                                    "value": key,
                                    "label": (
                                        config["label"] if config["label"] == config["variable_name"]
                                        else f"{config['label']} ({config['variable_name']})"
                                    ),
                                }
                                for key, config in variables.items()
                            ],
                            sort=True,
                        )
                    )
                }
            ),
        )

    async def async_step_configure_clu_variable(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        variable_id = self._variable_id
        if variable_id is None:
            return await self.async_step_configure_entity(user_input)

        current = self._variable_current

        async def apply(draft: dict[str, Any]) -> dict[str, Any]:
            return variable_options(
                self.config_entry.options,
                self._clu_id,
                variable_id,
                normalize_variable({**draft, "variable_name": current["variable_name"]}),
            )

        return await self._async_edit_configuration(
            CluVariableConfigurationSchema().steps,
            current,
            current.get("label") or self._configured_clus()[self._clu_id],
            apply,
            True,
            user_input,
            {},
        )

    # Form IDs are used by Home Assistant's flow dispatcher and translations.
    async_step_configure_sensor_class = async_step_configure_clu_variable
    async_step_configure_sensor_unit = async_step_configure_clu_variable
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
