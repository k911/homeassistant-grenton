"""Device configuration flows and entity lifecycle for CLU project variables."""

import asyncio
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigSubentry,
    ConfigSubentryFlowManager,
)
from homeassistant.data_entry_flow import InvalidData
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from test_clu_scripts import make_clu, make_entry, make_hass
from test_clu_state import coordinator, register_platforms
from test_integration_configuration import fields

from custom_components.homeassistant_grenton.config_flow import GrentonConfigFlow
from custom_components.homeassistant_grenton.discovery.variables import (
    CONF_CLU_VARIABLE_INVENTORY,
)
from custom_components.homeassistant_grenton.domain.api.clu_messages.action import (
    GrentonCluApiActionRequest,
)
from custom_components.homeassistant_grenton.domain.api.clu_messages.client_register import (
    GrentonCluApiClientRegisterRequest,
)
from custom_components.homeassistant_grenton.entities.clu.clu_state import (
    clu_entities,
)
from custom_components.homeassistant_grenton.entities.clu.clu_variables import (
    GrentonCluVariableSensor,
    GrentonCluVariableSwitch,
    custom_variable_entities,
)
from custom_components.homeassistant_grenton.entity_groups import PHYSICAL
from custom_components.homeassistant_grenton.entity_registry import (
    async_cleanup_orphans,
    async_track_entity_reads,
)
from custom_components.homeassistant_grenton.integration_config import RuntimeData


def set_options(entry, options):
    object.__setattr__(entry, "options", MappingProxyType(options))


def configure_subentry_manager(hass, entry):
    manager = ConfigSubentryFlowManager(hass)
    hass.config_entries.subentries = manager
    _mock_options_storage(hass, entry)
    return manager


def _mock_options_storage(hass, entry):
    hass.config_entries.async_get_known_entry = lambda entry_id: entry

    def update(current, *, options):
        if current.options == options:
            return False
        set_options(current, options)
        return True

    hass.config_entries.async_update_entry = Mock(side_effect=update)
    hass.config_entries.async_schedule_reload = Mock()


async def open_subentry(manager, entry, subentry_type, *, source=SOURCE_RECONFIGURE):
    subentry = next(
        (subentry for subentry in entry.subentries.values() if subentry.subentry_type == subentry_type),
        None,
    )
    if subentry is None:
        subentry = ConfigSubentry(
            subentry_type=subentry_type, title=subentry_type, unique_id=subentry_type,
            data=MappingProxyType({}),
        )
        object.__setattr__(entry, "subentries", MappingProxyType({
            **entry.subentries, subentry.subentry_id: subentry,
        }))
    context = {"source": source}
    if source == SOURCE_RECONFIGURE:
        context["subentry_id"] = subentry.subentry_id
    with patch(
        "homeassistant.config_entries._async_get_flow_handler", new_callable=AsyncMock,
        return_value=GrentonConfigFlow,
    ):
        return await manager.async_init((entry.entry_id, subentry_type), context=context)


async def open_clu_variables(manager, entry, *, source=SOURCE_RECONFIGURE):
    """Manage variables through the Devices menu's Configure CLU action."""
    form = await open_subentry(manager, entry, PHYSICAL, source=source)
    assert form["step_id"] == "manage"
    assert form["menu_options"] == ["configure_devices", "discover_devices", "clu_read_settings"]
    form = await manager.async_configure(
        form["flow_id"], {"next_step_id": "clu_read_settings"}
    )
    form = await manager.async_configure(form["flow_id"], {"clu_id": "clu1"})
    assert form["step_id"] == "clu_configuration"
    assert form["menu_options"] == ["clu_read_interval", "clu_variables"]
    return await manager.async_configure(
        form["flow_id"], {"next_step_id": "clu_variables"}
    )


def variable_entry(declarations=None):
    entry = make_entry(
        interface={
            "clus": [
                {"id": "clu1", "name": "Main", "serialNumber": "serial-clu1"},
                {"id": "clu2", "name": "Other", "serialNumber": "serial-clu2"},
            ]
        }
    )
    if declarations is not None:
        object.__setattr__(entry, "data", MappingProxyType({
            **entry.data,
            CONF_CLU_VARIABLE_INVENTORY: {
                "clu1": {"sn": "serial-clu1", "variables": declarations},
            },
        }))
    return entry


