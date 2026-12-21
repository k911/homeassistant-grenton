"""THERMOSTAT_V2 discovery, heating state and CLU action bindings."""

import asyncio
import logging
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import EntityPlatform
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM
from test_clu_scripts import make_entry, make_hass
from test_clu_state import register_platforms
from test_on_off_configuration import coordinator

from custom_components.homeassistant_grenton import PLATFORMS, climate
from custom_components.homeassistant_grenton.domain.api.clu_messages.action import (
    GrentonCluApiActionRequest,
)
from custom_components.homeassistant_grenton.dto.page import GrentonPageDto
from custom_components.homeassistant_grenton.dto.widgets.thermostat_v2 import (
    GrentonWidgetThermostatV2Dto,
)
from custom_components.homeassistant_grenton.entity_registry import async_cleanup_orphans
from custom_components.homeassistant_grenton.mappers.device_mapper import DeviceMapper
from custom_components.homeassistant_grenton.runtime import async_build_runtime


def widget(*, with_direction=False):
    """Public test fixture with the same indexes as the supplied widget."""
    bindings = {}
    for name, index in {
        "state": 6,
        "mode": 8,
        "currentTemperature": 14,
        "targetTemperature": 12,
        "minTemperature": 10,
        "maxTemperature": 11,
        "controlOutValue": 13,
        "scheduleData": 9,
    }.items():
        bindings[name] = {
            "cluId": "clu1",
            "objectName": "THERMOSTAT1",
            "index": str(index),
            "callType": "ATTRIBUTE",
        }
        if name not in ("currentTemperature", "controlOutValue"):
            action_name = f"set{name[0].upper()}{name[1:]}Action"
            bindings[action_name] = {
                **bindings[name],
                "value": "$value$",
                "event": "CLICK",
                "index": "3" if name == "targetTemperature" else str(index),
            }
    if with_direction:
        bindings["controlDirection"] = {**bindings["mode"], "index": "7"}
        bindings["setControlDirectionAction"] = {**bindings["setModeAction"], "index": "7"}
    return GrentonWidgetThermostatV2Dto(
        id="thermostat1", label="Living room", icon="temperature", object=bindings
    )


def thermostat(*, with_direction=False, **values):
    coord = coordinator()
    values = {"8": 0, **values}
    coord.get_value_for_component.side_effect = lambda state: values.get(state.index)
    pending = {}

    async def write(action, **kwargs):
        if action.index in ("9", "10", "11"):
            pending[action.index] = (
                action.value if action.index == "9" else float(action.value)
            )

    async def refresh(*args, **kwargs):
        values.update(pending)
        pending.clear()
        return True

    coord.execute_action.side_effect = write
    coord.async_refresh_clu_state = AsyncMock(side_effect=refresh)
    device = DeviceMapper.to_domain(widget(with_direction=with_direction), coord)
    return device.entities[0], coord


def payloads(coord):
    return [
        GrentonCluApiActionRequest.from_action(call.args[0]).payload
        for call in coord.execute_action.call_args_list
    ]


def test_page_discovers_thermostat_and_registers_all_heating_feedback():
    page = GrentonPageDto(
        name="Heating",
        icon="default",
        isFullscreenWidget=False,
        widgets=[widget().model_dump()],
    )
    coord = coordinator()
    device = DeviceMapper.to_domain(page.widgets[0], coord)
    entity = device.entities[0]
    assert isinstance(entity, ClimateEntity)
    assert entity.unique_id == "thermostat1_climate"
    assert entity.device_info.model == "THERMOSTAT_V2"
    assert entity.device_info.name == "Living room"
    assert entity.name is None
    assert {
        call.args[0].index for call in coord.register_component_state.call_args_list
    } == {
        "6",
        "8",
        "9",
        "10",
        "11",
        "12",
        "13",
        "14",
    }
    assert entity.hvac_modes == [HVACMode.OFF, HVACMode.HEAT, HVACMode.AUTO]
    assert not entity.supported_features & ClimateEntityFeature.PRESET_MODE
    assert entity.target_temperature_step == 0.5
    assert entity.native_temperature_unit == "°C"


