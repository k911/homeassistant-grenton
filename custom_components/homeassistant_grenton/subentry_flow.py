"""Shared configuration forms and option persistence for Grenton subentries."""

from collections.abc import Awaitable, Callable
from typing import Any, cast

import probatio as vol
from homeassistant.config_entries import (
    ConfigSubentryFlow,
    SubentryFlowContext,
    SubentryFlowResult,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN
from homeassistant.exceptions import HomeAssistantError

from .entities.configurable import StepDefinition
from .flow_cancel import GrentonFormCancel
from .integration_config import GrentonConfigEntry


class GrentonSettingsFlow(
    GrentonFormCancel[SubentryFlowContext, SubentryFlowResult, tuple[str, str]], ConfigSubentryFlow
):
    """Edit the parent entry's saved settings through a subentry."""

    entity_config: dict[str, Any] | None = None
    current_step_index: int = 0

    @property
    def config_entry(self) -> GrentonConfigEntry:
        return cast(GrentonConfigEntry, self._get_entry())

    def _save_options(
        self, options: dict[str, Any], *, reload: bool = False
    ) -> SubentryFlowResult:
        entry = self.config_entry
        if self.hass.config_entries.async_update_entry(entry, options=options) and reload:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(
            reason="reconfigure_successful", translation_domain=HOMEASSISTANT_DOMAIN,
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
    ) -> SubentryFlowResult:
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
                self.entity_config = None
                self.current_step_index = 0
                return self._save_options(options, reload=reload)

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