def test_native_clu_edit_discovered_variables_and_preserve_existing_options(tmp_path):
    async def run():
        entry = variable_entry({
            "Enabled": "boolean", "OfficeTemperature": "number",
            "Status": "string", "Counter": "number", "Payload": "other", "NewFlag": "boolean",
        })
        existing = {
            "variable_name": "Enabled", "label": "Enabled", "grenton_type": "BOOLEAN",
        }
        runtime_only = {
            "variable_name": "RuntimeState", "label": "Runtime state", "grenton_type": "STRING",
        }
        other = {
            "variable_name": "Enabled",
            "label": "Other",
            "grenton_type": "BOOLEAN",
        }
        set_options(
            entry,
            {
                "entities": {"widget_0": {"device_class": "temperature"}},
                "clu_variables": {
                    "clu1": {"saved_id": existing, "runtime_only": runtime_only},
                    "clu2": {"other": other},
                },
            },
        )
        hass = await make_hass(tmp_path, [entry])
        clu = make_clu("clu1")
        coord = coordinator(hass, entry, [clu])
        controllers = clu_entities(coord, clu)
        entry.runtime_data = RuntimeData(coord, [], controllers)
        variables = {entity.state_object.index: entity for entity in controllers
                     if isinstance(entity, (GrentonCluVariableSensor, GrentonCluVariableSwitch))}
        assert variables["Enabled"].unique_id == "clu_clu1_variable_saved_id"
        assert variables["RuntimeState"].unique_id == "clu_clu1_variable_runtime_only"
        assert variables["Enabled"].entity_registry_enabled_default
        assert variables["OfficeTemperature"].value_type.value == "FLOAT"
        assert variables["Payload"].value_type.value == "STRING"
        registry = er.async_get(hass)
        enabled = registry.async_get_or_create(
            "sensor", "grenton", variables["Counter"].unique_id,
            config_entry=entry, suggested_object_id="existing_counter",
        )
        disabled = registry.async_get_or_create(
            "sensor", "grenton", variables["Status"].unique_id,
            config_entry=entry, disabled_by=er.RegistryEntryDisabler.USER,
        )
        async_track_entity_reads(hass, entry, ())
        payload = variables["Payload"]
        payload_key = coord._state_key(payload.state_object)
        assert payload_key in coord._slow_keys[clu.id]
        assert payload_key in coord._disabled_read_keys[clu.id]
        assert coord._state_key(variables["Counter"].state_object) not in coord._disabled_read_keys[clu.id]

        platforms = await register_platforms(hass, entry)
        assert registry.async_get(enabled.entity_id).disabled_by is None
        assert variables["Counter"].entity_id == enabled.entity_id
        assert registry.async_get(disabled.entity_id).disabled_by == er.RegistryEntryDisabler.USER
        for domain, variable in (("sensor", payload), ("switch", variables["NewFlag"])):
            entity_id = registry.async_get_entity_id(domain, "grenton", variable.unique_id)
            assert registry.async_get(entity_id).disabled_by == er.RegistryEntryDisabler.INTEGRATION
            assert hass.states.get(entity_id) is None
        payload_id = registry.async_get_entity_id("sensor", "grenton", payload.unique_id)
        registry.async_update_entity(payload_id, disabled_by=None)
        await hass.async_block_till_done()
        assert payload_key not in coord._disabled_read_keys[clu.id]
        coord._apis[clu.id].execute_action = AsyncMock()
        manager = configure_subentry_manager(hass, entry)
        initial = await open_clu_variables(manager, entry)
        assert initial["step_id"] == "clu_variables"
        assert set(fields(initial)) == {"variable_id", "grenton_cancel"}
        options = fields(initial)["variable_id"]["selector"]["select"]["options"]
        assert {item["value"] for item in options} == {
            "saved_id", "project_OfficeTemperature", "project_Status", "project_Counter", "project_Payload",
            "project_NewFlag", "runtime_only",
        }
        form = await manager.async_configure(initial["flow_id"], {"variable_id": "saved_id"})
        assert "variable_name" not in fields(form)
        assert not fields(form)["label"]["required"]
        result = await manager.async_configure(
            form["flow_id"],
            {
                "label": "Office enabled",
                "grenton_type": "BOOLEAN",
            },
        )
        assert result["type"] == "abort"
        assert result["reason"] == "reconfigure_successful"
        variables = entry.options["clu_variables"]["clu1"]
        assert variables["saved_id"] == {
            "variable_name": "Enabled",
            "label": "Office enabled",
            "grenton_type": "BOOLEAN",
            "read_mode": "realtime",
        }
        assert entry.options["clu_variables"]["clu2"] == {"other": other}
        assert entry.options["entities"] == {
            "widget_0": {"device_class": "temperature"}
        }
        hass.config_entries.async_schedule_reload.assert_called_once_with(
            entry.entry_id
        )

        original_subscriptions = coord.state.clus[clu.id].get_subscription_order()
        snapshot = dict(entry.options)
        flow = await open_clu_variables(manager, entry)
        flow = await manager.async_configure(flow["flow_id"], {"variable_id": "project_OfficeTemperature"})
        flow = await manager.async_configure(
            flow["flow_id"], {"grenton_type": "FLOAT"},
        )
        assert flow["step_id"] == "configure_sensor_class"
        manager.async_abort(flow["flow_id"])
        assert entry.options == snapshot
        assert coord.state.clus[clu.id].get_subscription_order() == original_subscriptions

        flow = await open_clu_variables(manager, entry)
        variable_id = "project_OfficeTemperature"
        flow = await manager.async_configure(
            flow["flow_id"], {"variable_id": variable_id}
        )
        assert fields(flow)["grenton_type"]["default"] == "FLOAT"
        flow = await manager.async_configure(
            flow["flow_id"],
            {
                "label": "Office temperature",
                "grenton_type": "FLOAT",
                "read_mode": "slow",
            },
        )
        flow = await manager.async_configure(
            flow["flow_id"], {"device_class": "temperature"}
        )
        assert flow["step_id"] == "configure_sensor_unit"
        result = await manager.async_configure(
            flow["flow_id"], {"unit_of_measurement": "°C"}
        )
        assert result["type"] == "abort"
        assert result["reason"] == "reconfigure_successful"
        assert set(entry.options["clu_variables"]["clu1"]) == {"saved_id", "runtime_only", variable_id}
        assert (
            entry.options["clu_variables"]["clu1"][variable_id]["read_mode"] == "slow"
        )
        assert (
            entry.options["clu_variables"]["clu1"][variable_id]["device_class"]
            == "temperature"
        )
        assert (
            entry.options["clu_variables"]["clu1"][variable_id]["unit_of_measurement"]
            == "°C"
        )

        # No class/unit is required for string and plain numeric variables.
        for variable_name, grenton_type in [
            ("Status", "STRING"),
            ("Counter", "INTEGER"),
        ]:
            flow = await open_clu_variables(manager, entry)
            flow = await manager.async_configure(flow["flow_id"], {"variable_id": f"project_{variable_name}"})
            flow = await manager.async_configure(
                flow["flow_id"],
                {"grenton_type": grenton_type},
            )
            flow = await manager.async_configure(
                flow["flow_id"], {"device_class": "none"}
            )
            assert flow["step_id"] == "configure_sensor_unit"
            result = await manager.async_configure(flow["flow_id"], {})
            assert result["type"] == "abort"
            assert result["reason"] == "reconfigure_successful"
            assert not any(
                "unit_of_measurement" in config
                for config in entry.options["clu_variables"]["clu1"].values()
                if config["variable_name"] == variable_name
            )

        assert entry.options["clu_variables"]["clu2"] == {"other": other}
        coord._apis[clu.id].execute_action.assert_not_awaited()
        await entry._async_process_on_unload(hass)
        for platform in reversed(platforms):
            await platform.async_reset()
        await hass.async_stop()

    asyncio.run(run())


