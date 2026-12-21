"""Thermostat range edits and confirmed schedule synchronization."""

import asyncio
import json
import logging
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.number import NumberDeviceClass, NumberEntity
from homeassistant.components.number.const import DATA_COMPONENT as NUMBER_COMPONENT
from homeassistant.components.number.services import async_setup_services
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.entity_platform import EntityPlatform
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM
from test_clu_scripts import make_entry, make_hass
from test_thermostat_configuration import sections, thermostat
from test_thermostat_schedule import constant_week
from test_thermostat_schedule_sensor import make_sensor
from test_thermostat_v2 import payloads

from custom_components.homeassistant_grenton.domain.thermostat_schedule import (
    decode_schedule,
)
from custom_components.homeassistant_grenton.entities.widgets.thermostat_configuration import (
    GrentonThermostatSelector,
)
from custom_components.homeassistant_grenton.entities.widgets.thermostat_limit_number import (
    GrentonThermostatLimitNumber,
)


def test_limits_are_reported_sensors_on_the_same_device_without_new_subscriptions():
    device, climate, _, coord, values = make_sensor(**{"10": 10, "11": 30})
    minimum, maximum = device.entities[2:4]
    numbers = [entity for entity in device.entities if isinstance(entity, NumberEntity)]
    assert [number.unique_id for number in numbers] == [
        "thermostat1_min_temperature_limit",
        "thermostat1_max_temperature_limit",
    ]
    assert all(number.device_info == climate.device_info for number in numbers)
    assert [sensor.unique_id for sensor in (minimum, maximum)] == [
        "thermostat1_min_temperature",
        "thermostat1_max_temperature",
    ]
    for sensor, expected in ((minimum, 10), (maximum, 30)):
        assert sensor.native_value == expected
        assert sensor.device_class == SensorDeviceClass.TEMPERATURE
        assert sensor.native_unit_of_measurement == "°C"
        assert sensor.state_class is None
        assert sensor.device_info == climate.device_info
        assert sensor.entity_category == EntityCategory.DIAGNOSTIC
        assert not sensor.entity_registry_enabled_default
    values["10"] = "12.5"
    assert minimum.native_value == 12.5
    for bad in (None, "", True, "nan", "inf", "bad"):
        values["11"] = bad
        assert maximum.native_value is None
    assert coord.register_component_state.call_count == 9
    coord.execute_action.assert_not_called()
    for language in ("en", "pl"):
        translations = json.loads(
            (
                Path(__file__).parents[1]
                / "custom_components/homeassistant_grenton/translations"
                / f"{language}.json"
            ).read_text()
        )
        assert translations["entity"]["sensor"][minimum.translation_key]["name"]
        assert translations["entity"]["sensor"][maximum.translation_key]["name"]


def test_number_changes_maximum_using_fresh_bounds_and_preserves_schedule():
    entity, coord = thermostat(imported=True, values={"8": 2, "7": 1})
    maximum = GrentonThermostatLimitNumber(entity, "maximum", minimum=False)
    read_value = coord.get_value_for_component.side_effect
    refresh = coord.async_refresh_clu_state.side_effect
    bounds_read = False

    def cached_until_refresh(source):
        if source.index == "10" and not bounds_read:
            return 25  # The wider range on the CLU still fits its schedule.
        return read_value(source)

    async def read_device(*args, **kwargs):
        nonlocal bounds_read
        bounds_read = True
        return await refresh(*args, **kwargs)

    coord.get_value_for_component.side_effect = cached_until_refresh
    coord.async_refresh_clu_state.side_effect = read_device
    asyncio.run(maximum.async_set_native_value(33))

    assert [call.args[0].index for call in coord.execute_action.await_args_list] == [
        "11",
        "9",
    ]
    assert maximum.native_value == 33
    assert entity.min_temp == 0
    assert entity.decoded_schedule.periods() == constant_week(20)
    assert entity.hvac_mode == "auto" and entity.control_direction_name == "cooling"
    assert coord.async_refresh_clu_state.await_count == 2

    coord.execute_action.reset_mock()
    with pytest.raises(ServiceValidationError):
        asyncio.run(maximum.async_set_native_value(19))
    coord.execute_action.assert_not_called()