@pytest.mark.parametrize(
    "state, output, mode, action",
    [
        (0, 1, HVACMode.OFF, HVACAction.OFF),
        ("0", "0", HVACMode.OFF, HVACAction.OFF),
        (1, 1, HVACMode.HEAT, HVACAction.HEATING),
        (1, 0.5, HVACMode.HEAT, HVACAction.HEATING),
        (1, "75", HVACMode.HEAT, HVACAction.HEATING),
        ("1", "0", HVACMode.HEAT, HVACAction.IDLE),
        (1, None, HVACMode.HEAT, None),
        (1, -1, HVACMode.HEAT, None),
        (1, "inf", HVACMode.HEAT, None),
        (None, 1, None, None),
        ("", "", None, None),
        (2, 1, None, None),
    ],
)
def test_heat_and_idle_use_control_output_instead_of_comparing_temperatures(
    state, output, mode, action
):
    entity, _ = thermostat(**{"6": state, "13": output, "12": 21, "14": 22})
    assert entity.hvac_mode == mode
    assert entity.hvac_action == action


@pytest.mark.parametrize(
    "mode, expected",
    [(0, HVACMode.HEAT), (2, HVACMode.AUTO), (1, None), (3, None), (None, None)],
)
def test_only_confirmed_modes_are_mapped_to_hvac_modes(mode, expected):
    entity, _ = thermostat(**{"6": 1, "8": mode, "13": 1})
    assert entity.hvac_mode == expected
    assert entity.hvac_action == HVACAction.HEATING
    assert entity.extra_state_attributes["grenton_mode"] == mode


def test_temperature_and_bounds_use_distinct_read_bindings():
    entity, _ = thermostat(**{"14": "21.3", "12": 24.5, "10": "10", "11": 30})
    assert entity.native_current_temperature == 21.3
    assert entity.native_target_temperature == 24.5
    assert entity.min_temp == 10
    assert entity.max_temp == 30


@pytest.mark.parametrize("value", [None, "", "nil", "bad", True, "nan", "inf", "-inf"])
def test_invalid_feedback_never_becomes_a_temperature(value):
    entity, _ = thermostat(**{"14": value, "12": value})
    assert entity.native_current_temperature is None
    assert entity.native_target_temperature is None


def test_power_preserves_mode_and_explicit_heat_and_auto_select_the_mode():
    entity, coord = thermostat(**{"8": 2})

    async def run():
        await entity.async_turn_on()
        await entity.async_turn_off()
        await entity.async_set_hvac_mode(HVACMode.HEAT)
        await entity.async_set_hvac_mode(HVACMode.AUTO)

    asyncio.run(run())
    assert payloads(coord) == [
        'THERMOSTAT1:set(6,"1")',
        'THERMOSTAT1:set(6,"0")',
        'THERMOSTAT1:set(8,"0")',
        'THERMOSTAT1:set(6,"1")',
        'THERMOSTAT1:set(8,"2")',
        'THERMOSTAT1:set(6,"1")',
    ]
    assert all(action.value == "$value$" for action in entity.actions.values())
    assert all(
        call.kwargs == {"raise_on_error": True}
        for call in coord.execute_action.call_args_list
    )


def test_unsupported_modes_and_failed_writes_are_reported():
    entity, coord = thermostat()
    with pytest.raises(ServiceValidationError):
        asyncio.run(entity.async_set_hvac_mode(HVACMode.COOL))
    coord.execute_action.assert_not_called()
    coord.execute_action.side_effect = HomeAssistantError("CLU unavailable")
    with pytest.raises(HomeAssistantError, match="CLU unavailable"):
        asyncio.run(entity.async_turn_on())


def test_manual_target_write_changes_neither_mode_nor_power():
    entity, coord = thermostat(**{"6": 0, "8": 0, "10": 10, "11": 30})
    asyncio.run(entity.async_set_temperature(temperature=22.5))
    assert payloads(coord) == [
        'THERMOSTAT1:set(3,"22.5")',
    ]
    assert entity.actions["setTargetTemperatureAction"].value == "$value$"


