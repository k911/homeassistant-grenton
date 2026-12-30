"""Select physical modules during setup or from their config subentry."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import Any

import probatio as vol
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigSubentry,
    SubentryFlowResult,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.translation import async_get_translations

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
from .const import DOMAIN
from .discovery.inventory import async_refresh_device_inventory, cached_device_discovery
from .discovery.physical import CONF_PHYSICAL_MODULES, PhysicalDiscovery, module_name
from .discovery.variables import (
    CONF_CLU_VARIABLE_INVENTORY,
    merge_clu_variable_inventory,
)
from .domain.device_types import CLU_Z_WAVE, clu_device_type
from .domain.native_discovery import NativeModuleRecord
from .entities.clu.clu_variables import (
    CluVariableConfigurationSchema,
    normalize_variable,
    variable_definitions,
    variable_options,
)
from .entity_groups import GROUP_TITLES, PHYSICAL
from .entity_registry import async_remove_native_modules
from .firmware.inventory import CONF_CLU_INVENTORY, merge_clu_profiles
from .read_policy import (
    CONF_CLU_READ_SETTINGS,
    CONF_SLOW_READ_INTERVAL,
    MAX_SLOW_READ_INTERVAL,
    MIN_SLOW_READ_INTERVAL,
    slow_read_interval,
    validate_slow_read_interval,
)
from .subentry_flow import GrentonSettingsFlow

CONF_REMOVE_DESELECTED = "remove_deselected"
_LOGGER = logging.getLogger(__name__)


async def async_physical_title(hass: HomeAssistant) -> str:
    translations = await async_get_translations(hass, hass.config.language, "config_subentries", {DOMAIN})
    return translations.get(f"component.{DOMAIN}.config_subentries.{PHYSICAL}.title", GROUP_TITLES[PHYSICAL])


class PhysicalDeviceSelection:
    def __init__(
        self, result: PhysicalDiscovery, previous: dict[str, NativeModuleRecord] | None = None,
    ) -> None:
        self.result = result
        self.previous = previous or {}
        self.candidates = result.candidates(self.previous)

    def form(self, user_input: dict[str, Any] | None, *, allow_removal: bool = False) -> dict:
        fields: dict[vol.Optional, BooleanSelector | SelectSelector] = {}
        warning = self.result.warning
        if self.candidates and warning != "physical_catalog_unavailable":
            fields[vol.Optional(CONF_PHYSICAL_MODULES, default=[
                key for key in self.candidates
                if key in self.previous and self.previous[key].get("enabled", False)
            ])] = SelectSelector(SelectSelectorConfig(
                multiple=True, mode=SelectSelectorMode.LIST,
                options=[
                    SelectOptionDict(value=key, label=module_name(module))
                    for key, module in sorted(self.candidates.items(), key=lambda item: module_name(item[1]))
                ],
            ))
            if allow_removal:
                fields[vol.Optional(CONF_REMOVE_DESELECTED, default=True)] = BooleanSelector()
        if user_input is not None:
            warning = "physical_invalid_selection"
        return {"data_schema": vol.Schema(fields), "errors": {"base": warning} if warning else None}

    def validate(self, user_input: dict[str, Any]) -> dict[str, NativeModuleRecord]:
        if self.result.warning == "physical_catalog_unavailable":
            return self.previous
        selection = user_input.get(CONF_PHYSICAL_MODULES, [])
        remove_deselected = user_input.get(CONF_REMOVE_DESELECTED, False)
        if not isinstance(remove_deselected, bool) or not isinstance(selection, list) or not all(
            isinstance(key, str) and key in self.candidates for key in selection
        ):
            raise ValueError("Invalid physical device selection")
        selected = set(selection)
        return {
            key: {**module, "enabled": key in selected}
            for key, module in self.candidates.items()
            if key in selected or (not remove_deselected and key in self.previous)
        }


class GrentonPhysicalDevicesFlow(GrentonSettingsFlow):
    """Discover devices and configure their controllers."""

    _discovery_task: asyncio.Task[PhysicalDiscovery] | None = None
    _selection: PhysicalDeviceSelection | None = None
    _selection_subentry_id: str | None = None
    _variable_id: str | None = None

    def _physical_subentry(self, entry: ConfigEntry) -> ConfigSubentry | None:
        if self.source == SOURCE_RECONFIGURE:
            return entry.subentries.get(self.context["subentry_id"])
        return next((saved for saved in entry.subentries.values() if saved.subentry_type == PHYSICAL), None)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        return await self.async_step_manage()

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        return await self.async_step_manage()

    async def async_step_manage(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        menu = ["configure_devices", "discover_devices"]
        if self._configured_clus():
            menu.append("clu_read_settings")
        return self.async_show_menu(step_id="manage", menu_options=menu)

    async def async_step_configure_devices(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        return await self.async_step_select_devices()

    async def async_step_discover_devices(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        # Give Home Assistant a progress transition even if the refresh finishes eagerly.
        if self._discovery_task is not None and self._discovery_task.done():
            return self.async_show_progress_done(next_step_id="select_devices")
        if self._discovery_task is None:
            entry = self.config_entry
            subentry = self._physical_subentry(entry)
            if self.source == SOURCE_RECONFIGURE and subentry is None:
                return self.async_abort(reason="physical_selection_changed")
            previous = subentry.data.get(CONF_PHYSICAL_MODULES, {}) if subentry else {}
            self._discovery_task = self.hass.async_create_task(
                async_refresh_device_inventory(self.hass, entry, previous),
                "Discover Grenton physical devices",
            )
        return self.async_show_progress(
            step_id="discover_devices", progress_action="discover_devices", progress_task=self._discovery_task,
        )

    async def async_step_select_devices(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        entry = self.config_entry
        subentry = self._physical_subentry(entry)
        if self.source == SOURCE_RECONFIGURE and subentry is None:
            return self.async_abort(reason="physical_selection_changed")
        previous = subentry.data.get(CONF_PHYSICAL_MODULES, {}) if subentry else {}
        subentry_id = subentry.subentry_id if subentry else None
        if self._selection is None:
            if self._discovery_task is None:
                discovery = cached_device_discovery(entry)
                if discovery.warning == "physical_catalog_unavailable":
                    discovery = replace(discovery, warning="physical_cached_catalog_unavailable")
            else:
                try:
                    discovery = self._discovery_task.result()
                except asyncio.CancelledError:
                    return self.async_abort(reason="physical_discovery_failed")
                except Exception:
                    _LOGGER.exception("Could not discover Grenton physical devices")
                    return self.async_abort(reason="physical_discovery_failed")
            self._selection = PhysicalDeviceSelection(discovery, previous)
            self._selection_subentry_id = subentry_id
        discovery = self._selection.result
        if self._discovery_task is None:
            if not self._selection.candidates:
                if discovery.in_progress:
                    return self.async_abort(reason="physical_discovery_in_progress")
                if discovery.warning == "physical_cached_catalog_unavailable":
                    return self.async_abort(reason="physical_discovery_skipped")
                if discovery.warning == "physical_controller_unavailable":
                    return self.async_abort(reason="physical_discovery_failed")
                if discovery.complete_buses:
                    return self.async_abort(reason="physical_no_devices_found")
                return self.async_abort(reason="physical_no_cached_devices")
        elif not self._selection.candidates or discovery.warning == "physical_catalog_unavailable":
            return await self.async_step_discovery_summary(user_input)
        if user_input is not None:
            if subentry_id != self._selection_subentry_id or previous != self._selection.previous:
                return self.async_abort(reason="physical_selection_changed")
            try:
                modules = self._selection.validate(user_input)
            except ValueError:
                pass
            else:
                if subentry is None:
                    title = await async_physical_title(self.hass)
                    if self._physical_subentry(entry) is not None:
                        return self.async_abort(reason="physical_selection_changed")
                if self._discovery_task is None:
                    modules = {
                        **{
                            key: module for key, module in self._selection.previous.items()
                            if key not in self._selection.candidates
                        },
                        **modules,
                    }
                    entry_updates = {}
                else:
                    entry_updates = self._discovered_entry_updates(entry, discovery)
                    if entry_updates:
                        self.hass.config_entries.async_update_entry(
                            entry, data={**entry.data, **entry_updates},
                        )
                if subentry is None:
                    return self.async_create_entry(
                        title=title, unique_id=PHYSICAL,
                        data={CONF_PHYSICAL_MODULES: modules},
                    )
                previous_data = subentry.data
                result = self.async_update_and_abort(
                    entry, subentry, data_updates={CONF_PHYSICAL_MODULES: modules},
                )
                if user_input.get(CONF_REMOVE_DESELECTED):
                    async_remove_native_modules(
                        self.hass, entry.entry_id, subentry.subentry_id,
                        self._selection.candidates.keys() - modules.keys(),
                    )
                if entry_updates or subentry.data != previous_data:
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return result
        return self.async_show_form(
            step_id="select_devices",
            **self._selection.form(user_input, allow_removal=subentry is not None),
        )

    def _discovered_entry_updates(self, entry: ConfigEntry, discovery: PhysicalDiscovery) -> dict[str, Any]:
        interface = entry.data["interface"]
        previous_variables = entry.data.get(CONF_CLU_VARIABLE_INVENTORY, {})
        variables = merge_clu_variable_inventory(interface, previous_variables, discovery.variables)
        previous_profiles = entry.data.get(CONF_CLU_INVENTORY, {})
        profiles = merge_clu_profiles(
            {clu["id"]: str(clu["serialNumber"]) for clu in interface.get("clus", [])},
            previous_profiles, discovery.profiles,
        )
        updates: dict[str, Any] = {}
        if variables != previous_variables:
            updates[CONF_CLU_VARIABLE_INVENTORY] = variables
        if profiles != previous_profiles:
            updates[CONF_CLU_INVENTORY] = profiles
        return updates

    async def async_step_discovery_summary(
        self, user_input: dict[str, Any] | None = None,
    ) -> SubentryFlowResult:
        assert self._selection is not None
        entry = self.config_entry
        discovery = self._selection.result
        entry_updates = self._discovered_entry_updates(entry, discovery)
        if not entry_updates:
            reason = {
                "physical_catalog_unavailable": "physical_discovery_skipped",
                "physical_controller_unavailable": "physical_discovery_failed",
            }.get(discovery.warning or "", "physical_no_devices_found")
            return self.async_abort(reason=reason)
        if user_input is not None:
            self.hass.config_entries.async_update_entry(entry, data={**entry.data, **entry_updates})
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
            return self.async_abort(reason="physical_discovery_information_saved")
        return self.async_show_form(
            step_id="discovery_summary",
            data_schema=vol.Schema({}),
            errors={"base": discovery.warning} if discovery.warning else None,
            last_step=True,
        )

    def _configured_clus(self) -> dict[str, str]:
        """Allow CLU configuration even while the integration is unloaded."""
        return {
            clu["id"]: clu.get("name", clu["id"])
            for clu in self.config_entry.data.get("interface", {}).get("clus", [])
        }

    async def async_step_clu_read_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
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
                    vol.Required("clu_id"): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=clu_id, label=f"{name} ({clu_id})")
                                for clu_id, name in clus.items()
                            ]
                        )
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_clu_configuration(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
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

    async def async_step_clu_read_interval(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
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
                    options = dict(self.config_entry.options)
                    settings = dict(options.get(CONF_CLU_READ_SETTINGS, {}))
                    settings[self._clu_id] = {
                        **settings.get(self._clu_id, {}),
                        CONF_SLOW_READ_INTERVAL: interval,
                        CONF_SUBSCRIPTION_ID: selected_subscription_id,
                    }
                    if zwave:
                        settings[self._clu_id][CONF_REGISTRATION_INTERVAL] = renewal
                    options[CONF_CLU_READ_SETTINGS] = settings
                    return self._save_options(options)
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
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_SLOW_READ_INTERVAL,
                            max=MAX_SLOW_READ_INTERVAL,
                            step=1,
                            mode=NumberSelectorMode.BOX,
                            unit_of_measurement="s",
                        )
                    ),
                    vol.Required(
                        CONF_SUBSCRIPTION_ID, default=selected_subscription_id
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_SUBSCRIPTION_ID,
                            max=MAX_SUBSCRIPTION_ID,
                            step=1,
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                    **({
                        vol.Required(
                            CONF_REGISTRATION_INTERVAL, default=renewal
                        ): NumberSelector(
                            NumberSelectorConfig(
                                min=MIN_REGISTRATION_INTERVAL,
                                max=MAX_REGISTRATION_INTERVAL,
                                step=1,
                                mode=NumberSelectorMode.BOX,
                                unit_of_measurement="s",
                            )
                        ),
                    } if zwave else {}),
                }
            ),
        )

    async def async_step_clu_variables(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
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
                    vol.Required("variable_id"): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(
                                    value=key,
                                    label=(
                                        config["label"] if config["label"] == config["variable_name"]
                                        else f"{config['label']} ({config['variable_name']})"
                                    ),
                                )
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
    ) -> SubentryFlowResult:
        variable_id = self._variable_id
        if variable_id is None:
            return self.async_abort(reason="no_clu_variables")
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

    # Variable forms share the widget value schema's step names.
    async_step_configure_sensor_class = async_step_configure_clu_variable
    async_step_configure_sensor_unit = async_step_configure_clu_variable