@pytest.mark.parametrize(
    "units,unit,step,initial,submitted",
    [
        (METRIC_SYSTEM, "°C", 0.5, 10, 10.5),
        (US_CUSTOMARY_SYSTEM, "°F", 0.9, 50, 50.9),
    ],
)
def test_limit_numbers_use_home_assistant_units_and_set_value_service(
    tmp_path, units, unit, step, initial, submitted
):
    async def run():
        entry = make_entry()
        hass = await make_hass(tmp_path, [entry])
        hass.config.units = units
        entity, coord = thermostat(values={"10": 10, "12": 20})
        coord.config_entry = entry
        minimum = GrentonThermostatLimitNumber(
            entity, "thermostat1_min_temperature_limit", minimum=True
        )
        maximum = GrentonThermostatLimitNumber(
            entity, "thermostat1_max_temperature_limit", minimum=False
        )
        component = EntityComponent(logging.getLogger(__name__), "number", hass)
        hass.data[NUMBER_COMPONENT] = component
        platform = component._async_init_entity_platform("grenton", "grenton", None)
        platform.config_entry = entry
        registry = er.async_get(hass)
        registry.async_get_or_create(
            "number", "grenton", minimum.unique_id, config_entry=entry
        )
        async_setup_services(hass)
        await platform.async_add_entities([minimum, maximum])

        for number in (minimum, maximum):
            assert number.device_class == NumberDeviceClass.TEMPERATURE
            assert number.entity_category == EntityCategory.CONFIG
            assert not number.entity_registry_enabled_default
            assert number.registry_entry.device_id == minimum.registry_entry.device_id
        assert maximum.registry_entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(maximum.entity_id) is None
        state = hass.states.get(minimum.entity_id)
        assert float(state.state) == initial
        assert state.attributes["unit_of_measurement"] == unit
        assert state.attributes["step"] == pytest.approx(step)

        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": minimum.entity_id, "value": submitted},
            blocking=True,
        )
        minimum._handle_coordinator_update()
        assert payloads(coord) == ['THERMOSTAT1:set(10,"10.5")']
        assert minimum.native_value == 10.5
        state = hass.states.get(minimum.entity_id)
        assert float(state.state) == pytest.approx(submitted)
        assert entity.max_temp == 30
        assert entity.decoded_schedule.periods() == constant_week(20)

        await platform.async_reset()
        await hass.async_stop()

    asyncio.run(run())


def test_editor_limits_are_opt_in_and_validation_is_idempotent_with_new_bounds():
    entity, _ = thermostat()
    schema = entity._get_schema_instance()
    assert schema.settings["limits_available"]
    selector = GrentonThermostatSelector(schema.settings)
    draft = {
        "cooling_enabled": False,
        "edit_limits": True,
        "minimum": 10,
        "maximum": 33,
        "edit_schedule": True,
        "sections": sections(),
    }
    draft["sections"][0]["periods"][0]["temperature"] = 32
    assert selector(selector(draft)) == draft
    assert selector.configuration(draft)["limits"] == {"minimum": 10, "maximum": 33}
    draft["edit_limits"] = False
    from probatio import Invalid

    with pytest.raises(Invalid):
        selector(draft)  # 32 is outside the existing range.


@pytest.mark.parametrize(
    "minimum,maximum",
    [(20, 20), (30, 10), (-1, 30), (0, 0.5), (0, 30.1), (True, 30), (0, float("inf"))],
)
def test_invalid_limits_are_rejected_before_writes(minimum, maximum):
    entity, coord = thermostat()
    with pytest.raises(ServiceValidationError):
        asyncio.run(
            entity.apply_configuration(
                {
                    "cooling_enabled": False,
                    "limits": {"minimum": minimum, "maximum": maximum},
                }
            )
        )
    coord.execute_action.assert_not_called()


def test_changing_maximum_preserves_targets_and_reencodes_metadata_from_captures():
    entity, coord = thermostat(imported=True, values={"8": 2, "7": 1})
    options = asyncio.run(
        entity.apply_configuration(
            {"cooling_enabled": True, "limits": {"minimum": 10, "maximum": 33}}
        )
    )
    assert payloads(coord) == [
        'THERMOSTAT1:set(10,"10")',
        'THERMOSTAT1:set(11,"33")',
        f'THERMOSTAT1:set(9,"{"SN" * 672}+00:2$")',
    ]
    assert entity.decoded_schedule.periods() == constant_week(20)
    assert entity.hvac_mode == "auto"
    assert entity.control_direction_name == "cooling"
    assert options["entities"][entity.unique_id] == {
        "cooling_enabled": True,
        "schedule_polling_enabled": True,
    }
    assert entity.min_temp == 10 and entity.max_temp == 33
    assert coord.async_refresh_clu_state.await_count == 2


def test_minimum_only_does_not_rewrite_schedule():
    entity, coord = thermostat()
    asyncio.run(
        entity.apply_configuration(
            {"cooling_enabled": False, "limits": {"minimum": 10, "maximum": 30}}
        )
    )
    assert payloads(coord) == ['THERMOSTAT1:set(10,"10")']


