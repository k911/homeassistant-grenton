"""Grenton options exercised with HA's flow manager and simulated CLUs."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import probatio as vol
import pytest
from homeassistant.config_entries import ConfigEntries
from homeassistant.helpers import area_registry as ar, config_validation as cv
from test_clu_scripts import make_entry, make_hass
from test_rclu_subscriptions import REPORT, ROW, SOURCE, XML

from custom_components.homeassistant_grenton import CONFIG_SCHEMA, async_setup
from custom_components.homeassistant_grenton.config_flow import GrentonConfigFlow
from custom_components.homeassistant_grenton.domain.clu import GrentonClu
from custom_components.homeassistant_grenton.integration_config import RuntimeData
from custom_components.homeassistant_grenton.rclu import (
    SETTINGS,
    async_attach,
    track_options,
)
from custom_components.homeassistant_grenton.rclu.config import (
    editable_options,
    effective,
)
from custom_components.homeassistant_grenton.rclu.flow import _alias
from custom_components.homeassistant_grenton.rclu.listener import Endpoint
from custom_components.homeassistant_grenton.rclu.protocol import dispatch

HOST = "127.0.0.1"
BENCH = {"name": "Bench", "id": "clu1", "serialNumber": "221000001"}
GATE = {"name": "Gate", "id": "clu2", "serialNumber": "521000001"}


def test_ownership():
    other = {**ROW, "event": "OnStart"}
    ui = {
        "enabled": True,
        "controllers": ["Bench", "Gate"],
        "tcp_port": 2345,
        "udp_port": 3456,
        "subscriptions": {"Bench": [ROW, other], "Gate": [ROW]},
        "actions": {"run": {"script": "script.one"}},
        "exposed_entities": {"temp": {"entity_id": "sensor.one"}},
    }
    yaml = {
        "enabled": False,
        "subscriptions": {"Bench": [ROW]},
        "actions": {"run": {"script": "script.two"}},
        "exposed_entities": {"temp": {"entity_id": "sensor.two"}},
    }
    clean = editable_options(yaml, ui, ["Bench"])
    assert clean == {"subscriptions": {"Bench": [other]}}
    merged = effective(yaml, clean)
    assert merged["enabled"] is False
    assert merged["actions"]["run"]["script"] == "script.two"
    assert merged["subscriptions"] == {"Bench": [ROW, other]}
    assert merged["exposed_entities"] == yaml["exposed_entities"]
    assert editable_options({}, clean, ["Bench"]) == {}
    for empty in (None, []):
        fixed = {**yaml, "subscriptions": {"Bench": empty}}
        clean = editable_options(fixed, ui, ["Bench"])
        assert clean == {}
        assert effective(fixed, clean)["subscriptions"]["Bench"] == empty
    assert effective({}, {"controllers": ["Bench"]})["subscriptions"]["Bench"] is None
    assert (
        effective({}, {"controllers": ["Bench"], "subscriptions": {"Bench": []}})["subscriptions"][
            "Bench"
        ]
        == []
    )
    used = set()
    assert len({_alias("1" + "a" * 45, used) for _ in range(10)}) == 10
    assert all(len(k) <= 32 and k.startswith("ha_") for k in used)


async def setup(tmp_path, yaml=None, ui=None, clus=None):
    entry = make_entry(interface={"clus": clus or [BENCH, GATE]})
    hass = await make_hass(tmp_path, [])
    await ar.async_load(hass, load_empty=True)
    hass.config_entries = ConfigEntries(hass, {})
    await hass.config_entries.async_initialize()
    with patch.object(hass.config_entries, "async_setup", new_callable=AsyncMock):
        await hass.config_entries.async_add(entry)
    options = {"firmware_schedule": {"catalog_interval": "off"}}
    if ui:
        options["rclu"] = ui
    hass.config_entries.async_update_entry(entry, options=options)
    api = SimpleNamespace(
        clu=GrentonClu("clu1", "221000001", "Bench", "192.0.2.1", 1234), encryption=None
    )
    coordinator = SimpleNamespace(_apis={"clu1": api}, register_component_state=Mock())
    entry.runtime_data = RuntimeData(
        coordinator,
        [],
        interface_catalog=SimpleNamespace(async_load_installed=AsyncMock(return_value=tmp_path)),
    )
    await async_setup(hass, CONFIG_SCHEMA({"grenton": {"rclu": yaml or {}}}))
    return hass, entry


async def open_menu(hass, entry, step=None):
    manager = hass.config_entries.options
    with patch(
        "homeassistant.config_entries._async_get_flow_handler", return_value=GrentonConfigFlow
    ):
        menu = await manager.async_init(entry.entry_id)
    if not step:
        return menu
    assert "rclu" in menu["menu_options"]

    async def submit(data=None):
        result = await manager.async_configure(menu["flow_id"], data)
        if result["type"] == "form":
            # Exercise the same field serialization that HA sends to its frontend.
            fields = vol.to_field_list(
                result["data_schema"], custom_serializer=cv.custom_serializer
            )
            json.dumps(fields)
        return result

    result = await submit({"next_step_id": "rclu"})
    assert step in result["menu_options"]
    return await submit({"next_step_id": step}), submit


def test_listener_and_yaml_defaults(tmp_path):
    async def run():
        hass, entry = await setup(tmp_path, {"listen_ip": HOST})
        form, submit = await open_menu(hass, entry, "rclu_general")
        assert "listen_ip" not in form["data_schema"].schema
        assert HOST in form["description_placeholders"]["locked"]
        assert "Gate" not in str(form["data_schema"].schema["controllers"].config)
        with pytest.raises(vol.Invalid):
            form["data_schema"]({"controllers": ["Gate"]})
        assert (await submit({"enabled": True}))["errors"]["base"] == "rclu_settings"
        result = await submit({"enabled": True, "auto_start": False, "controllers": ["Bench"]})
        assert result["type"] == "create_entry"
        assert entry.options["firmware_schedule"] == {"catalog_interval": "off"}
        assert "listen_ip" not in entry.options["rclu"]
        await async_attach(hass, entry)
        listener = entry.runtime_data.rclu_listener
        assert listener.settings["subscriptions"] == {"Bench": None}
        assert listener.settings["listen_ip"] == HOST
        assert listener.settings["tcp_port"] == 2001
        assert Endpoint(listener).ports == {"192.0.2.1": 1234}
        await entry._async_process_on_unload(hass)
        await hass.async_stop()

    asyncio.run(run())


def test_ports_are_yaml_only(tmp_path):
    async def run():
        ports = {"tcp_port": 2345, "udp_port": 3456}
        hass, entry = await setup(tmp_path, yaml=ports)
        form, submit = await open_menu(hass, entry, "rclu_general")
        for key, port in ports.items():
            assert key not in form["data_schema"].schema
            assert f"`{key}` · `{port}`" in form["description_placeholders"]["locked"]
        result = await submit(
            {"enabled": True, "auto_start": False, "listen_ip": HOST, "controllers": ["Bench"]}
        )
        assert result["type"] == "create_entry"
        assert ports.keys().isdisjoint(entry.options["rclu"])
        await async_attach(hass, entry)
        listener = entry.runtime_data.rclu_listener
        assert listener.settings["tcp_port"] == 2345
        assert Endpoint(listener).ports == {"192.0.2.1": 3456}
        await entry._async_process_on_unload(hass)
        await hass.async_stop()

    asyncio.run(run())


def test_gate_has_no_rclu_menu(tmp_path):
    async def run():
        hass, entry = await setup(tmp_path, clus=[GATE])
        assert "rclu" not in (await open_menu(hass, entry))["menu_options"]
        await hass.async_stop()

    asyncio.run(run())


def test_entities_and_scripts(tmp_path):
    async def run():
        yaml = {
            "exposed_entities": {"fixed": "sensor.fixed"},
            "actions": {"night": {"script": "script.night"}},
        }
        hass, entry = await setup(tmp_path, yaml)
        hass.states.async_set(
            "light.desk", "on", {"brightness": 75, "colors": [0, 1], "text": "hello"}
        )
        hass.states.async_set("script.demo", "off")
        form, submit = await open_menu(hass, entry, "rclu_entities")
        assert "sensor.fixed" in form["description_placeholders"]["locked"]
        await submit({})
        form = await submit({"entity_id": "light.desk"})
        assert form["data_schema"]({})["main_state"] is True
        assert form["description_placeholders"]["preview"] == "true"
        assert [x["value"] for x in form["data_schema"].schema["attributes"].config["options"]] == [
            "brightness"
        ]
        form = await submit({"attributes": ["brightness"]})
        values = form["data_schema"]({})
        assert set(values.values()) == {"desk", "desk_brightness"}
        assert (await submit({**values, "main_state": "fixed"}))["errors"]
        assert (await submit({**values, "main_state": "desk_brightness"}))["errors"]
        assert (await submit(values))["type"] == "create_entry"
        options = entry.options["rclu"]
        assert "fixed" not in options["exposed_entities"]
        assert (
            await dispatch(
                hass, effective(hass.data[SETTINGS], options), "Bench", ["G", "desk_brightness"]
            )
        )[0] == "75"
        form, submit = await open_menu(hass, entry, "rclu_entities")
        assert (await submit({"existing": "desk", "remove": True}))["type"] == "create_entry"
        assert list(entry.options["rclu"]["exposed_entities"]) == ["desk_brightness"]
        form, submit = await open_menu(hass, entry, "rclu_scripts")
        assert "script.night" in form["description_placeholders"]["locked"]
        form = await submit({})
        assert form["data_schema"].schema["script"].config["domain"] == ["script"]
        form = await submit({"script": "script.demo"})
        assert form["step_id"] == "rclu_script"
        assert (await submit({"alias": "night"}))["errors"]
        assert (await submit({"alias": "run", "arguments": ["dup", "dup"]}))["errors"]
        result = await submit(
            {"alias": "run", "arguments": ["level", "room"], "response_key": "ok"}
        )
        assert result["type"] == "create_entry"
        assert entry.options["rclu"]["actions"] == {
            "run": {"script": "script.demo", "arguments": ["level", "room"], "response_key": "ok"}
        }
        await hass.async_stop()

    asyncio.run(run())


def test_events_flow(tmp_path):
    async def run():
        yaml = {"subscriptions": {"Bench": [ROW]}}
        hass, entry = await setup(tmp_path, yaml)
        (tmp_path / "module_bench.xml").write_text(
            XML.replace("</events>", '<event address="5" name="OnStart"/></events>')
        )
        form, submit = await open_menu(hass, entry, "rclu_events")
        assert "OnStop" in form["description_placeholders"]["overview"]
        with patch(
            "custom_components.homeassistant_grenton.rclu.flow.load_project",
            AsyncMock(return_value=(SOURCE, REPORT)),
        ):
            progress = await submit({"controller": "Bench"})
            assert progress["type"] == "progress"
            await hass.async_block_till_done(wait_background_tasks=True)
            form = await submit()
        assert form["step_id"] == "rclu_objects"
        form = await submit({"objects": ["Blind"]})
        assert "OnStop" in form["description_placeholders"]["locked"]
        assert form["data_schema"]({"events": ["OnStart"]})
        with pytest.raises(vol.Invalid):
            form["data_schema"]({"events": ["OnStop"]})
        form = await submit({"events": ["OnStart"]})
        assert form["step_id"] == "rclu_event_fields"
        assert (await submit({"OnStart": ["Position"]}))["type"] == "create_entry"
        assert entry.options["rclu"] == {"subscriptions": {"Bench": [{**ROW, "event": "OnStart"}]}}
        form, submit = await open_menu(hass, entry, "rclu_events")
        assert (await submit({"remove_events": ["Bench/0"]}))["type"] == "create_entry"
        assert entry.options["rclu"] == {}
        await hass.async_stop()

    asyncio.run(run())


def test_live_edit(tmp_path):
    async def run():
        ui = {"enabled": True, "auto_start": False, "listen_ip": HOST, "controllers": ["Bench"]}
        hass, entry = await setup(tmp_path, ui=ui)
        await async_attach(hass, entry)
        track_options(entry)
        listener = entry.runtime_data.rclu_listener
        endpoint = listener.endpoint = Mock()

        async def change(options):
            hass.config_entries.async_update_entry(entry, options={"rclu": options})
            await hass.async_block_till_done()

        with patch.object(hass.config_entries, "async_schedule_reload") as reload:
            await change({**ui, "exposed_entities": {"demo": {"entity_id": "sensor.demo"}}})
            assert "demo" in listener.settings["exposed_entities"]
            endpoint.refresh_subscription.assert_not_called()
            await change({**ui, "subscriptions": {"Bench": [ROW]}})
            endpoint.refresh_subscription.assert_called_once_with("192.0.2.1")
            reload.assert_not_called()
            await change({**ui, "enabled": False})
            reload.assert_called_once_with(entry.entry_id)
            assert listener.closed
        await entry._async_process_on_unload(hass)
        await hass.async_stop()

    asyncio.run(run())


def test_object_search_and_bulk_edits(tmp_path):
    from custom_components.homeassistant_grenton.rclu.subscriptions import EventObject

    async def run():
        hass, entry = await setup(tmp_path, ui={"controllers": ["Bench"]})
        src = SimpleNamespace(clu_id="clu1", object_name="DIN1")
        entity = SimpleNamespace(entity_id="binary_sensor.wall_key", read_sources=[src])
        entry.runtime_data.physical_entities.extend([entity, entity])
        hass.states.async_set(entity.entity_id, "off", {"friendly_name": "Desk switch"})
        objects = {
            "DIN1": EventObject("Input 1", {"OnClick": 6, "OnHold": 7}, {"Value": 0}),
            "DIN2": EventObject("Input 2", {"OnClick": 6, "OnHold": 7}, {"Value": 0}),
            "Blind": EventObject("Shade", {"OnStop": 4}, {"Position": 7}),
        }
        _, submit = await open_menu(hass, entry, "rclu_events")
        with (
            patch(
                "custom_components.homeassistant_grenton.rclu.flow.load_project",
                AsyncMock(return_value=(SOURCE, REPORT)),
            ),
            patch(
                "custom_components.homeassistant_grenton.rclu.flow.event_objects",
                return_value=objects,
            ),
        ):
            await submit({"controller": "Bench"})
            await hass.async_block_till_done(wait_background_tasks=True)
            form = await submit()
        items = form["data_schema"].schema["objects"].config["options"]
        assert len(items) == 3
        assert items[0]["label"].count(entity.entity_id) == 1
        assert "Desk switch" in items[0]["label"]
        assert (await submit({"objects": ["DIN1", "Blind"]}))["errors"][
            "base"
        ] == "rclu_incompatible"
        await submit({"objects": ["DIN1", "DIN2"]})
        await submit({"events": ["OnClick", "OnHold"]})
        assert (await submit({"OnClick": ["Value"]}))["type"] == "create_entry"
        assert entry.options["rclu"]["subscriptions"]["Bench"] == [
            {"object": obj, "event": event, "attributes": ["Value"] if event == "OnClick" else []}
            for obj in ["DIN1", "DIN2"]
            for event in ["OnClick", "OnHold"]
        ]
        _, submit = await open_menu(hass, entry, "rclu_events")
        assert (await submit({"remove_events": [f"Bench/{i}" for i in range(4)]}))[
            "type"
        ] == "create_entry"
        assert entry.options["rclu"]["subscriptions"] == {"Bench": []}
        await hass.async_stop()

    asyncio.run(run())


def test_yaml_takeover_does_not_restore_stale_permissions(tmp_path):
    async def run():
        yaml = {
            "enabled": False,
            "subscriptions": {"Bench": None},
            "actions": {"run": {"script": "script.new"}},
        }
        ui = {
            "enabled": True,
            "listen_ip": HOST,
            "controllers": ["Bench"],
            "subscriptions": {"Bench": [ROW]},
            "actions": {"run": {"script": "script.old"}},
        }
        hass, entry = await setup(tmp_path, yaml=yaml, ui=ui)
        await async_attach(hass, entry)
        assert not entry.runtime_data.rclu_listener
        assert entry.options["rclu"] == {"listen_ip": HOST}
        form, _ = await open_menu(hass, entry, "rclu_general")
        assert "enabled" not in form["data_schema"].schema
        assert "controllers" not in form["data_schema"].schema
        form, _ = await open_menu(hass, entry, "rclu_events")
        assert "null" in form["description_placeholders"]["overview"]
        assert not form["data_schema"].schema
        hass.data[SETTINGS] = {}
        await async_attach(hass, entry)
        assert not entry.runtime_data.rclu_listener
        await hass.async_stop()

    asyncio.run(run())


def test_default_entity_and_script_forms(tmp_path):
    async def run():
        hass, entry = await setup(tmp_path)
        hass.states.async_set("climate.bench", "heat", {"temperature": 22})
        hass.states.async_set("script.all", "off")
        hass.states.async_set("script.scene", "off")
        form, submit = await open_menu(hass, entry, "rclu_entities")
        assert form["step_id"] == "rclu_target"
        form = await submit({"entity_id": "climate.bench"})
        assert form["description_placeholders"]["preview"] == "nil"
        form = await submit({"main_state": False, "attributes": ["temperature"]})
        assert (await submit({}))["type"] == "create_entry"
        assert entry.options["rclu"]["exposed_entities"] == {
            "bench_temperature": {"entity_id": "climate.bench", "attribute": "temperature"}
        }
        form, submit = await open_menu(hass, entry, "rclu_scripts")
        with pytest.raises(vol.Invalid):
            form["data_schema"]({"script": "climate.bench"})
        with pytest.raises(vol.Invalid):
            form["data_schema"]({"script": "script.all"})
        with patch(
            "custom_components.homeassistant_grenton.rclu.flow.async_get_cached_service_description",
            return_value={"fields": {"level": {}}},
        ):
            form = await submit({"script": "script.scene"})
        assert form["data_schema"].schema["arguments"].config["options"] == ["level"]
        await submit({})
        assert entry.options["rclu"]["actions"]["scene"] == {
            "script": "script.scene",
            "arguments": [],
        }
        await hass.async_stop()

    asyncio.run(run())


def test_enable_from_ui_and_preserve_unrelated_options(tmp_path):
    async def run():
        hass, entry = await setup(tmp_path)
        track_options(entry)
        with patch.object(hass.config_entries, "async_schedule_reload") as reload:
            form, submit = await open_menu(hass, entry, "rclu_general")
            assert form["data_schema"]({})["enabled"] is False
            for key in ("tcp_port", "udp_port"):
                assert key not in form["data_schema"].schema
                with pytest.raises(vol.Invalid):
                    form["data_schema"]({key: 2345})
            settings = {"enabled": True, "listen_ip": HOST, "controllers": ["Bench"]}
            invalid = await submit({**settings, "listen_ip": "0.0.0.0"})
            assert invalid["errors"]["base"] == "rclu_settings"
            assert "rclu" not in entry.options
            assert (await submit(settings))["type"] == "create_entry"
            await hass.async_block_till_done()
            reload.assert_called_once_with(entry.entry_id)
            assert entry.options["firmware_schedule"] == {"catalog_interval": "off"}
            assert hass.data[SETTINGS] == {}
        await entry._async_process_on_unload(hass)
        await hass.async_stop()

    asyncio.run(run())


def test_edit_alias_and_reject_stale_form(tmp_path):
    async def run():
        ui = {"exposed_entities": {"desk": {"entity_id": "light.desk"}}}
        hass, entry = await setup(tmp_path, ui=ui)
        hass.states.async_set("light.desk", "off")
        _, first = await open_menu(hass, entry, "rclu_entities")
        _, second = await open_menu(hass, entry, "rclu_entities")
        await first({"existing": "desk"})
        await first({"entity_id": "light.desk"})
        await first({})
        assert (await first({"main_state": "renamed"}))["type"] == "create_entry"
        assert (await second({"existing": "desk", "remove": True}))["reason"] == "rclu_changed"
        assert entry.options["rclu"]["exposed_entities"] == {"renamed": {"entity_id": "light.desk"}}
        await hass.async_stop()

    asyncio.run(run())