@pytest.mark.parametrize("grenton_type", ["BOOLEAN", "STRING", "INTEGER", "FLOAT"])
@pytest.mark.parametrize("read_mode", [None, "realtime", "slow"])
@pytest.mark.parametrize("http_gate", [False, True])
def test_variable_read_policy_on_load_and_stale_polled_values(
    tmp_path, grenton_type, read_mode, http_gate
):
    async def run():
        entry = variable_entry()
        config = {
            "variable_name": "Value",
            "label": "Value",
            "grenton_type": grenton_type,
        }
        if read_mode is not None:
            config["read_mode"] = read_mode
        set_options(entry, {"clu_variables": {"clu1": {"value": config}}})
        hass = await make_hass(tmp_path, [entry])
        clu = make_clu("clu1")
        clu.serial_number = "521000001" if http_gate else "221000001"
        coord = coordinator(hass, entry, [clu])
        entity = custom_variable_entities(coord, clu)[0]
        key = coord._state_key(entity.state_object)
        slow = read_mode == "slow" or http_gate
        assert coord.state_read_mode(entity.state_object) == (
            "slow" if slow else "realtime"
        )
        assert (key in coord._slow_keys[clu.id]) == slow
        assert (key in coord._realtime_keys[clu.id]) != slow
        api = coord._apis[clu.id]
        value = (
            True
            if grenton_type == "BOOLEAN"
            else "ok"
            if grenton_type == "STRING"
            else 21
        )
        api.poll_component_states = AsyncMock(return_value=[value])
        api.register_component_states = AsyncMock(return_value=[value])
        await coord.async_refresh_clu_state(clu.id)
        assert entity.available
        if slow:
            api.poll_component_states.assert_awaited_once_with([key])
            api.register_component_states.assert_not_awaited()
            if grenton_type == "BOOLEAN":
                api.execute_action = AsyncMock(return_value=True)
                api.poll_component_states.reset_mock(return_value=True)
                api.poll_component_states.return_value = [False]
                await entity.async_turn_off()
                api.poll_component_states.assert_awaited_once_with([key])
                api.register_component_states.assert_not_awaited()
                assert not entity.is_on
            stamp = coord._slow_success[clu.id][key][0]
            with patch(
                "custom_components.homeassistant_grenton.coordinator.monotonic",
                return_value=stamp + 121,
            ):
                assert not entity.available
        else:
            api.register_component_states.assert_awaited_once_with([key])
            api.poll_component_states.assert_not_awaited()
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


