"""Physical module discovery, selection, and catalog-backed controls."""

import asyncio
import io
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from zipfile import ZipFile

import pytest
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import EntityCategory
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from test_clu_scripts import make_entry, make_hass
from test_clu_state import make_clu
from test_object_manager_api import import_interface

from custom_components.homeassistant_grenton.config_flow import GrentonConfigFlow
from custom_components.homeassistant_grenton.domain.entities.native_attributes import (
    NativeBinaryAttribute,
    NativeNumber,
    NativeReadout,
    NativeSelect,
    NativeSwitch,
)
from custom_components.homeassistant_grenton.domain.native_discovery import catalog_objects, native_object
from custom_components.homeassistant_grenton.entity_groups import PHYSICAL
from custom_components.homeassistant_grenton.interface_updates import async_get_interface_catalog
from custom_components.homeassistant_grenton.physical_discovery import (
    CONF_PHYSICAL_MODULES,
    PhysicalDiscovery,
    async_discover_physical_devices,
)
from custom_components.homeassistant_grenton.physical_entities import (
    async_register_native_modules,
    load_native_definitions,
    native_entities,
)
from custom_components.homeassistant_grenton.physical_flow import GrentonPhysicalDevicesFlow, PhysicalDeviceSelection
from custom_components.homeassistant_grenton.update import GrentonInterfaceCatalogUpdate

MODEL = "IO_MODULE_DIN_8"
CATALOG = '''<module name="IO_MODULE_DIN_8" typeId="1e">
  <!-- hwVer=0x1 -->
  <firmware typeId="2" version="2">
    <object class="4" count="8" name="DOUT">
      <interface><features>
        <feature index="0" name="Value" unit="bool" type="num" get="true" set="true"/>
        <feature index="1" name="Mode" enum="0,1,2" type="num" get="true" set="true">
          <enum name="Manual" value="1"/>
        </feature>
        <feature index="2" name="Unverified" unit="bool" type="num" get="true" set="true"/>
      </features><methods>
        <method call="set" index="0" name="SetValue"><param type="num"/></method>
        <method call="set" index="1" name="SetMode"><param type="num"/></method>
        <method call="execute" index="3" name="Reset"><param type="num"/></method>
      </methods></interface>
    </object>
    <object class="3" count="8" name="DIN">
      <interface><features>
        <feature index="0" name="Value" unit="bool" type="num" get="true" set="false"/>
        <feature index="1" name="Delay" range="0-500" unit="ms" type="num" get="true" set="true"/>
        <feature index="2" name="Temperature" unit="°C" type="num" get="true" set="false"/>
      </features><methods>
        <method call="set" index="1" name="SetDelay"><param type="num" range="0-200"/></method>
      </methods></interface>
    </object>
  </firmware>
</module>'''
SOURCE = b'''mm_330010841 = OBJECT:new(2, 330010841, 0x1e, "13ab90d9")
DOU6424 = OBJECT:new(4, mm_330010841, 4, "DOU6424")
DIN2478 = OBJECT:new(3, mm_330010841, 4, "DIN2478")
-- NAME_IO Kitchen lights=DOU6424
--[[
DOU7000 = OBJECT:new(4, mm_330010841, 0, "DOU7000")
]]
'''


def interface_data():
    return {
        **import_interface(),
        "clus": [{
            "id": "clu1", "serialNumber": "221000921", "name": "Main CLU", "ip": "192.0.2.1",
            "port": 1234, "connectionType": "LOCAL_ONLY",
        }],
    }


