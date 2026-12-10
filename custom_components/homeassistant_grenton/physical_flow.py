"""Select physical modules during setup or from their config subentry."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigSubentry, ConfigSubentryFlow, SubentryFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig, SelectSelectorMode
from homeassistant.helpers.translation import async_get_translations

from .const import DOMAIN
from .entity_groups import GROUP_TITLES, PHYSICAL
from .physical_discovery import (
    CONF_PHYSICAL_MODULES,
    PhysicalDiscovery,
    async_discover_physical_devices,
    module_name,
)


async def async_physical_title(hass: HomeAssistant) -> str:
    translations = await async_get_translations(hass, hass.config.language, "config_subentries", {DOMAIN})
    return translations.get(f"component.{DOMAIN}.config_subentries.{PHYSICAL}.title", GROUP_TITLES[PHYSICAL])


class PhysicalDeviceSelection:
    def __init__(self, result: PhysicalDiscovery, previous: dict[str, dict] | None = None) -> None:
        self.result = result
        self.previous = previous or {}
        self.candidates = result.candidates(self.previous)

    def form(self, user_input: dict[str, Any] | None) -> dict:
        fields = {}
        warning = self.result.warning
        if self.candidates and warning != "physical_catalog_unavailable":
            fields[vol.Optional(CONF_PHYSICAL_MODULES, default=[
                key for key in self.candidates if self.previous.get(key, {}).get("enabled", False)
            ])] = SelectSelector(SelectSelectorConfig(
                multiple=True, mode=SelectSelectorMode.DROPDOWN,
                options=[
                    {"value": key, "label": module_name(module)}
                    for key, module in sorted(self.candidates.items(), key=lambda item: module_name(item[1]))
                ],
            ))
        if user_input is not None:
            warning = "physical_invalid_selection"
        return {"data_schema": vol.Schema(fields), "errors": {"base": warning} if warning else None}

    def validate(self, user_input: dict[str, Any]) -> dict[str, dict]:
        if self.result.warning == "physical_catalog_unavailable":
            return self.previous
        selection = user_input.get(CONF_PHYSICAL_MODULES, [])
        if not isinstance(selection, list) or not all(
            isinstance(key, str) and key in self.candidates for key in selection
        ):
            raise ValueError("Invalid physical device selection")
        selected = set(selection)
        return {
            key: {**module, "enabled": key in selected}
            for key, module in self.candidates.items() if key in selected or key in self.previous
        }


class GrentonPhysicalDevicesFlow(ConfigSubentryFlow):
    """Refresh module inventory and select devices without the Object Manager PIN."""

    _selection: PhysicalDeviceSelection | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        existing = next((
            subentry for subentry in self._get_entry().subentries.values()
            if subentry.subentry_type == PHYSICAL
        ), None)
        return await self._async_select("user", existing, user_input)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        return await self._async_select("reconfigure", self._get_reconfigure_subentry(), user_input)

    async def _async_select(
        self, step_id: str, subentry: ConfigSubentry | None, user_input: dict[str, Any] | None,
    ) -> SubentryFlowResult:
        entry = self._get_entry()
        previous = subentry.data.get(CONF_PHYSICAL_MODULES, {}) if subentry else {}
        if (modules := await self._async_modules(user_input, previous)) is not None:
            assert self._selection is not None
            if self._selection.result.warning == "physical_catalog_unavailable":
                return self.async_abort(reason="physical_discovery_skipped")
            if subentry is None:
                return self.async_create_entry(
                    title=await async_physical_title(self.hass), unique_id=PHYSICAL,
                    data={CONF_PHYSICAL_MODULES: modules},
                )
            return self.async_update_reload_and_abort(
                entry, subentry, data_updates={CONF_PHYSICAL_MODULES: modules},
                reload_even_if_entry_is_unchanged=False,
            )
        assert self._selection is not None
        return self.async_show_form(step_id=step_id, **self._selection.form(user_input))

    async def _async_modules(
        self, user_input: dict[str, Any] | None, previous: dict[str, dict] | None = None,
    ) -> dict[str, dict] | None:
        if self._selection is None:
            result = await async_discover_physical_devices(self.hass, self._get_entry().data["interface"])
            self._selection = PhysicalDeviceSelection(result, previous)
        if user_input is not None:
            try:
                return self._selection.validate(user_input)
            except ValueError:
                pass
        return None
