"""Select physical modules during setup or from their config subentry."""

from __future__ import annotations

import asyncio
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigSubentry,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.translation import async_get_translations

from .const import DOMAIN
from .discovery.physical import (
    CONF_PHYSICAL_MODULES,
    PhysicalDiscovery,
    async_discover_physical_devices,
    module_name,
)
from .discovery.variables import (
    CONF_CLU_VARIABLE_INVENTORY,
    merge_clu_variable_inventory,
)
from .domain.native_discovery import NativeModuleRecord
from .entity_groups import GROUP_TITLES, PHYSICAL
from .entity_registry import async_remove_native_modules
from .firmware.inventory import CONF_CLU_INVENTORY, merge_clu_profiles

CONF_REMOVE_DESELECTED = "remove_deselected"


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
                fields[vol.Optional(CONF_REMOVE_DESELECTED, default=False)] = BooleanSelector()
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


class GrentonPhysicalDevicesFlow(ConfigSubentryFlow):
    """Refresh module inventory and select devices without the Object Manager PIN."""

    _discovery_task: asyncio.Task[PhysicalDiscovery] | None = None
    _selection: PhysicalDeviceSelection | None = None

    def _physical_subentry(self, entry: ConfigEntry) -> ConfigSubentry | None:
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_subentry()
        return next((saved for saved in entry.subentries.values() if saved.subentry_type == PHYSICAL), None)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        return await self.async_step_manage()

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        return await self.async_step_manage()

    async def async_step_manage(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        return self.async_show_menu(step_id="manage", menu_options=["discover_devices"])

    async def async_step_discover_devices(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if self._discovery_task is None:
            entry = self._get_entry()
            subentry = self._physical_subentry(entry)
            previous = subentry.data.get(CONF_PHYSICAL_MODULES, {}) if subentry else {}
            self._discovery_task = self.hass.async_create_task(
                async_discover_physical_devices(self.hass, entry.data["interface"], previous),
                "Discover Grenton physical devices",
            )
        if not self._discovery_task.done():
            return self.async_show_progress(
                step_id="discover_devices", progress_action="discover_devices", progress_task=self._discovery_task,
            )
        return self.async_show_progress_done(next_step_id="select_devices")

    async def async_step_select_devices(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        entry = self._get_entry()
        subentry = self._physical_subentry(entry)
        if self._selection is None:
            assert self._discovery_task is not None
            previous = subentry.data.get(CONF_PHYSICAL_MODULES, {}) if subentry else {}
            self._selection = PhysicalDeviceSelection(self._discovery_task.result(), previous)
        if user_input is not None:
            try:
                modules = self._selection.validate(user_input)
            except ValueError:
                pass
            else:
                interface = entry.data["interface"]
                previous_variables = entry.data.get(CONF_CLU_VARIABLE_INVENTORY, {})
                variables = merge_clu_variable_inventory(
                    interface, previous_variables, self._selection.result.variables,
                )
                previous_profiles = entry.data.get(CONF_CLU_INVENTORY, {})
                profiles = merge_clu_profiles(
                    {clu["id"]: str(clu["serialNumber"]) for clu in interface.get("clus", [])},
                    previous_profiles, self._selection.result.profiles,
                )
                entry_updates: dict[str, Any] = {}
                if variables != previous_variables:
                    entry_updates[CONF_CLU_VARIABLE_INVENTORY] = variables
                if profiles != previous_profiles:
                    entry_updates[CONF_CLU_INVENTORY] = profiles
                if entry_updates:
                    self.hass.config_entries.async_update_entry(
                        entry, data={**entry.data, **entry_updates},
                    )
                if self._selection.result.warning == "physical_catalog_unavailable":
                    if entry_updates:
                        self.hass.config_entries.async_schedule_reload(entry.entry_id)
                    return self.async_abort(reason="physical_discovery_skipped")
                if subentry is None:
                    return self.async_create_entry(
                        title=await async_physical_title(self.hass), unique_id=PHYSICAL,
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