def test_discovery_joins_inventory_and_project_and_builds_native_entities(tmp_path):
    async def run():
        entry = make_entry()
        hass = await make_hass(tmp_path, [entry])
        clu = make_clu("clu1")
        (tmp_path / "module_test.xml").write_text(CATALOG)
        report = {
            "sn": clu.serial_number, "hwType": 19, "hwVer": 1, "fwType": 3,
            "fwApiVer": 515, "fwVer": "5.15.24-2635",
            "tfbusDevices": [{
                "sn": 330010841, "hwType": 30, "hwVer": 1, "fwType": 2,
                "fwApiVer": 2, "fwVer": "2.0.2", "status": "OK",
            }],
        }
        with (
            patch.object(async_get_interface_catalog(hass), "async_ensure_catalog", AsyncMock(return_value=tmp_path)),
            patch("custom_components.homeassistant_grenton.physical_discovery.read_controller_inventory", AsyncMock(return_value=report)) as inventory,
            patch("custom_components.homeassistant_grenton.physical_discovery.download_file", AsyncMock(return_value=SOURCE)) as project,
        ):
            discovered = await async_discover_physical_devices(hass, interface_data())
        inventory.assert_awaited_once()
        project.assert_awaited_once()
        assert project.await_args.args[2] == r"a:\OM.LUA"
        assert discovered.warning is None and discovered.profiles["clu1"]["fwApiVer"] == 515

        key, record = next(iter(discovered.modules.items()))
        assert record["model"] == MODEL
        assert [obj["id"] for obj in record["objects"]] == ["DOU6424", "DIN2478"]
        assert PhysicalDeviceSelection(discovered).validate({}) == {}
        selection = PhysicalDeviceSelection(discovered).validate({CONF_PHYSICAL_MODULES: [key]})
        modules, controllers = load_native_definitions(tmp_path, selection, {})
        native = modules[key]
        assert MODEL in native.device_info().name
        assert native.device_info().model == "TF-BUS"
        assert native.diagnostics()["interfaces"][0]["methods"][-1]["name"] == "Reset"

        coordinator = Mock(last_update_success=True)
        coordinator.get_value_for_component.return_value = 1
        coordinator.execute_action = AsyncMock()
        coordinator.async_refresh_clu_state = AsyncMock(return_value=True)
        entities = native_entities(coordinator, [clu], [], modules, controllers)
        switch = next(entity for entity in entities if isinstance(entity, NativeSwitch))
        setting = next(entity for entity in entities if isinstance(entity, NativeNumber))
        options = next(entity for entity in entities if isinstance(entity, NativeSelect))
        assert switch.entity_registry_enabled_default
        assert setting.entity_category == EntityCategory.CONFIG and setting.native_max_value == 200
        assert not setting.entity_registry_enabled_default
        assert options.options == ["0", "Manual", "2"] and options.current_option == "Manual"
        assert sum(isinstance(entity, NativeBinaryAttribute) for entity in entities) == 2
        assert any(isinstance(entity, NativeReadout) for entity in entities)
        with pytest.raises(ServiceValidationError):
            await setting.async_set_native_value(201)
        coordinator.execute_action.assert_not_awaited()
        await switch.async_turn_on()
        action = coordinator.execute_action.await_args.args[0]
        assert (action.object_name, action.index, action.lua_value) == ("DOU6424", "0", "1")

        devices = dr.async_get(hass)
        async_register_native_modules(hass, entry.entry_id, None, [clu], modules, managed=True)
        device = devices.async_get_device_by_identifier(("grenton", key), entry.entry_id)
        assert device.via_device_id is not None
        assert device.disabled_by is None
        deselected = PhysicalDeviceSelection(discovered, selection).validate({CONF_PHYSICAL_MODULES: []})
        disabled_modules, _ = load_native_definitions(tmp_path, deselected, {})
        async_register_native_modules(hass, entry.entry_id, None, [clu], disabled_modules, managed=True)
        assert devices.async_get(device.id).disabled_by == dr.DeviceEntryDisabler.INTEGRATION
        coordinator.register_component_state.reset_mock()
        native_entities(coordinator, [clu], [], disabled_modules, {})
        coordinator.register_component_state.assert_not_called()
        async_register_native_modules(hass, entry.entry_id, None, [clu], modules, managed=True)
        assert devices.async_get(device.id).disabled_by is None
        await hass.async_stop()

    asyncio.run(run())


def test_offline_setup_warns_and_allows_widget_setup(tmp_path):
    async def run():
        hass = await make_hass(tmp_path, [])
        hass.config_entries.flow = SimpleNamespace(async_progress_by_handler=Mock(return_value=[]))
        hass.config_entries.async_entry_for_domain_unique_id = Mock(return_value=None)
        flow = GrentonConfigFlow()
        flow.hass = hass
        flow.handler = "grenton"
        flow.context = {"source": "user"}
        with (
            patch.object(flow, "_validate_and_fetch", AsyncMock(return_value={"interface": interface_data()})),
            patch.object(async_get_interface_catalog(hass), "async_ensure_catalog", AsyncMock(side_effect=TimeoutError)),
            patch("custom_components.homeassistant_grenton.physical_discovery.read_controller_inventory", AsyncMock()) as inventory,
            patch("custom_components.homeassistant_grenton.config_flow.collect_setup_inventory", AsyncMock(return_value={})),
            patch("custom_components.homeassistant_grenton.config_flow.async_physical_title", AsyncMock(return_value="Physical devices")),
        ):
            form = await flow.async_step_user({"pin": "1234"})
            assert form["step_id"] == PHYSICAL
            assert form["errors"] == {"base": "physical_catalog_unavailable"}
            assert form["data_schema"]({}) == {}
            inventory.assert_not_awaited()
            result = await flow.async_step_physical_devices({})
        assert result["type"] == "create_entry"
        assert result["subentries"][0]["data"] == {CONF_PHYSICAL_MODULES: {}}
        await hass.async_stop()

    asyncio.run(run())


def test_selection_preserves_incomplete_or_missing_modules():
    previous = {"module": {"clu_id": "clu1", "enabled": True, "present": True}}
    incomplete = PhysicalDeviceSelection(PhysicalDiscovery(warning="physical_controller_unavailable"), previous)
    assert incomplete.validate({CONF_PHYSICAL_MODULES: ["module"]}) == previous
    absent = PhysicalDeviceSelection(PhysicalDiscovery(complete_clus={"clu1"}), previous)
    assert not absent.validate({CONF_PHYSICAL_MODULES: ["module"]})["module"]["present"]