def test_manage_variables_without_runtime_or_controller_entity(tmp_path):
    async def run():
        entry = variable_entry({"Enabled": "boolean"})
        original = {"clu_read_settings": {"clu2": {"slow_read_interval": 5}}}
        set_options(entry, original)
        hass = await make_hass(tmp_path, [entry])
        manager = configure_subentry_manager(hass, entry)
        form = await open_clu_variables(manager, entry)
        form = await manager.async_configure(form["flow_id"], {"variable_id": "project_Enabled"})
        assert fields(form)["read_mode"]["default"] == "realtime"
        result = await manager.async_configure(
            form["flow_id"],
            {
                "grenton_type": "BOOLEAN",
                "read_mode": "slow",
            },
        )
        assert result["type"] == "abort"
        assert result["reason"] == "reconfigure_successful"
        variable_id, config = next(iter(entry.options["clu_variables"]["clu1"].items()))
        assert config["read_mode"] == "slow"
        form = await open_clu_variables(manager, entry)
        form = await manager.async_configure(
            form["flow_id"], {"variable_id": variable_id}
        )
        assert fields(form)["read_mode"]["default"] == "slow"
        await manager.async_configure(
            form["flow_id"],
            {
                "grenton_type": "BOOLEAN",
                "read_mode": "realtime",
            },
        )
        assert (
            entry.options["clu_variables"]["clu1"][variable_id]["read_mode"]
            == "realtime"
        )
        assert entry.options["clu_read_settings"] == original["clu_read_settings"]
        hass.config_entries.async_schedule_reload.assert_called_with(entry.entry_id)
        await hass.async_stop()

    asyncio.run(run())


