"""HA-managed RCLU subscriptions, including reconnects and interrupted startup."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import probatio as vol
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send
from test_clu_scripts import make_entry

from custom_components.homeassistant_grenton.discovery import (
    physical,
    project_inventory,
)
from custom_components.homeassistant_grenton.discovery.inventory import (
    ControllerInventory,
    async_controller_inventory,
    async_refresh_device_inventory,
    cached_device_discovery,
)
from custom_components.homeassistant_grenton.discovery.physical import (
    CluInventoryScan,
    PhysicalDiscovery,
    module_identifier,
)
from custom_components.homeassistant_grenton.domain import native_discovery
from custom_components.homeassistant_grenton.domain.clu import GrentonClu
from custom_components.homeassistant_grenton.domain.module_inventory import (
    parse_module_inventory,
)
from custom_components.homeassistant_grenton.domain.native_discovery import read_project
from custom_components.homeassistant_grenton.integration_config import RuntimeData
from custom_components.homeassistant_grenton.interface_updates import CatalogStatus
from custom_components.homeassistant_grenton.rclu import subscriptions as sub
from custom_components.homeassistant_grenton.rclu.config import CONFIG_SCHEMA
from custom_components.homeassistant_grenton.rclu.inventory import (
    EventInventory,
    async_event_inventory,
)
from custom_components.homeassistant_grenton.restarts import clu_restart_signal

HOST = "127.0.0.1"
TOKEN = "v1_0000111122223333"
ROW = {"object": "Blind", "event": "OnStop", "attributes": ["Position"]}
SOURCE = b'mm_123 = OBJECT:new(2, 123, 30, "abcd")\nBlind = OBJECT:new(24, mm_123, 0, "Blind")\n'
REPORT = {
    "sn": "45",
    "tfbusDevices": [{"sn": 123, "hwType": 30, "hwVer": 1, "fwType": 2, "fwApiVer": 2}],
}
XML = """<module typeId="1e"><!-- hwVer=0x1 -->
<firmware typeId="02" version="02"><object class="24" count="1" name="DOU"><interface>
<events><event address="4" name="OnStop"/></events>
<features><feature get="true" index="7" name="Position"/>
<feature get="false" index="1" name="Hidden"/></features>
</interface></object></firmware></module>"""
ONE_WIRE_SOURCE = (
    b'mm_101 = OBJECT:new(2, 0x65, 0xff, "abcd")\n'
    b'Probe = OBJECT:new(23, mm_101, 0, "Probe")\n'
    b'-- NAME_IO Floor probe = Probe\n'
)


def settings(rows, name="Bench"):
    return CONFIG_SCHEMA({"grenton": {"rclu": {"subscriptions": {name: rows}}}})[
        "grenton"
    ]["rclu"]


def test_subscription_config():
    assert settings([ROW])["subscriptions"]["Bench"] == [ROW]
    assert settings([])["subscriptions"]["Bench"] == []
    with pytest.raises(vol.Invalid):
        settings([ROW], "127.0.0.2")
    for rows in (
        [ROW, ROW],
        [{**ROW, "event": "a()"}],
        [{**ROW, "attributes": ["x", "x"]}],
        [{**ROW, "attributes": ["x"] * 9}],
    ):
        with pytest.raises(vol.Invalid):
            settings(rows)


def _event_objects(source, report, catalog):
    project = project_inventory.analyze_project_inventory(read_project(source), parse_module_inventory(report), catalog)
    return sub.event_objects(project)


def test_catalog(tmp_path):
    path = tmp_path / "module_new.xml"
    path.write_text(XML)
    objects = _event_objects(SOURCE, REPORT, tmp_path)
    assert objects["Blind"].device_type == "DOU"
    assert sub.bindings([ROW], objects) == [
        '"Blind","OnStop",4,"Position",7'
    ]
    for row in (
        {**ROW, "event": "OnClick"},
        {**ROW, "attributes": ["Hidden"]},
        {**ROW, "object": "Missing"},
    ):
        with pytest.raises(ValueError):
            sub.bindings([row], objects)
    with pytest.raises(ValueError):
        sub.bindings([ROW], _event_objects(SOURCE + SOURCE, REPORT, tmp_path))
    path.write_text(
        XML.replace("</events>", '<event name="OnStop" address="2"/></events>')
    )
    with pytest.raises(ValueError):
        sub.bindings([ROW], _event_objects(SOURCE, REPORT, tmp_path))


def write_one_wire_catalog(tmp_path):
    for family, api in ((0x10, 1), (0x28, 1), (0x28, 2), (0x28, 3)):
        version = "Value" if api == 3 else ""
        events = {
            f"On{version}Change": 0,
            f"On{version}Rise": 1,
            f"On{version}Lower": 2,
            "OnConnect": 4,
            "OnConflicting": 7 + api,
        }
        fields = {"Value": 0, "Threshold": 1, "ChangingIndex": 1 + api}
        if api == 3:
            events["OnOnlyNew"] = 11
            fields["Status"] = 9
        event_xml = "".join(
            f'<event name="{name}" address="{address}"/>' for name, address in events.items()
        )
        field_xml = "".join(
            f'<feature name="{name}" index="{index}" get="true" type="num" '
            f'set="{str(name == "Threshold").lower()}"/>'
            for name, index in fields.items()
        )
        (tmp_path / f"module_one_wire_{family:02x}_{api}.xml").write_text(
            f'<module typeId="ff" name="ONE_WIRE"><!-- hwVer=0x1 -->'
            f'<firmware typeId="{family:02x}" version="{api:02x}">'
            f'<object class="23" count="1" name="ONEW_SENSOR"><interface>'
            f'<events>{event_xml}</events><features>{field_xml}</features>'
            '<methods><method call="set" index="1" name="SetThreshold"/></methods>'
            '</interface></object></firmware></module>'
        )


def test_project_one_wire_sensor_uses_only_slots_shared_across_versions(tmp_path):
    write_one_wire_catalog(tmp_path)
    report = {"tfbusDevices": [], "zwaveDevices": []}
    found = _event_objects(ONE_WIRE_SOURCE, report, tmp_path)
    assert found == {
        "Probe": sub.EventObject(
            "Floor probe",
            {"OnValueChange": 0, "OnValueRise": 1, "OnValueLower": 2, "OnConnect": 4},
            {"Value": 0, "Threshold": 1},
            "ONEW_SENSOR",
        )
    }
    row = {"object": "Probe", "event": "OnValueChange", "attributes": ["Value"]}
    assert sub.bindings([row], found) == [
        '"Probe","OnValueChange",0,"Value",0'
    ]

    report["tfbusDevices"] = [
        {"sn": 101, "hwType": 255, "hwVer": 1, "fwType": 40, "fwApiVer": 1},
    ]
    exact = _event_objects(ONE_WIRE_SOURCE, report, tmp_path)["Probe"]
    assert exact.events == {
        "OnChange": 0, "OnRise": 1, "OnLower": 2, "OnConnect": 4, "OnConflicting": 8,
    }
    assert exact.fields == {"Value": 0, "Threshold": 1, "ChangingIndex": 2}


def test_project_one_wire_sensor_requires_unambiguous_project_and_complete_catalog(tmp_path):
    write_one_wire_catalog(tmp_path)
    for source in (
        ONE_WIRE_SOURCE + b'Other = OBJECT:new(23, mm_101, 0, "Other")\n',
        ONE_WIRE_SOURCE + b'mm_101=OBJECT:new(2, 0x65, 25, "abcd")\n',
        ONE_WIRE_SOURCE + b'mm_00101=OBJECT:new(2, 0x65, 0xff, "abcd")\n',
        ONE_WIRE_SOURCE.replace(b'0x65', b'0x66'),
        ONE_WIRE_SOURCE.replace(b'mm_101', b'mm_0').replace(b'0x65', b'0'),
        ONE_WIRE_SOURCE.replace(b', 0, "Probe"', b', 1, "Probe"'),
    ):
        assert _event_objects(source, {}, tmp_path) == {}
    for report in (
        {"tfbusDevices": [{"sn": "00101", "hwVer": "invalid"}]},
        {"tfbusDevices": [{"sn": 101}], "zwaveDevices": [{"sn": "101"}]},
    ):
        assert _event_objects(ONE_WIRE_SOURCE, report, tmp_path) == {}
    (tmp_path / "module_one_wire_28_3.xml").unlink()
    assert _event_objects(ONE_WIRE_SOURCE, {}, tmp_path) == {}


def test_sync(tmp_path, monkeypatch):
    (tmp_path / "module_new.xml").write_text(XML)
    project = project_inventory.analyze_project_inventory(read_project(SOURCE), parse_module_inventory(REPORT), tmp_path)
    inventory = AsyncMock(return_value=CluInventoryScan(PhysicalDiscovery(), project))
    monkeypatch.setattr(
        "custom_components.homeassistant_grenton.discovery.inventory.async_scan_clu_inventory", inventory
    )
    asyncio.run(exercise(tmp_path, inventory))


async def exercise(tmp_path, inventory):
    hass = HomeAssistant(str(tmp_path))
    calls = []
    replies = []

    async def send(request):
        calls.append(request.payload)
        result = replies.pop(0)
        if result is None:
            return None
        return f"resp:{HOST}:{request.msg_id}:{result}"

    api = SimpleNamespace(
        clu=GrentonClu("bench", "45", "bench", HOST, 1234),
        encryption=None,
        protocol=SimpleNamespace(send_request=send),
    )
    catalog = SimpleNamespace(
        data=CatalogStatus(tmp_path, None), async_load_installed=AsyncMock(return_value=tmp_path)
    )
    inventory_cache = ControllerInventory(hass, catalog, {api.clu.id: api}, {})
    cache = EventInventory(inventory_cache)
    state = sub.SubscriptionState()

    async def run(*values):
        calls.clear()
        assert not replies
        replies.extend(values)
        return await sub.sync(api, [ROW], cache, TOKEN, state)

    version = "0.1.0"
    assert sub.LIBRARY_VERSION == version
    for value in ("nil", "error", "0.1.0-extra"):
        assert await run(value) != "confirmed"
        assert calls == ['getVar("HAIntegrationLibVersion")']
    inventory.assert_not_awaited()
    with pytest.raises(OSError):
        await run(version, "nil", "nil")
    assert all(c.startswith("getVar") for c in calls)
    stage = [version, "nil", version, "nil"]
    with pytest.raises(OSError):
        await run(*stage, "true", "false")
    assert not any('"commit"' in c for c in calls)
    with pytest.raises(OSError):
        await run(*stage, "true", "true", None)
    assert await run(version, TOKEN) == "confirmed"
    assert len(calls) == 2
    inventory.assert_awaited_once()
    # A reboot clears the volatile token while the library version stays identical.
    (tmp_path / "module_new.xml").write_text(
        XML.replace('address="4"', 'address="9"').replace('index="7"', 'index="8"')
    )
    project = project_inventory.analyze_project_inventory(
        read_project(SOURCE), parse_module_inventory(REPORT), tmp_path,
    )
    inventory.return_value = CluInventoryScan(PhysicalDiscovery(), project)
    assert await run(*stage, "true", "true", "true", TOKEN) == "confirmed"
    assert calls[4:7] == [
        f'HAEventSync("begin","{TOKEN}")',
        f'HAEventSync("bind","{TOKEN}","Blind","OnStop",9,"Position",8)',
        f'HAEventSync("commit","{TOKEN}")',
    ]
    assert inventory.await_count == 2
    assert await run(version, TOKEN) == "confirmed"
    assert len(calls) == 2
    assert inventory.await_count == 2

    foreign = "v1_1122334455667788"
    changed = [version, foreign, version, foreign]
    with pytest.raises(OSError):
        await run(*changed, "true", "true", "true", "nil")
    assert inventory.await_count == 3
    assert await run(*changed, "true", "true", "true", TOKEN) == "confirmed"
    assert await run(version, TOKEN) == "confirmed"
    assert not any(c.startswith("HAEventSync") for c in calls)
    assert inventory.await_count == 3
    inventory_cache.close()
    await hass.async_stop()


def test_offline_controller_and_entry_reload_keep_cached_physical_choices(tmp_path, monkeypatch):
    async def exercise_cache():
        hass = HomeAssistant(str(tmp_path))
        catalog = SimpleNamespace(
            data=CatalogStatus(tmp_path, None),
            async_load_installed=AsyncMock(return_value=tmp_path),
            async_ensure_catalog=AsyncMock(return_value=tmp_path),
        )
        api = SimpleNamespace(clu=GrentonClu("bench", "45", "Bench", HOST, 1234), encryption=None)
        entry = make_entry(interface={"clus": []})

        def reattach():
            entry.runtime_data = RuntimeData(
                SimpleNamespace(_apis={api.clu.id: api}), [], interface_catalog=catalog,
            )
            return async_controller_inventory(hass, entry)

        module = {"clu_id": api.clu.id, "bus": "TF-BUS"}
        complete_buses = {api.clu.id: frozenset({"TF-BUS"})}
        scan = AsyncMock(side_effect=[
            CluInventoryScan(PhysicalDiscovery(modules={"blind": module}, complete_buses=complete_buses), None),
            CluInventoryScan(PhysicalDiscovery(warning="physical_controller_unavailable"), None),
            CluInventoryScan(PhysicalDiscovery(complete_buses=complete_buses), None),
        ])
        monkeypatch.setattr(
            "custom_components.homeassistant_grenton.discovery.inventory.async_scan_clu_inventory", scan
        )

        reattach()
        first = await async_refresh_device_inventory(hass, entry, {})
        assert first.modules == {"blind": module}
        assert first.complete_buses == complete_buses

        await entry._async_process_on_unload(hass)
        reattach()
        reopened = cached_device_discovery(entry)
        assert reopened.modules == first.modules
        assert not reopened.complete_buses

        offline = await async_refresh_device_inventory(hass, entry, {})
        assert offline.warning == "physical_controller_unavailable"
        assert offline.modules == first.modules
        assert not offline.complete_buses

        variables = {"bench": {"sn": "45", "variables": {"Enabled": "boolean"}}}
        read_variables = AsyncMock(return_value=variables)
        monkeypatch.setattr(
            "custom_components.homeassistant_grenton.discovery.inventory.async_collect_clu_variables",
            read_variables,
        )
        catalog.async_ensure_catalog.side_effect = OSError("Catalog offline")
        no_catalog = await async_refresh_device_inventory(hass, entry, {})
        assert no_catalog.warning == "physical_catalog_unavailable"
        assert no_catalog.modules == first.modules
        assert no_catalog.variables == variables
        read_variables.assert_awaited_once_with(hass, entry.data["interface"], {})
        assert scan.await_count == 2
        catalog.async_ensure_catalog.side_effect = None

        absent = await async_refresh_device_inventory(hass, entry, {})
        assert not absent.modules
        assert absent.complete_buses == complete_buses
        await entry._async_process_on_unload(hass)
        await hass.async_stop()

    asyncio.run(exercise_cache())


def test_event_inventory_reuses_physical_prefetch_and_reloads_after_restart(tmp_path, monkeypatch):
    (tmp_path / "module_new.xml").write_text(XML.replace(
        "</firmware>",
        '<object class="25" count="1" name="BUTTON"><interface>'
        '<events><event address="6" name="OnClick"/></events>'
        '</interface></object></firmware>',
    ))
    source = SOURCE + (
        b'mm_124 = OBJECT:new(2, 124, 30, "abcd")\n'
        b'Button = OBJECT:new(25, mm_124, 0, "Button")\n'
        b'_type = {}\n_type["Occupied"] = "boolean"\n'
    )
    module, = REPORT["tfbusDevices"]
    report = {**REPORT, "tfbusDevices": [module, {**module, "sn": 124}]}

    async def exercise_cache():
        hass = HomeAssistant(str(tmp_path))
        ensured = asyncio.Event()

        async def ensure_catalog():
            ensured.set()
            return tmp_path

        catalog = SimpleNamespace(
            data=CatalogStatus(tmp_path, None),
            async_load_installed=AsyncMock(return_value=tmp_path),
            async_ensure_catalog=ensure_catalog,
        )
        api = SimpleNamespace(clu=GrentonClu("bench", "45", "Bench", HOST, 1234), encryption=None)
        entry = make_entry(interface={"clus": []})
        entry.runtime_data = RuntimeData(
            SimpleNamespace(_apis={api.clu.id: api}), [], interface_catalog=catalog,
        )
        started = asyncio.Event()
        release = asyncio.Event()

        async def download(_clu, _encryption):
            started.set()
            await release.wait()
            return report

        read_report = AsyncMock(side_effect=download)
        read_source = AsyncMock(return_value=source)
        parse_report = Mock(wraps=parse_module_inventory)
        parse_source = Mock(wraps=native_discovery.active_source_lines)
        load_catalog = Mock(wraps=project_inventory.module_catalog)
        monkeypatch.setattr(physical, "read_controller_inventory", read_report)
        monkeypatch.setattr(physical, "async_read_clu_project", read_source)
        monkeypatch.setattr(physical, "parse_module_inventory", parse_report)
        monkeypatch.setattr(native_discovery, "active_source_lines", parse_source)
        monkeypatch.setattr(project_inventory, "module_catalog", load_catalog)
        shared = async_controller_inventory(hass, entry)
        shared.prefetch()
        cache = async_event_inventory(hass, entry)
        await asyncio.wait_for(started.wait(), 1)
        assert cached_device_discovery(entry).in_progress
        cancelled = asyncio.create_task(cache.async_objects(api))
        waiting = asyncio.create_task(cache.async_objects(api))
        cancelled_manual = asyncio.create_task(async_refresh_device_inventory(hass, entry, {}))
        manual = asyncio.create_task(async_refresh_device_inventory(hass, entry, {}))
        await asyncio.wait_for(ensured.wait(), 1)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        cancelled_manual.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled_manual
        release.set()
        first = await asyncio.wait_for(waiting, 1)
        refreshed = await asyncio.wait_for(manual, 1)
        assert not refreshed.in_progress
        assert refreshed.complete_buses == {api.clu.id: {"TF-BUS", "1-Wire"}}
        assert set(refreshed.modules) == {module_identifier(api.clu.id, "TF-BUS", "123")}
        assert refreshed.variables[api.clu.id] == {"sn": "45", "variables": {"Occupied": "boolean"}}
        assert set(first) == {"Blind", "Button"}
        assert first["Button"].events == {"OnClick": 6}
        assert first["Button"].fields == {}
        assert await cache.async_objects(api) is first
        read_report.assert_awaited_once_with(api.clu, api.encryption)
        read_source.assert_awaited_once_with(api.clu, api.encryption)
        parse_report.assert_called_once_with(report)
        parse_source.assert_called_once_with(source)
        assert load_catalog.call_count == 1

        read_source.return_value = source + b'_type["Occupied"] = "number"\n'
        async_dispatcher_send(hass, clu_restart_signal(entry.entry_id), api.clu.id)
        assert cache.cached(api) is None
        second = await cache.async_objects(api)
        assert second == first
        assert second is not first
        restarted = cached_device_discovery(entry)
        assert restarted.modules == refreshed.modules
        assert restarted.variables == {}
        assert read_report.await_count == read_source.await_count == 2
        assert parse_report.call_count == parse_source.call_count == load_catalog.call_count == 2
        await entry._async_process_on_unload(hass)
        await hass.async_stop()

    asyncio.run(exercise_cache())


def test_listener_restart_monitor(tmp_path, monkeypatch):
    from custom_components.homeassistant_grenton.rclu.listener import Endpoint

    async def monitor():
        hass = HomeAssistant(str(tmp_path))
        log = []
        calls = []
        checked = asyncio.Event()

        async def sample(api, rows, inventory, token, state):
            calls.append((token, state))
            checked.set()
            return "waiting" if len(calls) == 1 else "confirmed"

        monkeypatch.setattr(
            "custom_components.homeassistant_grenton.rclu.subscriptions.sync", sample
        )

        listener = SimpleNamespace(
            hass=hass,
            settings=settings([ROW]),
            inventory=None,
            subscription_states={},
            apis={HOST: SimpleNamespace(clu=SimpleNamespace(name="Bench", port=1234))},
            status=SimpleNamespace(stats={}, record=log.append),
        )
        endpoint = Endpoint(listener)
        endpoint.start_subscriptions()
        (task,) = endpoint.registrations.values()
        await asyncio.wait_for(checked.wait(), 1)
        checked.clear()
        endpoint.writers[HOST] = SimpleNamespace(close=lambda: None)
        endpoint._connection(HOST, "connected")
        await asyncio.wait_for(checked.wait(), 1)
        assert len(calls) == 2 and calls[0] == calls[1]
        assert log[-1].endswith("confirmed")
        checked.clear()
        endpoint.refresh_subscription(HOST)
        await asyncio.wait_for(checked.wait(), 1)
        assert calls[2][0] != calls[1][0]
        assert calls[2][1] is calls[1][1]
        (replacement,) = endpoint.registrations.values()
        endpoint.close()
        await asyncio.gather(task, replacement, return_exceptions=True)
        assert task.cancelled()
        assert replacement.cancelled()
        await hass.async_stop()

    asyncio.run(monitor())