@pytest.mark.parametrize(
    "limits,values",
    [
        ({"minimum": 21, "maximum": 30}, {}),
        ({"minimum": 0, "maximum": 19}, {}),
        ({"minimum": 10, "maximum": 30}, {"12": 5}),
    ],
)
def test_range_change_cannot_silently_clamp_saved_schedule_or_manual_target(
    limits, values
):
    entity, coord = thermostat(values=values)
    with pytest.raises(ServiceValidationError):
        asyncio.run(
            entity.apply_configuration({"cooling_enabled": False, "limits": limits})
        )
    coord.execute_action.assert_not_called()


def test_new_schedule_and_disjoint_limits_use_safe_order_and_keep_cooling_auto():
    entity, coord = thermostat(imported=True, values={"8": 2, "7": 1})
    asyncio.run(
        entity.apply_configuration(
            {
                "cooling_enabled": True,
                "limits": {"minimum": 31, "maximum": 33},
                "schedule": constant_week(32),
            }
        )
    )
    assert [call.args[0].index for call in coord.execute_action.await_args_list] == [
        "11",
        "10",
        "9",
    ]
    assert set(entity.decoded_schedule.temperatures) == {32}
    assert entity.hvac_mode == "auto" and entity.control_direction_name == "cooling"


def test_timeout_during_partial_limit_save_reads_back_actual_device_values():
    entity, coord = thermostat()
    write = coord.execute_action.side_effect

    async def fail_second(action, **kwargs):
        if action.index == "11":
            raise HomeAssistantError("Request timeout")
        await write(action, **kwargs)

    coord.execute_action.side_effect = fail_second
    with pytest.raises(HomeAssistantError, match="timeout"):
        asyncio.run(
            entity.apply_configuration(
                {"cooling_enabled": False, "limits": {"minimum": 10, "maximum": 33}}
            )
        )
    assert entity.min_temp == 10 and entity.max_temp == 30
    assert [call.args[0].index for call in coord.execute_action.await_args_list] == [
        "10",
        "11",
    ]
    assert coord.async_refresh_clu_state.await_count == 2


@pytest.mark.parametrize(
    "mode,direction", [(0, 0), (0, 1), (2, 0), (2, 1), (1, 1), (3, 0)]
)
def test_schedule_save_preserves_all_operating_modes_and_directions(mode, direction):
    entity, coord = thermostat(imported=True, values={"8": mode, "7": direction})
    asyncio.run(entity.async_set_thermostat_schedule(constant_week(22)))
    assert [call.args[0].index for call in coord.execute_action.await_args_list] == [
        "9"
    ]
    assert (
        entity._number("mode") == mode
        and entity._number("controlDirection") == direction
    )
    assert set(entity.decoded_schedule.temperatures) == {22}