def test_flow_validates_variable_selection_type_read_mode_and_unit(tmp_path):
    async def run():
        entry = variable_entry()
        set_options(
            entry,
            {
                "clu_variables": {
                    "clu1": {
                        "first": {
                            "variable_name": "Existing",
                            "label": "Existing",
                            "grenton_type": "BOOLEAN",
                        }
                    }
                }
            },
        )
        hass = await make_hass(tmp_path, [entry])
        clu = make_clu("clu1")
        coord = coordinator(hass, entry, [clu])
        entry.runtime_data = RuntimeData(coord, [], clu_entities(coord, clu))
        manager = configure_subentry_manager(hass, entry)
        entry.runtime_data.clu_entities[0].entity_id = "sensor.main_controller"
        form = await open_subentry(manager, entry, PHYSICAL)
        form = await manager.async_configure(
            form["flow_id"], {"next_step_id": "clu_read_settings"}
        )
        with pytest.raises(InvalidData):
            await manager.async_configure(
                form["flow_id"], {"clu_id": "missing_controller"}
            )
        manager.async_abort(form["flow_id"])
        flow = await open_clu_variables(manager, entry)
        with pytest.raises(InvalidData):
            await manager.async_configure(flow["flow_id"], {"variable_id": "missing"})
        flow = await manager.async_configure(flow["flow_id"], {"variable_id": "first"})
        with pytest.raises(InvalidData):
            await manager.async_configure(flow["flow_id"], {"variable_name": "New", "grenton_type": "FLOAT"})
        with pytest.raises(InvalidData):
            await manager.async_configure(
                flow["flow_id"], {"grenton_type": "METHOD"}
            )
        with pytest.raises(InvalidData):
            await manager.async_configure(
                flow["flow_id"],
                {"grenton_type": "FLOAT", "read_mode": "fast"},
            )
        flow = await manager.async_configure(
            flow["flow_id"], {"grenton_type": "FLOAT"}
        )
        flow = await manager.async_configure(
            flow["flow_id"], {"device_class": "temperature"}
        )
        with pytest.raises(InvalidData):
            await manager.async_configure(flow["flow_id"], {"unit_of_measurement": "W"})
        manager.async_abort(flow["flow_id"])
        assert set(entry.options["clu_variables"]["clu1"]) == {"first"}
        hass.config_entries.async_schedule_reload.assert_not_called()

    asyncio.run(run())


