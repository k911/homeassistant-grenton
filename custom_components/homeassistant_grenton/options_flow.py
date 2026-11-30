"""Options flow for Grenton integration."""

from typing import Any
from uuid import uuid4

import voluptuous as vol
from homeassistant.config_entries import ConfigFlowResult, OptionsFlowWithReload
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import selector

from .clu_settings import (
    CONF_REGISTRATION_INTERVAL,
    CONF_SUBSCRIPTION_ID,
    MAX_REGISTRATION_INTERVAL,
    MAX_SUBSCRIPTION_ID,
    MIN_SUBSCRIPTION_ID,
    MIN_REGISTRATION_INTERVAL,
    registration_interval,
    subscription_id,
    validate_subscription_id,
    validate_registration_interval,
)
from .domain.device_types import CLU_Z_WAVE, clu_device_type
from .domain.entities.clu_variables import (
    CluVariableConfigurationSchema,
    normalize_variable,
    variable_definitions,
    variable_options,
)
from .entity_picker import GrentonEntitySelector
from .firmware_inventory import firmware_check_index
from .firmware_schedule import (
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
from .roller_shutter_options import RollerShutterOptionsMixin
from .read_policy import (
    CONF_CLU_READ_SETTINGS,
    CONF_SLOW_READ_INTERVAL,
    MAX_SLOW_READ_INTERVAL,
    MIN_SLOW_READ_INTERVAL,
    slow_read_interval,
    validate_slow_read_interval,
)


class GrentonOptionsFlow(RollerShutterOptionsMixin, OptionsFlowWithReload):
    """Handle options flow for Grenton integration."""

    automatic_reload = False

    # Persist the selected entity unique_id for stable lookup
    selected_entity_uid: str | None = None
    # Accumulated config across steps
    entity_config: dict[str, Any] | None = None
    # Current step index
    current_step_index: int = 0

    # Dynamically redirect any unknown async_step_* methods to the generic handler
    def __getattr__(self, name: str):
        if name.startswith("async_step_"):

            async def _redirect(
                user_input: dict[str, Any] | None = None,
            ) -> ConfigFlowResult:
                return await self.async_step_configure_entity(user_input)

            return _redirect
        raise AttributeError(name)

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
        fields = {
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
                from .domain.entities.roller_shutter_v3 import GrentonEntityRollerShutterV3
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
        """Configure entity - generic step handler."""
        from .domain.entities.base import BaseGrentonEntity
        from .domain.entities.configurable import ConfigurableEntity

        entities = self._get_configurable_entities()
        # Look up by stable unique_id captured during selection
        entity: BaseGrentonEntity | None = next(
            (e for e in entities if e.unique_id == self.selected_entity_uid),
            None,
        )

        if not entity or not isinstance(entity, ConfigurableEntity):
            return self.async_abort(reason="entity_not_found")

        current_config: dict[str, Any] = getattr(entity, "_config", {})
        errors: dict[str, str] = {}

        # Initialize accumulated config if not exists
        if self.entity_config is None:
            self.entity_config = {}
            self.current_step_index = 0
            try:
                await entity.async_prepare_configuration()
            except HomeAssistantError:
                errors["base"] = "cannot_read_configuration"

        # Get schema instance
        schema_instance = entity._get_schema_instance()  # type: ignore[reportPrivateUsage]
        if not schema_instance:
            return self.async_abort(reason="entity_not_configurable")

        # Get steps list (with explicit step_id defined per configurable)
        steps = getattr(schema_instance, "steps", [])
        if not steps:
            return self.async_abort(reason="entity_not_configurable")

        if user_input is not None:
            result = steps[self.current_step_index].builder(
                current_config,
                self.entity_config,
            )
            try:
                validated = result.schema(user_input)
                if result.validator is not None:
                    validated = result.validator(validated)
            except vol.Invalid as err:
                field = str(err.path[0]) if err.path else "base"
                errors[field] = "invalid_configuration"
                # Keep entered values visible while the user fixes the error.
                current_config = {**current_config, **user_input}
            else:
                self.entity_config.update(validated)
                self.current_step_index += 1

        # Check if we're done with all steps
        if self.current_step_index >= len(steps):
            self.automatic_reload = getattr(entity, "reload_after_configuration", False)
            try:
                options = await entity.apply_configuration(self.entity_config)
            except HomeAssistantError:
                # Keep the popup and draft open when a device write fails.
                errors["base"] = "cannot_apply_configuration"
                self.current_step_index = len(steps) - 1
                if len(steps) == 1:
                    self.entity_config = {}
                current_config = {**current_config, **(user_input or {})}
            else:
                self.entity_config = None
                self.current_step_index = 0
                return self.async_create_entry(title="", data=options)

        # Build schema for current step
        step_def = steps[self.current_step_index]
        result = step_def.builder(current_config, self.entity_config)
        # If the schema signals completion, apply and finish
        if getattr(result, "complete", False):
            self.automatic_reload = getattr(entity, "reload_after_configuration", False)
            options = await entity.apply_configuration(self.entity_config)
            self.entity_config = None
            self.current_step_index = 0
            return self.async_create_entry(title="", data=options)
        # Prefer schema-provided step_id override, else the definition's step_id
        step_id = result.step_id or step_def.step_id

        # Extract schema, description, and placeholders from StepResult
        schema = result.schema
        custom_description = result.description
        schema_placeholders = result.placeholders

        # Merge flow-level and schema-specific placeholders
        placeholders: dict[str, Any] = {
            "entity_name": entity.name or entity.label,
            "step_number": str(self.current_step_index + 1),
            "total_steps": str(len(steps)),
            "custom_description": custom_description,
            **schema_placeholders,  # Schema-specific placeholders override defaults
        }

        return self.async_show_form(
            step_id=step_id,
            last_step=self.current_step_index == len(steps) - 1,
            data_schema=schema,
            description_placeholders=placeholders,
            errors=errors,
        )

    def _get_configurable_entities(self) -> list[Any]:
        """Get all configurable entities from the integration."""
        from .domain.entities.configurable import ConfigurableEntity
        from .integration_config import GrentonConfigEntry

        config_entry: GrentonConfigEntry = self.config_entry  # type: ignore
        runtime_data = getattr(config_entry, "runtime_data", None)
        if runtime_data is None:
            return []

        entities: list[Any] = []
        for device in runtime_data.devices:
            for entity in device.entities:
                if isinstance(entity, ConfigurableEntity):
                    entities.append(entity)

        for entity in getattr(runtime_data, "clu_entities", []):
            if isinstance(entity, ConfigurableEntity):
                entities.append(entity)
        return entities

    async def async_step_clu_variables(self, user_input=None):
        """Manage custom variables on the selected CLU."""
        variables = variable_definitions(self.config_entry.options, self._clu_id)
        if user_input is not None:
            operation = user_input.get("operation")
            if operation == "add":
                self._variable_id = uuid4().hex
                self._variable_current = {}
                self.entity_config = {}
                self.current_step_index = 0
                return await self.async_step_configure_clu_variable()
            if operation in ("edit", "remove") and variables:
                self._variable_operation = operation
                return await self.async_step_clu_variable_select()
        return self.async_show_form(
            step_id="clu_variables",
            last_step=False,
            description_placeholders={
                "clu_name": self._configured_clus()[self._clu_id]
            },
            data_schema=vol.Schema(
                {
                    vol.Required("operation"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=["add", *(["edit", "remove"] if variables else [])],
                            translation_key="clu_variable_operations",
                        )
                    )
                }
            ),
        )

    async def async_step_clu_variable_select(self, user_input=None):
        variables = variable_definitions(self.config_entry.options, self._clu_id)
        errors = {}
        if user_input is not None:
            variable_id = user_input.get("variable_id")
            if variable_id not in variables:
                errors["variable_id"] = "invalid_configuration"
            elif self._variable_operation == "remove":
                self.automatic_reload = True
                return self.async_create_entry(
                    title="",
                    data=variable_options(
                        self.config_entry.options, self._clu_id, variable_id, None
                    ),
                )
            else:
                self._variable_id = variable_id
                self._variable_current = variables[variable_id]
                self.entity_config = {}
                self.current_step_index = 0
                return await self.async_step_configure_clu_variable()
        return self.async_show_form(
            step_id="clu_variable_remove"
            if self._variable_operation == "remove"
            else "clu_variable_select",
            last_step=self._variable_operation == "remove",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required("variable_id"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                {
                                    "value": key,
                                    "label": f"{config['label']} ({config['variable_name']})",
                                }
                                for key, config in variables.items()
                            ]
                        )
                    )
                }
            ),
        )

    async def async_step_configure_clu_variable(self, user_input=None):
        # A normal entity selection uses the generic configurable-entity handler.
        if not hasattr(self, "_variable_id"):
            return await self.async_step_configure_entity(user_input)
        schema = CluVariableConfigurationSchema(
            variables=variable_definitions(self.config_entry.options, self._clu_id),
            variable_id=self._variable_id,
        )
        steps = schema.steps
        current = self._variable_current
        errors = {}
        if user_input is not None:
            result = steps[self.current_step_index].builder(current, self.entity_config)
            try:
                validated = result.schema(user_input)
                if result.validator:
                    validated = result.validator(validated)
            except vol.Invalid as error:
                errors[str(error.path[0]) if error.path else "base"] = (
                    "invalid_configuration"
                )
                current = {**current, **user_input}
            else:
                self.entity_config.update(validated)
                self.current_step_index += 1
        if self.current_step_index < len(steps):
            step = steps[self.current_step_index]
            result = step.builder(current, self.entity_config)
            if not result.complete:
                return self.async_show_form(
                    step_id=step.step_id,
                    last_step=self.current_step_index == len(steps) - 1,
                    data_schema=result.schema,
                    errors=errors,
                    description_placeholders={
                        "entity_name": current.get("label")
                        or self._configured_clus()[self._clu_id]
                    },
                )
        self.automatic_reload = True
        return self.async_create_entry(
            title="",
            data=variable_options(
                self.config_entry.options,
                self._clu_id,
                self._variable_id,
                normalize_variable(self.entity_config),
            ),
        )

    async def async_step_configure_sensor_class(self, user_input=None):
        if hasattr(self, "_variable_id"):
            return await self.async_step_configure_clu_variable(user_input)
        return await self.async_step_configure_entity(user_input)

    async def async_step_configure_value_v2_type(self, user_input=None):
        return await self.async_step_configure_entity(user_input)

    async def async_step_configure_sensor_unit(self, user_input=None):
        if hasattr(self, "_variable_id"):
            return await self.async_step_configure_clu_variable(user_input)
        return await self.async_step_configure_entity(user_input)

    async def async_step_clu_variable_remove(self, user_input=None):
        return await self.async_step_clu_variable_select(user_input)