@pytest.mark.parametrize("mode", [2, 1, 3, None])
@pytest.mark.parametrize("enabled", [0, 1])
def test_auto_and_unknown_modes_disable_target_controls_and_reject_writes(
    mode, enabled
):
    entity, coord = thermostat(**{"6": enabled, "8": mode})
    assert not entity.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE
    with pytest.raises(ServiceValidationError, match="Select Heat"):
        asyncio.run(entity.async_set_temperature(temperature=22.5))
    coord.execute_action.assert_not_called()


def test_auto_with_temperature_is_rejected_before_changing_either_setting():
    entity, coord = thermostat()
    with pytest.raises(ServiceValidationError, match="Select Heat"):
        asyncio.run(
            entity.async_set_temperature(temperature=22.5, hvac_mode=HVACMode.AUTO)
        )
    coord.execute_action.assert_not_called()


def test_combined_heat_and_temperature_cannot_bypass_the_auto_lock():
    entity, coord = thermostat(**{"6": 1, "8": 2})
    with pytest.raises(ServiceValidationError, match="Select Heat"):
        asyncio.run(
            entity.async_set_temperature(temperature=22.5, hvac_mode=HVACMode.HEAT)
        )
    coord.execute_action.assert_not_called()


def test_manual_target_step_accepts_conversion_noise_and_writes_exact_half_degrees():
    entity, coord = thermostat()
    asyncio.run(entity.async_set_temperature(temperature=22.50000001))
    assert payloads(coord) == ['THERMOSTAT1:set(3,"22.5")']


@pytest.mark.parametrize("mode, state", [(HVACMode.HEAT, "1"), (HVACMode.OFF, "0")])
def test_setting_temperature_and_hvac_mode_sets_manual_target_before_power(mode, state):
    entity, coord = thermostat(**{"10": 10, "11": 30})
    asyncio.run(entity.async_set_temperature(temperature=23, hvac_mode=mode))
    assert payloads(coord) == (
        ['THERMOSTAT1:set(3,"23.0")']
        + (
            ['THERMOSTAT1:set(8,"0")']
            if mode == HVACMode.HEAT
            else []
        )
        + [f'THERMOSTAT1:set(6,"{state}")']
    )


@pytest.mark.parametrize(
    "temperature", ["bad", True, "nan", "inf", 9.9, 30.1, 23.1, 22.25]
)
def test_invalid_target_temperatures_do_not_write_anything(temperature):
    entity, coord = thermostat(**{"10": 10, "11": 30})
    with pytest.raises(ServiceValidationError):
        asyncio.run(entity.async_set_temperature(temperature=temperature))
    coord.execute_action.assert_not_called()


def test_invalid_combined_mode_does_not_write_target():
    entity, coord = thermostat()
    with pytest.raises(ServiceValidationError):
        asyncio.run(
            entity.async_set_temperature(temperature=22, hvac_mode=HVACMode.COOL)
        )
    coord.execute_action.assert_not_called()


def test_failed_target_write_stops_before_selecting_manual_or_turning_on():
    entity, coord = thermostat(**{"10": 10, "11": 30})
    coord.execute_action.side_effect = HomeAssistantError("CLU unavailable")
    with pytest.raises(HomeAssistantError):
        asyncio.run(
            entity.async_set_temperature(temperature=22, hvac_mode=HVACMode.HEAT)
        )
    assert payloads(coord) == ['THERMOSTAT1:set(3,"22.0")']


def test_temperature_calls_without_a_target_can_change_only_power():
    entity, coord = thermostat()
    asyncio.run(entity.async_set_temperature(hvac_mode=HVACMode.HEAT))
    asyncio.run(entity.async_set_temperature())
    assert payloads(coord) == [
        'THERMOSTAT1:set(8,"0")',
        'THERMOSTAT1:set(6,"1")',
    ]


