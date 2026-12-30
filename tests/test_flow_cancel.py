"""Cancel is a client action, separate from native form validation."""

import asyncio
from unittest.mock import patch

import probatio as vol
import pytest
from homeassistant.helpers import config_validation as cv

from custom_components.homeassistant_grenton.config_flow import GrentonConfigFlow
from custom_components.homeassistant_grenton.options_flow import GrentonOptionsFlow
from custom_components.homeassistant_grenton.shutter_measurement import (
    ShutterMeasurementSelector,
)
from custom_components.homeassistant_grenton.subentry_flow import GrentonSettingsFlow


@pytest.mark.parametrize("flow_class", [GrentonConfigFlow, GrentonOptionsFlow, GrentonSettingsFlow])
def test_native_form_has_cancel_without_a_data_value(flow_class):
    original_schema = vol.Schema(
        {vol.Required("name"): str}, required=True, extra=vol.ALLOW_EXTRA
    )
    result = flow_class().async_show_form(
        step_id="edit", data_schema=original_schema, last_step=True
    )
    schema = result["data_schema"]
    fields = vol.to_field_list(schema, custom_serializer=cv.custom_serializer)
    assert fields[-1] == {
        "selector": {"grenton_flow_cancel": {}},
        "name": "grenton_cancel",
        "required": False,
        "optional": True,
    }
    assert result["last_step"] is True
    assert "grenton_cancel" not in original_schema.schema
    data = {"name": "Hall", "extra": True}
    assert schema(data) == data
    with pytest.raises(vol.Invalid):
        schema({**data, "grenton_cancel": True})


def test_cancel_is_omitted_from_close_and_measurement_forms():
    flow = GrentonSettingsFlow()
    close_schema = vol.Schema({})
    measurement_schema = vol.Schema({
        vol.Required("measurement", default="finish"): ShutterMeasurementSelector({
            "flow_id": "test-flow", "direction": "up", "elapsed_ms": 0,
        }),
    })
    assert flow.async_show_form(step_id="close", data_schema=close_schema)[
        "data_schema"
    ] is close_schema
    assert flow.async_show_form(step_id="measure", data_schema=measurement_schema)[
        "data_schema"
    ] is measurement_schema
    assert measurement_schema({"measurement": "cancel"}) == {"measurement": "cancel"}


def test_first_configuration_announces_cancel_resource():
    flow = GrentonConfigFlow()

    with patch(
        "custom_components.homeassistant_grenton.config_flow.async_register_scene_editor"
    ) as register:
        result = asyncio.run(flow.async_step_user())
    register.assert_awaited_once_with(flow.hass, notify_clients=True)
    assert "grenton_cancel" in result["data_schema"].schema