def test_variables_share_their_controller_device_and_switch_writes_only_own_variable(tmp_path):
    async def run():
        entry = variable_entry()
        configs = {
            "enabled": {
                "variable_name": "Enabled",
                "label": "Enabled",
                "grenton_type": "BOOLEAN",
            },
            "temperature": {
                "variable_name": "Temperature",
                "label": "Temperature",
                "grenton_type": "FLOAT",
                "device_class": "temperature",
                "unit_of_measurement": "°C",
            },
            "count": {
                "variable_name": "Count",
                "label": "Count",
                "grenton_type": "INTEGER",
            },
            "status": {
                "variable_name": "Status",
                "label": "Status",
                "grenton_type": "STRING",
            },
        }
        set_options(
            entry,
            {
                "clu_variables": {
                    "clu1": configs,
                    "clu2": {"enabled": configs["enabled"]},
                }
            },
        )
        hass = await make_hass(tmp_path, [entry])
        clus = [make_clu("clu1"), make_clu("clu2", "Second")]
        coord = coordinator(hass, entry, clus)
        entities = [entity for clu in clus for entity in clu_entities(coord, clu)]
        entry.runtime_data = RuntimeData(coord, [], entities)
        keys = coord.state.clus["clu1"].get_subscription_order()
        assert (
            GrentonCluApiClientRegisterRequest(keys, 0).payload
            == 'SYSTEM:clientRegister(0,0,1,{"Enabled","Temperature","Count","Status"})'
        )
        platforms = await register_platforms(hass, entry)
        for entity in entities:
            if isinstance(entity, GrentonCluVariableSwitch) or (
                isinstance(entity, GrentonCluVariableSensor)
                and entity.value_type.value != "STRING"
            ):
                assert hass.states.get(entity.entity_id).state == "unknown"
        await coord._process_report("clu1", keys, [False, 21.5, 42, "Working"])
        await coord._process_report(
            "clu2", coord.state.clus["clu2"].get_subscription_order(), [True]
        )
        assert [len(platform.entities) for platform in platforms] == [9, 2, 2]
        switches = [
            entity
            for entity in entities
            if isinstance(entity, GrentonCluVariableSwitch)
        ]
        sensors = [
            entity
            for entity in entities
            if isinstance(entity, GrentonCluVariableSensor)
        ]
        assert hass.states.get(switches[0].entity_id).state == "off"
        assert hass.states.get(switches[1].entity_id).state == "on"
        assert [hass.states.get(entity.entity_id).state for entity in sensors] == [
            "21.5",
            "42",
            "Working",
        ]
        assert sensors[0].device_class.value == "temperature"
        assert sensors[0].native_unit_of_measurement == "°C"
        assert sensors[0].state_class.value == "measurement"
        assert sensors[2].state_class is None
        for sensor in sensors:
            attributes = hass.states.get(sensor.entity_id).attributes
            assert {
                key: attributes[key] for key in ("call_type", "clu_id", "object")
            } == {
                "call_type": "VARIABLE",
                "clu_id": "clu1",
                "object": sensor.state_object.index,
            }
            assert "state_source" not in attributes
            assert "variable_name" not in attributes
            assert attributes["grenton_type"] == sensor.value_type.value
        await coord._process_report(
            "clu1", keys, [False, "not a number", "invalid", "Working"]
        )
        assert hass.states.get(sensors[0].entity_id).state == "unknown"
        assert hass.states.get(sensors[1].entity_id).state == "unknown"
        await coord._process_report("clu1", keys, [False, 21.5, 42, "Working"])
        assert hass.states.get(switches[0].entity_id).attributes["object"] == "Enabled"
        devices = dr.async_get(hass)
        for clu in clus:
            group = [entity for entity in [*sensors, *switches] if entity.clu.id == clu.id]
            controller = devices.async_get_device_by_identifier(("grenton", f"clu_{clu.id}"), entry.entry_id)
            assert {entity.registry_entry.device_id for entity in group} == {controller.id}
        assert len(dr.async_entries_for_config_entry(devices, entry.entry_id)) == len(clus)
        api = SimpleNamespace(
            execute_action=AsyncMock(return_value=True),
            register_component_states=AsyncMock(
                return_value=[False, 21.5, 42, "Working"]
            ),
            state_read_batches=coord._apis["clu1"].state_read_batches,
            text_value_keys=coord._apis["clu1"].text_value_keys,
            subscription_count=0,
        )
        coord._apis["clu1"] = api
        await switches[0].async_turn_on()
        action = api.execute_action.await_args.args[0]
        assert action.clu_id == "clu1"
        assert (
            GrentonCluApiActionRequest.from_action(action).payload
            == 'setVar("Enabled",true)'
        )
        assert switches[0].is_on is False
        api.register_component_states.return_value = [True, 21.5, 42, "Working"]
        await switches[0].async_turn_on()
        assert switches[0].is_on is True
        await switches[0].async_turn_off()
        assert (
            GrentonCluApiActionRequest.from_action(
                api.execute_action.await_args.args[0]
            ).payload
            == 'setVar("Enabled",false)'
        )

        api.execute_action.return_value = False
        api.register_component_states.reset_mock()
        with pytest.raises(HomeAssistantError, match="did not confirm"):
            await switches[0].async_turn_off()
        api.register_component_states.assert_not_awaited()

        # Domain changes remove the old registry row; reload keeps sibling IDs.
        old_switch_id = switches[0].entity_id
        uid = switches[0].unique_id
        sibling_ids = {sensor.entity_id for sensor in sensors}
        old_device_id = switches[0].registry_entry.device_id
        for platform in platforms:
            await platform.async_reset()
        updated = dict(configs)
        updated["enabled"] = {**configs["enabled"], "grenton_type": "STRING"}
        set_options(
            entry,
            {
                "clu_variables": {
                    "clu1": updated,
                    "clu2": {"enabled": configs["enabled"]},
                }
            },
        )
        replacement = [entity for clu in clus for entity in clu_entities(coord, clu)]
        async_cleanup_orphans(hass, entry, [], replacement)
        assert er.async_get(hass).async_get(old_switch_id) is None
        entry.runtime_data.clu_entities = replacement
        platforms = await register_platforms(hass, entry)
        changed = next(entity for entity in replacement if entity.unique_id == uid)
        assert changed.entity_id.startswith("sensor.")
        assert changed.registry_entry.device_id == old_device_id
        assert {
            entity.entity_id
            for entity in replacement
            if entity.unique_id.endswith(("_temperature", "_count", "_status"))
        } == sibling_ids
        for platform in platforms:
            await platform.async_reset()
        removed_id = changed.entity_id
        updated.pop("enabled")
        set_options(
            entry,
            {
                "clu_variables": {
                    "clu1": updated,
                    "clu2": {"enabled": configs["enabled"]},
                }
            },
        )
        refreshed = coordinator(hass, entry, clus)
        kept = [entity for clu in clus for entity in clu_entities(refreshed, clu)]
        assert [
            key.name for key in refreshed.state.clus["clu1"].get_subscription_order()
        ] == ["Temperature", "Count", "Status"]
        async_cleanup_orphans(hass, entry, [], kept)
        assert er.async_get(hass).async_get(removed_id) is None
        assert all(er.async_get(hass).async_get(entity_id) for entity_id in sibling_ids)
        assert len(dr.async_entries_for_config_entry(devices, entry.entry_id)) == len(clus)

    asyncio.run(run())