def test_concurrent_temperature_changes_keep_their_commands_together():
    entity, coord = thermostat(**{"10": 10, "11": 30})

    async def execute(*args, **kwargs):
        await asyncio.sleep(0)

    coord.execute_action.side_effect = execute

    async def run():
        await asyncio.gather(
            entity.async_set_temperature(temperature=21, hvac_mode=HVACMode.OFF),
            entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.HEAT),
        )

    asyncio.run(run())
    assert payloads(coord) == [
        'THERMOSTAT1:set(3,"21.0")',
        'THERMOSTAT1:set(6,"0")',
        'THERMOSTAT1:set(3,"24.0")',
        'THERMOSTAT1:set(8,"0")',
        'THERMOSTAT1:set(6,"1")',
    ]


def test_climate_platform_adds_only_climate_entities():
    entity, _ = thermostat()
    entry = SimpleNamespace(
        subentries={},
        runtime_data=SimpleNamespace(
            devices=[
                SimpleNamespace(entities=[object(), entity]),
            ],
            clu_entities=[],
            physical_entities=[],
        )
    )
    added = []
    asyncio.run(
        climate.async_setup_entry(
            Mock(), entry, lambda entities: added.extend(entities)
        )
    )
    assert added == [entity]
    assert "climate" in PLATFORMS


@pytest.mark.parametrize(
    (
        "units, current_temperature, scheduled_target, next_scheduled_target, "
        "manual_target, temperature_unit"
    ),
    [
        (METRIC_SYSTEM, 21.2, 23.5, 20.5, 22.5, "°C"),
        (US_CUSTOMARY_SYSTEM, 70, 74, 69, 72, "°F"),
    ],
)
def test_native_climate_entity_registration_and_state(
    tmp_path,
    units,
    current_temperature,
    scheduled_target,
    next_scheduled_target,
    manual_target,
    temperature_unit,
    caplog,
):
    async def run():
        hass = HomeAssistant(str(tmp_path))
        hass.config.units = units
        entry = make_entry()
        hass.config_entries = SimpleNamespace(
            async_wait_initialized=AsyncMock(),
            async_get_entry=lambda entry_id: entry,
        )
        dr.async_setup(hass)
        await asyncio.gather(
            dr.async_load(hass, load_empty=True), er.async_load(hass, load_empty=True)
        )
        entity, coord = thermostat(
            with_direction=True, **{"6": 1, "8": 2, "13": 0, "14": 21.2, "12": 23.5}
        )
        coord.config_entry = entry
        platform = EntityPlatform(
            hass=hass,
            logger=logging.getLogger(__name__),
            domain="climate",
            platform_name="grenton",
            platform=None,
            scan_interval=timedelta(seconds=30),
            entity_namespace=None,
        )
        platform.config_entry = entry
        await platform.async_add_entities([entity])
        state = hass.states.get(entity.entity_id)
        assert state.state == "auto"
        assert state.attributes["current_temperature"] == current_temperature
        assert state.attributes["temperature_unit"] == temperature_unit
        assert entity.native_current_temperature == 21.2
        assert entity.native_target_temperature == 23.5
        assert entity.native_temperature_unit == "°C"
        assert state.attributes["temperature"] == scheduled_target
        assert state.attributes["scheduled_target_temperature_celsius"] == 23.5
        assert state.attributes["hvac_action"] == "idle"
        assert "preset_mode" not in state.attributes
        assert (
            not state.attributes["supported_features"]
            & ClimateEntityFeature.TARGET_TEMPERATURE
        )
        await entity.apply_configuration({"cooling_enabled": True})
        scheduled_values = {
            "6": 1,
            "7": 1,
            "8": 2,
            "13": 1,
            "14": 21.2,
            "12": 23.5,
        }
        coord.get_value_for_component.side_effect = lambda source: scheduled_values.get(
            source.index
        )
        entity._handle_coordinator_update()
        cooling_state = hass.states.get(entity.entity_id)
        assert cooling_state.state == "auto"
        assert cooling_state.attributes["control_direction_name"] == "cooling"
        assert cooling_state.attributes["hvac_action"] == "cooling"
        assert "cool" in cooling_state.attributes["hvac_modes"]

        scheduled_values["12"] = 20.5
        entity._handle_coordinator_update()
        state = hass.states.get(entity.entity_id)
        assert state.state == "auto"
        assert state.attributes["temperature"] == next_scheduled_target

        coord.get_value_for_component.side_effect = lambda source: {
            "6": 1,
            "7": 0,
            "8": 0,
            "13": 0,
            "14": 21.2,
            "12": 22.5,
        }.get(source.index)
        entity._handle_coordinator_update()
        state = hass.states.get(entity.entity_id)
        assert state.state == "heat"
        assert state.attributes["temperature"] == manual_target
        assert (
            state.attributes["supported_features"]
            & ClimateEntityFeature.TARGET_TEMPERATURE
        )
        assert "scheduled_target_temperature_celsius" not in state.attributes
        await platform.async_reset()
        await hass.async_stop()

    asyncio.run(run())
    assert not any("deprecated" in record.message.lower() for record in caplog.records)