@pytest.mark.parametrize("step", ["user", "reconfigure"])
def test_physical_subentry_uses_existing_interface_and_keeps_selection(step):
    async def run():
        entry_data = interface_data()
        saved = {"old": {"bus": "TF-BUS", "serial": "100", "clu_id": "clu1", "enabled": True}}
        subentry = ConfigSubentry(
            data=MappingProxyType({CONF_PHYSICAL_MODULES: saved}),
            subentry_type=PHYSICAL, unique_id=PHYSICAL, title="Physical devices",
        )
        entry = SimpleNamespace(
            entry_id="entry", data={"interface": entry_data},
            subentries={subentry.subentry_id: subentry}, update_listeners=[],
        )
        flow = GrentonPhysicalDevicesFlow()
        manager = SimpleNamespace(
            async_get_known_entry=Mock(return_value=entry), async_update_subentry=Mock(return_value=True),
            async_schedule_reload=Mock(),
        )
        flow.hass = SimpleNamespace(config_entries=manager)
        flow.context = {"source": step, "subentry_id": subentry.subentry_id}
        flow.handler = (entry.entry_id, PHYSICAL)
        flow.flow_id = "physical-flow"
        current = PhysicalDiscovery(
            modules={"new": {"bus": "Z-WAVE", "serial": "200", "clu_id": "clu1"}},
            complete_clus={"clu1"},
        )
        with patch("custom_components.homeassistant_grenton.physical_flow.async_discover_physical_devices", AsyncMock(return_value=current)) as discover:
            run_step = getattr(flow, f"async_step_{step}")
            form = await run_step()
            assert form["data_schema"]({}) == {CONF_PHYSICAL_MODULES: ["old"]}
            assert (await run_step({CONF_PHYSICAL_MODULES: ["new"]}))["reason"] == "reconfigure_successful"
            discover.assert_awaited_once_with(flow.hass, entry_data)
        modules = manager.async_update_subentry.call_args.kwargs["data"][CONF_PHYSICAL_MODULES]
        assert modules["new"]["enabled"]
        assert not modules["old"]["enabled"] and not modules["old"]["present"]
        manager.async_schedule_reload.assert_called_once_with(entry.entry_id)

    asyncio.run(run())


def test_zwave_generic_api_requires_the_same_catalog_product(tmp_path):
    (tmp_path / "module_zwave.xml").write_text('''
<module name="ZWAVE_TEST" typeId="008600030084">
  <firmware typeId="0" version="ff">
    <object class="52" count="2" name="ZWAVE_DOUT"/>
  </firmware>
</module>''')
    signature = (0x008600030084, 2, 0, 7)
    metadata = dict(zip(("hardware_type", "hardware_revision", "firmware_type", "firmware_api"), signature))
    profiles = catalog_objects(tmp_path, [{"bus": "Z-WAVE", **metadata}])
    assert native_object(profiles[signature], {"class": 52, "channel": 1}).model == "ZWAVE_TEST"
    assert not catalog_objects(tmp_path, [{"bus": "Z-WAVE", **metadata, "hardware_type": 0x008600030085}])


def test_catalog_update_checks_without_installing_then_applies_on_request(tmp_path):
    def archive():
        stream = io.BytesIO()
        with ZipFile(stream, "w") as package:
            package.writestr("device-interfaces/module_test.xml", CATALOG)
        return stream.getvalue()

    async def run():
        hass = await make_hass(tmp_path, [])
        entry = make_entry()
        catalog = async_get_interface_catalog(hass)
        assert catalog is async_get_interface_catalog(hass)
        entity = GrentonInterfaceCatalogUpdate(catalog, entry)
        old, new = "device-interfaces-1.0.70-2648.zip", "device-interfaces-1.0.72-2650.zip"
        hass.config_entries.async_entries = Mock(return_value=[
            SimpleNamespace(entry_id=entry.entry_id, state=ConfigEntryState.LOADED),
        ])
        hass.config_entries.async_schedule_reload = Mock()
        with (
            patch("custom_components.homeassistant_grenton.interface_updates.async_get_clientsession"),
            patch("custom_components.homeassistant_grenton.interface_updates.fetch_catalog_name", AsyncMock(side_effect=[old, new, new])),
            patch("custom_components.homeassistant_grenton.interface_updates.fetch_catalog_archive", AsyncMock(return_value=archive())) as fetch,
        ):
            installed = await catalog.async_ensure_catalog()
            assert (installed / "module_test.xml").is_file()
            assert entity.installed_version == entity.latest_version == "1.0.70-2648"
            await catalog.async_refresh()
            assert entity.installed_version == "1.0.70-2648"
            assert entity.latest_version == "1.0.72-2650" and entity.state == "on"
            fetch.assert_awaited_once()
            await entity.async_install(None, False)
            assert entity.installed_version == entity.latest_version == "1.0.72-2650"
            assert entity.state == "off"
        hass.config_entries.async_schedule_reload.assert_called_once_with(entry.entry_id)
        await hass.async_stop()

    asyncio.run(run())
