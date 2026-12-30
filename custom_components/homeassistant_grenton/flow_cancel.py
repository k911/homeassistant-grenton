"""Show a cancel action alongside the fields of native Grenton forms."""

from collections.abc import Mapping
from typing import Any, Never, override

import probatio as vol
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowContext, FlowHandler, FlowResult
from homeassistant.helpers import selector

from .shutter_measurement import ShutterMeasurementSelector


@selector.SELECTORS.register("grenton_flow_cancel")
class GrentonFlowCancelSelector(selector.Selector[dict[str, Any]]):
    """Render a client-side action without adding a setting to the flow."""

    selector_type = "grenton_flow_cancel"
    CONFIG_SCHEMA = vol.Schema({})

    def __call__(self, value: Any) -> Never:
        raise vol.Invalid("Cancel is a form action")


class GrentonFormCancel[
    ContextT: FlowContext, ResultT: FlowResult[Any, Any], HandlerT = str
](FlowHandler[ContextT, ResultT, HandlerT]):
    """Add Cancel to editable forms that do not handle cancellation themselves."""

    @callback
    @override
    def async_show_form(
        self,
        *,
        step_id: str | None = None,
        data_schema: vol.Schema | None = None,
        errors: dict[str, str] | None = None,
        description_placeholders: Mapping[str, str] | None = None,
        last_step: bool | None = None,
        preview: str | None = None,
    ) -> ResultT:
        if (
            data_schema is not None
            and isinstance(data_schema.schema, dict)
            and data_schema.schema
            and not any(
                isinstance(field, ShutterMeasurementSelector)
                for field in data_schema.schema.values()
            )
        ):
            data_schema = data_schema.extend({
                vol.Optional("grenton_cancel"): GrentonFlowCancelSelector({})
            })
        return super().async_show_form(
            step_id=step_id,
            data_schema=data_schema,
            errors=errors,
            description_placeholders=description_placeholders,
            last_step=last_step,
            preview=preview,
        )