def test_runtime_preserves_existing_limit_sensor_ids_without_creating_new_ones(tmp_path):
    existing = widget().model_dump()
    fresh = {**existing, "id": "thermostat2", "label": "Bedroom"}
    interface = {
        "id": "interface1",
        "version": 1,
        "name": "Home",
        "icon": "home",
        "theme": "GRENTON",
        "encryption": {"key": "00" * 16, "iv": "00" * 16},
        "clus": [],
        "pages": [
            {
                "name": "Home",
                "icon": "home",
                "isFullscreenWidget": False,
                "widgets": [existing, fresh],
            }
        ],
        "pushNotifications": [],
    }

    async def run():
        entry = make_entry(interface=interface)
        hass = await make_hass(tmp_path, [entry])
        registry = er.async_get(hass)
        minimum = registry.async_get_or_create(
            "sensor", "grenton", "thermostat1_min_temperature", config_entry=entry,
        )
        minimum = registry.async_update_entity(
            minimum.entity_id, new_entity_id="sensor.living_room_minimum_custom"
        )
        maximum = registry.async_get_or_create(
            "sensor", "grenton", "thermostat1_max_temperature", config_entry=entry,
            disabled_by=er.RegistryEntryDisabler.USER,
        )

        runtime, can_cleanup = await async_build_runtime(hass, entry)
        assert can_cleanup
        entry.runtime_data = runtime
        platforms = await register_platforms(hass, entry)
        async_cleanup_orphans(hass, entry, runtime.devices, runtime.clu_entities)

        for row in (minimum, maximum):
            current = registry.async_get(row.entity_id)
            assert current is not None
            assert current.unique_id == row.unique_id
            assert current.disabled_by == row.disabled_by
            assert current.entity_category == EntityCategory.DIAGNOSTIC
        for bound in ("min", "max"):
            assert registry.async_get_entity_id(
                "sensor", "grenton", f"thermostat2_{bound}_temperature"
            ) is None
        for platform in platforms:
            await platform.async_reset()
        await hass.async_stop()

    asyncio.run(run())


def test_thermostat_activity_has_polish_state_labels(tmp_path):
    async def run():
        integration = SimpleNamespace(
            file_path=Path(__file__).parents[1] / "custom_components/homeassistant_grenton",
            has_translations=True,
            name="Grenton",
        )
        hass = await make_hass(tmp_path, [])
        with patch(
            "homeassistant.helpers.translation.async_get_integrations",
            AsyncMock(return_value={"grenton": integration}),
        ):
            translations = await async_get_translations(hass, "pl", "entity", {"grenton"})
        prefix = "component.grenton.entity.sensor.thermostat_activity"
        assert translations[f"{prefix}.name"] == "Aktywność"
        for state, label in {
            "off": "Wyłączony",
            "idle": "Bezczynny",
            "heating": "Grzanie",
            "cooling": "Chłodzenie",
        }.items():
            assert translations[f"{prefix}.state.{state}"] == label
        await hass.async_stop()

    asyncio.run(run())