def test_devices_shortcut_edits_existing_variable_without_import_pin(tmp_path):
    async def run():
        entry = variable_entry()
        config = {
            "variable_name": "Counter",
            "label": "Counter",
            "grenton_type": "INTEGER",
            "device_class": "duration",
            "unit_of_measurement": "s",
            "read_mode": "slow",
        }
        set_options(
            entry,
            {
                "entities": {"widget_0": {"keep": True}},
                "clu_variables": {"clu1": {"counter": config}},
            },
        )
        hass = await make_hass(tmp_path, [entry])
        clu = make_clu("clu1")
        coord = coordinator(hass, entry, [clu])
        entities = clu_entities(coord, clu)
        entry.runtime_data = RuntimeData(coord, [], entities)
        platforms = await register_platforms(hass, entry)
        manager = configure_subentry_manager(hass, entry)
        counter = entities[-1]
        form = await open_clu_variables(manager, entry, source=SOURCE_USER)
        choices = fields(form)["variable_id"]["selector"]["select"]["options"]
        assert [choice["value"] for choice in choices] == ["counter"]
        form = await manager.async_configure(
            form["flow_id"], {"variable_id": "counter"}
        )
        assert form["step_id"] == "configure_clu_variable"
        assert fields(form)["grenton_type"]["default"] == "INTEGER"
        assert fields(form)["read_mode"]["default"] == "slow"
        result = await manager.async_configure(
            form["flow_id"],
            {"label": "Enabled", "grenton_type": "BOOLEAN"},
        )
        assert result["type"] == "abort"
        assert result["reason"] == "reconfigure_successful"
        assert entry.options["clu_variables"]["clu1"]["counter"] == {
            "variable_name": "Counter",
            "label": "Enabled",
            "grenton_type": "BOOLEAN",
            "read_mode": "slow",
        }
        assert entry.options["entities"] == {"widget_0": {"keep": True}}
        hass.config_entries.async_schedule_reload.assert_called_once_with(
            entry.entry_id
        )
        refreshed = coordinator(hass, entry, [clu])
        replacement = clu_entities(refreshed, clu)
        assert replacement[-1].unique_id == counter.unique_id
        assert isinstance(replacement[-1], GrentonCluVariableSwitch)
        assert [
            key.name for key in refreshed.state.clus[clu.id].get_subscription_order()
        ] == ["Counter"]
        form = await open_clu_variables(manager, entry)
        assert form["step_id"] == "clu_variables"
        manager.async_abort(form["flow_id"])
        for platform in platforms:
            await platform.async_reset()

    asyncio.run(run())