def test_schedule_write_checks_once_and_reports_a_delayed_controller_update():
    entity, coord = thermostat()
    refresh = coord.async_refresh_clu_state.side_effect
    attempts = 0

    async def delayed(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            return True  # Old values despite a successful reply.
        return await refresh(*args, **kwargs)

    coord.async_refresh_clu_state.side_effect = delayed
    with pytest.raises(HomeAssistantError, match="did not confirm"):
        asyncio.run(entity.async_set_thermostat_schedule(constant_week(23)))
    assert attempts == 2  # One preflight read, one verification read, no retries.
    assert set(entity.decoded_schedule.temperatures) == {20}


@pytest.mark.parametrize("fresh", [True, False])
def test_unconfirmed_schedule_is_an_error_even_if_a_write_was_acknowledged(
    fresh, caplog
):
    entity, coord = thermostat()
    coord.execute_action.side_effect = None  # ACK, but CLU does not apply it.
    coord.async_refresh_clu_state.side_effect = [True, fresh, fresh, fresh]
    with pytest.raises(HomeAssistantError, match="did not confirm"):
        asyncio.run(entity.async_set_thermostat_schedule(constant_week(23)))
    assert set(entity.decoded_schedule.temperatures) == {20}
    assert coord.execute_action.await_count == 1
    assert entity.label in caplog.text
    assert "scheduleData=clu1/THERMOSTAT1.9" in caplog.text
    assert "minTemperature=clu1/THERMOSTAT1.10" in caplog.text
    assert "maxTemperature=clu1/THERMOSTAT1.11" in caplog.text


def test_failed_initial_read_never_writes_using_stale_cached_schedule():
    entity, coord = thermostat()
    coord.async_refresh_clu_state = AsyncMock(return_value=False)
    with pytest.raises(HomeAssistantError, match="Could not read"):
        asyncio.run(entity.async_set_thermostat_schedule(constant_week(23)))
    coord.execute_action.assert_not_called()


def test_range_and_schedule_feedback_in_either_order_recovers_when_consistent():
    _, entity, schedule, _, values = make_sensor(**{"10": 0})
    values["11"] = 33
    assert entity.decoded_schedule is None
    assert "maximum" in entity.schedule_status
    assert schedule.native_value is None
    values["9"] = "SN" * 672 + "+00:2$"
    assert entity.schedule_status == "ready"
    assert schedule.native_value == "20°C all week"
    values.update({"11": 30, "9": "Y0" * 672 + "+00:30"})
    values["9"] = "SN" * 672 + "+00:2$"
    assert entity.decoded_schedule is None
    values["11"] = 33
    assert (
        decode_schedule(values["9"], 33).temperatures
        == entity.decoded_schedule.temperatures
    )


def test_thermostat_feedback_sensors_use_native_ha_states_and_device_names(tmp_path):
    async def run():
        entry = make_entry()
        hass = await make_hass(tmp_path, [entry])
        hass.config.units = US_CUSTOMARY_SYSTEM
        device, _, _, coord, values = make_sensor(**{"10": 10, "11": 30, "12": 22, "13": 0})
        minimum, maximum, target, activity = (
            entity for entity in device.entities[2:] if not isinstance(entity, NumberEntity)
        )
        coord.config_entry = entry
        platform = EntityPlatform(
            hass=hass,
            logger=logging.getLogger(__name__),
            domain="sensor",
            platform_name="grenton",
            platform=None,
            scan_interval=timedelta(seconds=30),
            entity_namespace=None,
        )
        platform.config_entry = entry
        translations = {
            f"component.grenton.entity.sensor.thermostat_{key}.name": name
            for key, name in (
                ("minimum", "Minimum temperature"),
                ("maximum", "Maximum temperature"),
                ("target_temperature", "Target temperature"),
                ("activity", "Activity"),
            )
        }
        platform.platform_data.platform_translations = translations
        platform.platform_data.object_id_platform_translations = translations
        platform.platform_data.default_language_platform_translations = translations
        registry = er.async_get(hass)
        for sensor in (minimum, maximum, target, activity):
            assert not sensor.entity_registry_enabled_default
            registry.async_get_or_create(
                "sensor", "grenton", sensor.unique_id, config_entry=entry
            )
        await platform.async_add_entities([minimum, maximum, target, activity])
        for sensor, value, name in (
            (minimum, 50, "Minimum temperature"),
            (maximum, 86, "Maximum temperature"),
            (target, 71.6, "Target temperature"),
        ):
            state = hass.states.get(sensor.entity_id)
            assert float(state.state) == value
            assert state.attributes["unit_of_measurement"] == "°F"
            assert state.attributes["friendly_name"] == f"Living room {name}"
        for limit in (minimum, maximum):
            assert "state_class" not in hass.states.get(limit.entity_id).attributes
            assert limit.registry_entry.entity_category == EntityCategory.DIAGNOSTIC
        assert target.registry_entry.entity_category is None
        assert activity.registry_entry.entity_category is None
        assert target.unique_id == "thermostat1_target_temperature"
        assert target.device_class == SensorDeviceClass.TEMPERATURE
        assert (
            hass.states.get(target.entity_id).attributes["state_class"]
            == SensorStateClass.MEASUREMENT
        )
        assert minimum.registry_entry.device_id == maximum.registry_entry.device_id
        assert target.registry_entry.device_id == minimum.registry_entry.device_id
        assert activity.registry_entry.device_id == minimum.registry_entry.device_id
        assert activity.unique_id == "thermostat1_activity"
        assert activity.device_class == SensorDeviceClass.ENUM
        assert set(activity.options) == {"heating", "cooling", "idle", "off"}
        assert {source.index for source in activity.read_sources} == {"6", "7", "13"}
        state = hass.states.get(activity.entity_id)
        assert state.state == "idle"
        assert state.attributes["friendly_name"] == "Living room Activity"
        assert "state_class" not in state.attributes

        values.update({"8": 0, "12": "20.5"})
        target._handle_coordinator_update()
        assert float(hass.states.get(target.entity_id).state) == pytest.approx(68.9)

        values["12"] = "nan"
        target._handle_coordinator_update()
        assert hass.states.get(target.entity_id).state == "unknown"

        for feedback, stale, expected in (
            ({"6": 0, "7": None, "13": None}, {"7", "13"}, "off"),
            ({"6": 1, "7": None, "13": 0}, {"7"}, "idle"),
            ({"6": 1, "7": 0, "13": 0.5}, set(), "heating"),
            ({"6": 1, "7": 1, "13": 25}, set(), "cooling"),
            ({"6": 1, "7": 1, "13": None}, set(), "unknown"),
            ({"6": 1, "7": 1, "13": None}, {"13"}, "unavailable"),
        ):
            values.update(feedback)
            coord.states_available.side_effect = lambda states, stale=stale: not any(
                state.index in stale for state in states
            )
            activity._handle_coordinator_update()
            assert hass.states.get(activity.entity_id).state == expected

        assert coord.register_component_state.call_count == 9
        coord.execute_action.assert_not_called()
        await platform.async_reset()
        await hass.async_stop()

    asyncio.run(run())
