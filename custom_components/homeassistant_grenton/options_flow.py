"""Grenton integration settings."""

import asyncio
import logging
from typing import Any, cast

import probatio as vol
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers import selector

from .domain.device_types import clu_device_type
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
from .integration_config import GrentonConfigEntry
from .rclu.config import zwave_names
from .rclu.flow import RcluOptionsFlow
from .update_check import async_check_updates

_LOGGER = logging.getLogger(__name__)


class GrentonOptionsFlow(RcluOptionsFlow):
    """Configure firmware checks and RCLU."""

    _update_check_task: asyncio.Task[dict[str, str]] | None = None

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        clus = self.config_entry.data.get("interface", {}).get("clus", [])
        if not clus:
            return self.async_abort(reason="no_firmware_checks")
        menu = ["check_updates_now"]
        if any(
            firmware_check_index(clu_device_type(str(clu.get("serialNumber", "")))) is not None
            for clu in clus
        ):
            menu.append("firmware_checks")
        if zwave_names(self.config_entry):
            menu.append("rclu")
        return self.async_show_menu(step_id="init", menu_options=menu)

    async def async_step_check_updates_now(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._update_check_task is None:
            entry = cast(GrentonConfigEntry, self.config_entry)
            runtime = getattr(entry, "runtime_data", None)
            if runtime is None:
                return self.async_abort(reason="update_check_unavailable")
            self._update_check_task = entry.async_create_background_task(
                self.hass, async_check_updates(self.hass, runtime), "Grenton manual update check",
            )
        if not self._update_check_task.done():
            return self.async_show_progress(
                step_id="check_updates_now",
                progress_action="check_updates_now",
                progress_task=self._update_check_task,
            )
        return self.async_show_progress_done(next_step_id="check_updates_summary")

    async def async_step_check_updates_summary(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=self.config_entry.options)
        assert self._update_check_task is not None
        if self._update_check_task.cancelled():
            return self.async_abort(reason="update_check_unavailable")
        try:
            summary = self._update_check_task.result()
        except Exception:
            _LOGGER.exception("Manual Grenton update check failed")
            return self.async_abort(reason="update_check_failed")
        return self.async_show_form(
            step_id="check_updates_summary",
            data_schema=vol.Schema({}),
            description_placeholders=summary,
            last_step=True,
        )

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
