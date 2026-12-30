"""Physical module discovery, selection, and catalog-backed controls."""

import asyncio
import io
import json
import logging
from datetime import timedelta
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from homeassistant.components.update import UpdateEntityFeature
from homeassistant.config_entries import ConfigEntries, ConfigEntryState, ConfigSubentry
from homeassistant.const import EntityCategory
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import EntityPlatform
from test_clu_scripts import make_entry, make_hass
from test_clu_state import make_clu
from test_object_manager_api import import_interface

from custom_components.homeassistant_grenton.config_flow import GrentonConfigFlow
from custom_components.homeassistant_grenton.diagnostics import async_get_device_diagnostics
from custom_components.homeassistant_grenton.entities.modules.native_attributes import (
    NativeBinaryAttribute,
    NativeNumber,
    NativeReadout,
    NativeSelect,
    NativeSwitch,
    native_attribute_entities,
)
from custom_components.homeassistant_grenton.discovery.project_inventory import analyze_project_inventory
from custom_components.homeassistant_grenton.domain.module_inventory import ModuleInventory
from custom_components.homeassistant_grenton.domain.native_discovery import module_catalog, native_object, read_project
from custom_components.homeassistant_grenton.entity_groups import PHYSICAL
from custom_components.homeassistant_grenton.firmware.inventory import CONF_CLU_INVENTORY
from custom_components.homeassistant_grenton.interface_updates import async_get_interface_catalog
from custom_components.homeassistant_grenton.discovery.physical import (
    CONF_PHYSICAL_MODULES,
    PhysicalDiscovery,
    _bind_modules,
    async_discover_physical_devices,
    module_identifier,
)
from custom_components.homeassistant_grenton.entity_registry import async_register_native_modules
from custom_components.homeassistant_grenton.entities.modules.physical_devices import (
    load_native_definitions,
    native_entities,
)
from custom_components.homeassistant_grenton.physical_flow import (
    CONF_REMOVE_DESELECTED,
    GrentonPhysicalDevicesFlow,
    PhysicalDeviceSelection,
)
from custom_components.homeassistant_grenton.update import (
    GrentonFirmwareUpdate,
    GrentonInterfaceCatalogUpdate,
    async_setup_entry as setup_updates,
)
from custom_components.homeassistant_grenton.discovery.variables import (
    CONF_CLU_VARIABLE_INVENTORY,
    async_collect_clu_variables,
)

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
    <object class="6" count="1" name="MethodsOnly">
      <interface><methods>
        <method call="execute" index="0" name="Reset"/>
      </methods></interface>
    </object>
    <object class="7" count="1" name="ConfigurationOnly">
      <interface><features>
        <feature index="1" name="Mode" type="num" get="true" set="true"/>
      </features></interface>
    </object>
  </firmware>
</module>'''
SOURCE = b'''mm_330010841 = OBJECT:new(2, 330010841, 0x1e, "13ab90d9")
_type = {}
_type["Enabled"] = "boolean"
_type["Temperature"] = "number"
DOU6424 = OBJECT:new(4, mm_330010841, 4, "DOU6424")
DIN2478 = OBJECT:new(3, mm_330010841, 4, "DIN2478")
-- NAME_IO Kitchen lights=DOU6424
--[[
DOU7000 = OBJECT:new(4, mm_330010841, 0, "DOU7000")
_type["Removed"] = "string"
]]
'''


def interface_data():
    return {
        **import_interface(),
        "clus": [{
            "id": "clu1", "serialNumber": "221000001", "name": "Main CLU", "ip": "192.0.2.1",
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
            patch("custom_components.homeassistant_grenton.discovery.physical.read_controller_inventory", AsyncMock(return_value=report)) as inventory,
            patch("custom_components.homeassistant_grenton.discovery.variables.download_file", AsyncMock(return_value=SOURCE)) as project,
        ):
            discovered = await async_discover_physical_devices(hass, interface_data())
        inventory.assert_awaited_once()
        project.assert_awaited_once()
        assert project.await_args.args[2] == r"a:\OM.LUA"
        assert discovered.warning is None and discovered.profiles["clu1"]["fwApiVer"] == 515
        assert discovered.variables == {
            "clu1": {"sn": clu.serial_number, "variables": {"Enabled": "boolean", "Temperature": "number"}},
        }

        key, record = next(iter(discovered.modules.items()))
        assert record["model"] == MODEL
        assert [obj["id"] for obj in record["objects"]] == ["DOU6424", "DIN2478"]
        assert PhysicalDeviceSelection(discovered).validate({}) == {}
        selection = PhysicalDeviceSelection(discovered).validate({CONF_PHYSICAL_MODULES: [key]})
        modules, controllers = load_native_definitions(tmp_path, selection, {})
        native = modules[key]
        assert MODEL in native.device_info().name
        assert native.device_info().model == "TF-BUS"
        diagnostic_entry = SimpleNamespace(
            runtime_data=SimpleNamespace(native_modules=modules),
            subentries={"physical": SimpleNamespace(
                subentry_type=PHYSICAL, data={CONF_PHYSICAL_MODULES: selection},
            )},
        )
        device = SimpleNamespace(identifiers=native.device_info().identifiers)
        diagnostics = await async_get_device_diagnostics(hass, diagnostic_entry, device)
        assert diagnostics["catalog_match"] is True
        assert diagnostics["object_classes"] == [3, 4]
        assert diagnostics["inventory"] == {
            "bus": "TF-BUS", "model": MODEL, "hardware_type": 30,
            "hardware_revision": 1, "firmware_type": 2, "firmware_api": 2,
            "firmware": "2.0.2",
        }
        assert diagnostics["interfaces"][0]["methods"][-1]["name"] == "Reset"
        output = json.dumps(diagnostics)
        for identifier in ("330010841", clu.id, clu.serial_number, "Kitchen lights", "DOU6424"):
            assert identifier not in output
        diagnostic_entry.runtime_data.native_modules = {}
        unmatched = await async_get_device_diagnostics(hass, diagnostic_entry, device)
        assert unmatched == {**diagnostics, "catalog_match": False, "interfaces": []}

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
        coordinator.get_value_for_component.return_value = True
        assert setting.native_value is None and setting.value is None
        coordinator.get_value_for_component.return_value = 1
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
        async_register_native_modules(hass, entry.entry_id, None, [clu], modules)
        device = devices.async_get_device_by_identifier(("grenton", key), entry.entry_id)
        assert device.via_device_id is not None
        assert (device.manufacturer, device.model_id, device.sw_version, device.hw_version) == (
            "Grenton", MODEL, "2.0.2", "1",
        )
        assert device.disabled_by is None
        deselected = PhysicalDeviceSelection(discovered, selection).validate({CONF_PHYSICAL_MODULES: []})
        disabled_modules, _ = load_native_definitions(tmp_path, deselected, {})
        async_register_native_modules(hass, entry.entry_id, None, [clu], disabled_modules)
        assert devices.async_get(device.id).disabled_by == dr.DeviceEntryDisabler.INTEGRATION
        coordinator.register_component_state.reset_mock()
        native_entities(coordinator, [clu], [], disabled_modules, {})
        coordinator.register_component_state.assert_not_called()
        async_register_native_modules(hass, entry.entry_id, None, [clu], modules)
        assert devices.async_get(device.id).disabled_by is None
        await hass.async_stop()

    asyncio.run(run())


def test_offline_catalog_still_discovers_variables_during_setup(tmp_path):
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
            patch("custom_components.homeassistant_grenton.discovery.physical.read_controller_inventory", AsyncMock()) as inventory,
            patch("custom_components.homeassistant_grenton.discovery.variables.download_file", AsyncMock(return_value=SOURCE)) as project,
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
        project.assert_awaited_once()
        assert result["data"][CONF_CLU_VARIABLE_INVENTORY]["clu1"]["variables"]["Enabled"] == "boolean"
        await hass.async_stop()

    asyncio.run(run())


def test_selection_preserves_incomplete_or_missing_modules():
    module = {
        "clu_id": "clu1", "enabled": True, "present": True, "bus": "TF-BUS", "serial": "100",
        "objects": [{"id": "DOU6424", "class": 4, "channel": 0}],
    }
    previous = {"module": module, "zwave": {**module, "bus": "Z-WAVE", "serial": "200"}}
    expected_defaults = {CONF_PHYSICAL_MODULES: list(previous), CONF_REMOVE_DESELECTED: True}
    incomplete = PhysicalDeviceSelection(PhysicalDiscovery(warning="physical_controller_unavailable"), previous)
    selected = incomplete.form(None, allow_removal=True)["data_schema"]({})
    assert selected == expected_defaults
    assert incomplete.validate(selected) == previous
    absent = PhysicalDeviceSelection(PhysicalDiscovery(complete_buses={"clu1": frozenset({"TF-BUS"})}), previous)
    selected = absent.form(None, allow_removal=True)["data_schema"]({})
    assert selected == expected_defaults
    assert not absent.validate(selected)["module"]["present"]
    assert absent.validate(selected)["zwave"] == previous["zwave"]


def test_rediscovery_uses_new_catalog_descriptors_without_replacing_saved_identity(tmp_path):
    async def run():
        hass = await make_hass(tmp_path, [])
        clu = make_clu("clu1")
        device = {
            "sn": 330010841, "hwType": "30", "hwVer": "01", "fwType": 2,
            "fwApiVer": 2, "fwVer": "2.0.2",
        }
        report = {
            "sn": clu.serial_number, "hwType": 19, "hwVer": 1,
            "fwType": 3, "fwApiVer": 515, "fwVer": "5.15.24-2635",
            "tfbusDevices": [device], "zwaveDevices": [],
        }
        interface = interface_data()
        catalog = async_get_interface_catalog(hass)
        with (
            patch.object(catalog, "async_ensure_catalog", AsyncMock(return_value=tmp_path)),
            patch("custom_components.homeassistant_grenton.discovery.physical.read_controller_inventory", AsyncMock(return_value=report)),
            patch("custom_components.homeassistant_grenton.discovery.variables.download_file", AsyncMock(return_value=SOURCE)),
        ):
            key = module_identifier(clu.id, "TF-BUS", str(device["sn"]))
            without_descriptor = await async_discover_physical_devices(hass, interface)
            assert without_descriptor.unsupported_modules == {key}

            (tmp_path / "module_test.xml").write_text(CATALOG)
            supported = await async_discover_physical_devices(hass, interface)
            assert supported.modules.keys() == {key}
            saved = PhysicalDeviceSelection(supported).validate({CONF_PHYSICAL_MODULES: [key]})
            assert saved[key]["hardware_revision"] == 1

            report["zwaveDevices"] = [device]
            ambiguous = await async_discover_physical_devices(hass, interface, saved)
            assert ambiguous.modules == {}
            assert ambiguous.profiles[clu.id]["modules"] == []
            retained = PhysicalDeviceSelection(ambiguous, saved).validate({CONF_PHYSICAL_MODULES: [key]})
            assert retained[key]["enabled"] and not retained[key]["present"]

            report["zwaveDevices"] = []
            recovered = await async_discover_physical_devices(hass, interface, retained)
            restored = PhysicalDeviceSelection(recovered, retained).validate({CONF_PHYSICAL_MODULES: [key]})
            assert restored[key]["enabled"] and restored[key]["present"]
            assert restored[key]["objects"] == saved[key]["objects"]
        await hass.async_stop()

    asyncio.run(run())


def test_discovery_omits_inventory_only_modules_and_keeps_optional_entities(tmp_path):
    async def run():
        entry = make_entry()
        hass = await make_hass(tmp_path, [entry])
        clu = make_clu("clu1")
        (tmp_path / "module_test.xml").write_text(CATALOG)
        inventory = {
            "sn": clu.serial_number, "hwType": 19, "hwVer": 1, "fwType": 3,
            "fwApiVer": 515, "fwVer": "5.15.24-2635",
            "tfbusDevices": [
                {"sn": serial, "hwType": 30, "hwVer": 1, "fwType": 2, "fwApiVer": api}
                for serial, api in ((100, 2), (101, 2), (102, 3), (103, 2))
            ],
        }
        source = b'''
mm_100 = OBJECT:new(2, 100, 0x1e, "abcd")
CFG100 = OBJECT:new(7, mm_100, 0, "CFG100")
mm_101 = OBJECT:new(2, 101, 0x1e, "abcd")
ACT101 = OBJECT:new(6, mm_101, 0, "ACT101")
mm_102 = OBJECT:new(2, 102, 0x1e, "abcd")
DOU102 = OBJECT:new(4, mm_102, 0, "DOU102")
mm_103 = OBJECT:new(2, 103, 0x1e, "abcd")
'''
        with (
            patch.object(async_get_interface_catalog(hass), "async_ensure_catalog", AsyncMock(return_value=tmp_path)),
            patch("custom_components.homeassistant_grenton.discovery.physical.read_controller_inventory", AsyncMock(return_value=inventory)),
            patch("custom_components.homeassistant_grenton.discovery.variables.download_file", AsyncMock(return_value=source)),
        ):
            discovered = await async_discover_physical_devices(hass, interface_data())

        supported, methods_only, unmatched, empty = [
            module_identifier(clu.id, "TF-BUS", str(serial)) for serial in range(100, 104)
        ]
        assert discovered.modules.keys() == {supported}
        assert discovered.unsupported_modules == {methods_only, unmatched, empty}
        previous = {
            methods_only: {
                **discovered.modules[supported], "serial": "101", "enabled": True,
                "objects": [{"id": "ACT101", "class": 6, "channel": 0, "name": None}],
            },
            empty: {**discovered.modules[supported], "serial": "103", "objects": []},
        }
        selection = PhysicalDeviceSelection(discovered, previous)
        assert selection.candidates.keys() == {supported}
        with (
            patch.object(async_get_interface_catalog(hass), "async_ensure_catalog", AsyncMock(return_value=tmp_path)),
            patch("custom_components.homeassistant_grenton.discovery.physical.read_controller_inventory", AsyncMock(side_effect=TimeoutError)),
            patch("custom_components.homeassistant_grenton.discovery.variables.download_file", AsyncMock(side_effect=TimeoutError)),
        ):
            offline = await async_discover_physical_devices(
                hass, interface_data(), {**previous, **discovered.modules},
            )
        assert offline.warning == "physical_controller_unavailable"
        assert offline.candidates({**previous, **discovered.modules}).keys() == {supported}
        selected = selection.validate({CONF_PHYSICAL_MODULES: [supported]})
        native_modules, controllers = load_native_definitions(tmp_path, {**previous, **selected}, {})
        assert native_modules.keys() == {supported}
        entities = native_entities(Mock(), [clu], [], native_modules, controllers)
        assert len(entities) == 1
        assert not entities[0].entity_registry_enabled_default
        assert entities[0].entity_category == EntityCategory.CONFIG
        async_register_native_modules(hass, entry.entry_id, None, [clu], native_modules)
        devices = dr.async_get(hass)
        assert devices.async_get_device_by_identifier(("grenton", supported), entry.entry_id)
        assert devices.async_get_device_by_identifier(("grenton", empty), entry.entry_id) is None
        await hass.async_stop()

    asyncio.run(run())


def test_variable_inventory_refresh_uses_cached_results_for_unreachable_clus(tmp_path):
    async def run():
        hass = await make_hass(tmp_path, [])
        interface = interface_data()
        interface["clus"].append({
            "id": "gate", "name": "Gate", "serialNumber": "521000002", "ip": "192.0.2.2",
            "port": 1234, "connectionType": "LOCAL_ONLY",
        })
        cached_gate = {"sn": "521000002", "variables": {"Status": "string"}}
        previous = {
            "clu1": {"sn": "221000001", "variables": {"Deleted": "string"}},
            "gate": cached_gate,
        }

        async def download(clu, *args, **kwargs):
            if clu.id == "gate":
                raise TimeoutError
            return SOURCE

        with patch(
            "custom_components.homeassistant_grenton.discovery.variables.download_file",
            AsyncMock(side_effect=download),
        ) as read:
            inventory = await async_collect_clu_variables(hass, interface, previous, refresh=True)
            assert read.await_count == 2
            assert inventory["gate"] == cached_gate
            assert inventory["clu1"]["variables"] == {"Enabled": "boolean", "Temperature": "number"}
            assert await async_collect_clu_variables(hass, interface, inventory) == inventory
            assert read.await_count == 2
        await hass.async_stop()

    asyncio.run(run())


@pytest.mark.parametrize(
    "object_type, feature, writable, controller, category",
    [
        ("DIN", "Value", False, False, None),
        ("POWER_SUPPLY_VOLTAGE", "Value", False, False, EntityCategory.DIAGNOSTIC),
        ("PowerSupplyVoltage", "MinValue", True, False, EntityCategory.CONFIG),
        ("DOUT", "Power", False, False, None),
        ("DOUT", "Load", True, False, EntityCategory.CONFIG),
        ("DOUT", "Load", False, False, None),
        ("AnalogIN", "RawValue", False, False, EntityCategory.DIAGNOSTIC),
        ("ZWAVE_BATTERY", "BatteryLevel", False, False, EntityCategory.DIAGNOSTIC),
        ("ZWAVE_CONFIG", "FailCount", False, False, EntityCategory.DIAGNOSTIC),
        ("WAKE_UP", "LastWakeup", False, False, EntityCategory.DIAGNOSTIC),
        ("ZWAVE_THERMOSTAT", "PointValue", True, False, None),
        ("CLU", "ResetReason", False, True, EntityCategory.DIAGNOSTIC),
        ("CLU", "UseNTP", True, True, EntityCategory.CONFIG),
    ],
)
def test_native_categories_follow_the_object_and_attribute(object_type, feature, writable, controller, category):
    definition = ET.Element("object", name=object_type)
    features = ET.SubElement(ET.SubElement(definition, "interface"), "features")
    ET.SubElement(features, "feature", name=feature, index="0", get="true", set=str(writable).lower(), type="num")
    if object_type == "AnalogIN":
        ET.SubElement(features, "feature", name="Value", index="1", get="true", set="false", type="num")
    readouts = native_attribute_entities(
        Mock(), uid="test", clu_id="clu1", object_name="OBJ1234", label="Test",
        definition=definition, device_info=dr.DeviceInfo(), controller=controller,
    )
    assert readouts[0].entity_category == category


@pytest.mark.parametrize(
    ("unit", "feature_type", "setter_type", "expected_step", "expected_precision"),
    [
        ("V", "num", "num", 0.01, 2),
        ("V", "int", "num", 1, 2),
        ("V", "num", "int", 1, 2),
        ("W", "num", "num", 1, None),
    ],
)
def test_native_voltage_precision(unit, feature_type, setter_type, expected_step, expected_precision):
    definition = ET.fromstring(f"""
        <object name="AnalogOUT">
          <interface>
            <features>
              <feature name="Value" index="0" get="true" set="true" range="0-10" type="{feature_type}" unit="{unit}"/>
              <feature name="RawValue" index="4" get="true" set="false" type="num" unit="{unit}"/>
            </features>
            <methods>
              <method index="0" call="set"><param type="{setter_type}" range="0-10"/></method>
            </methods>
          </interface>
        </object>
    """)
    coordinator = Mock()
    coordinator.get_value_for_component.return_value = 2.345
    attributes = native_attribute_entities(
        coordinator, uid="test", clu_id="clu1", object_name="AOU1234", label="Analog",
        definition=definition, device_info=dr.DeviceInfo(),
    )
    output = next(entity for entity in attributes if isinstance(entity, NativeNumber))
    readout = next(entity for entity in attributes if isinstance(entity, NativeReadout))

    assert output.native_step == expected_step
    assert readout.suggested_display_precision == expected_precision
    assert readout.native_value == 2.345


@pytest.mark.parametrize("step", ["user", "reconfigure"])
@pytest.mark.parametrize("remove_deselected", [False, True])
@pytest.mark.parametrize("eager", [False, True])
def test_physical_subentry_uses_existing_interface_and_applies_selection(tmp_path, step, remove_deselected, eager):
    async def run():
        entry_data = interface_data()
        entry = make_entry(interface=entry_data)
        hass = await make_hass(tmp_path, [])
        hass.config_entries = ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        with patch.object(hass.config_entries, "async_setup", new_callable=AsyncMock):
            await hass.config_entries.async_add(entry)
        clu = make_clu("clu1")
        old_id = module_identifier(clu.id, "TF-BUS", "100")
        kept_id = module_identifier(clu.id, "TF-BUS", "101")
        new_id = module_identifier(clu.id, "Z-WAVE", "200")
        metadata = {
            "clu_id": clu.id, "clu_serial": clu.serial_number,
            "hardware_type": 30, "hardware_revision": 1, "firmware_type": 2, "firmware_api": 2,
        }
        (tmp_path / "module_test.xml").write_text(CATALOG)
        saved = {
            identifier: {
                **metadata, "bus": "TF-BUS", "serial": serial, "enabled": True,
                "objects": [{"id": f"DOU{serial}", "name": None, "class": 4, "channel": 0}],
            }
            for identifier, serial in ((old_id, "100"), (kept_id, "101"))
        }
        subentry = ConfigSubentry(
            data=MappingProxyType({CONF_PHYSICAL_MODULES: saved}),
            subentry_type=PHYSICAL, unique_id=PHYSICAL, title="Physical devices",
        )
        hass.config_entries.async_add_subentry(entry, subentry)
        devices = dr.async_get(hass)
        entities = er.async_get(hass)
        native_modules, _ = load_native_definitions(tmp_path, saved, {})
        async_register_native_modules(hass, entry.entry_id, subentry.subentry_id, [clu], native_modules)
        old_device = devices.async_get_device_by_identifier(("grenton", old_id), entry.entry_id)
        kept_device = devices.async_get_device_by_identifier(("grenton", kept_id), entry.entry_id)
        old_entity = entities.async_get_or_create(
            "sensor", "grenton", f"{old_id}_4_0_0", config_entry=entry,
            config_subentry_id=subentry.subentry_id, device_id=old_device.id,
            disabled_by=er.RegistryEntryDisabler.USER,
        )
        flow = GrentonPhysicalDevicesFlow()
        flow.hass = hass
        flow.context = {"source": step, "subentry_id": subentry.subentry_id}
        flow.handler = (entry.entry_id, PHYSICAL)
        flow.flow_id = "physical-flow"
        current = PhysicalDiscovery(
            modules={
                kept_id: saved[kept_id],
                new_id: {
                    **metadata, "bus": "Z-WAVE", "serial": "200",
                    "objects": [{"id": "DOU200", "name": None, "class": 4, "channel": 0}],
                },
            },
            complete_buses={"clu1": frozenset({"TF-BUS", "Z-WAVE"})},
            profiles={clu.id: {
                "sn": clu.serial_number, "hwType": 19, "hwVer": 1, "fwType": 3,
                "fwApiVer": 515, "fwVer": "5.15.24-2635", "read_at": "2026-11-25T02:00:00+00:00",
            }},
            variables={clu.id: {"sn": clu.serial_number, "variables": {"Enabled": "boolean"}}},
        )
        scan_ready = asyncio.Event()

        async def scan(*_):
            if not eager:
                await scan_ready.wait()
            return current

        with (
            patch("custom_components.homeassistant_grenton.physical_flow.async_refresh_device_inventory", AsyncMock(side_effect=scan)) as discover,
            patch.object(hass.config_entries, "async_schedule_reload") as reload,
        ):
            run_step = getattr(flow, f"async_step_{step}")
            menu = await run_step()
            assert menu["type"] == FlowResultType.MENU
            assert menu["menu_options"] == ["configure_devices", "discover_devices", "clu_read_settings"]
            discover.assert_not_awaited()
            progress = await flow.async_step_discover_devices({"next_step_id": "discover_devices"})
            assert progress["type"] == FlowResultType.SHOW_PROGRESS
            assert progress["progress_task"].done() is eager
            scan_ready.set()
            await progress["progress_task"]
            done = await flow.async_step_discover_devices()
            assert done["type"] == FlowResultType.SHOW_PROGRESS_DONE
            assert done["step_id"] == "select_devices"
            form = await flow.async_step_select_devices()
            assert form["data_schema"]({}) == {
                CONF_PHYSICAL_MODULES: [kept_id, old_id], CONF_REMOVE_DESELECTED: True,
            }
            selector = form["data_schema"].schema[CONF_PHYSICAL_MODULES].config
            assert selector["multiple"] and selector["mode"] == "list"
            assert {option["value"] for option in selector["options"]} == {old_id, kept_id, new_id}
            selection = {CONF_PHYSICAL_MODULES: [kept_id, new_id]}
            if not remove_deselected:
                selection[CONF_REMOVE_DESELECTED] = False
            result = await flow.async_step_select_devices(form["data_schema"](selection))
            assert result["reason"] == "reconfigure_successful"
            discover.assert_awaited_once_with(hass, entry, saved)
            reload.assert_called_once_with(entry.entry_id)
        await hass.async_block_till_done()
        modules = entry.subentries[subentry.subentry_id].data[CONF_PHYSICAL_MODULES]
        assert entry.data[CONF_CLU_VARIABLE_INVENTORY] == current.variables
        assert entry.data[CONF_CLU_INVENTORY] == current.profiles
        native_modules, _ = load_native_definitions(tmp_path, modules, {})
        async_register_native_modules(hass, entry.entry_id, subentry.subentry_id, [clu], native_modules)
        assert modules[kept_id]["enabled"] and modules[new_id]["enabled"]
        assert devices.async_get(kept_device.id).disabled_by is None
        assert devices.async_get(kept_device.via_device_id) is not None
        if remove_deselected:
            assert old_id not in modules
            assert devices.async_get(old_device.id) is None
            assert entities.async_get(old_entity.entity_id) is None
        else:
            assert not modules[old_id]["enabled"] and not modules[old_id]["present"]
            assert devices.async_get(old_device.id).disabled_by == dr.DeviceEntryDisabler.INTEGRATION
            assert entities.async_get(old_entity.entity_id) is not None
        await hass.async_stop()

    asyncio.run(run())


@pytest.mark.parametrize("cache", ["available", "catalog_failed", "missing", "empty", "unsupported"])
def test_configure_physical_devices_uses_cached_selection(tmp_path, cache):
    async def run():
        entry_data = interface_data()
        entry = make_entry(interface=entry_data)
        hass = await make_hass(tmp_path, [])
        hass.config_entries = ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        with patch.object(hass.config_entries, "async_setup", new_callable=AsyncMock):
            await hass.config_entries.async_add(entry)
        old_id = module_identifier("clu1", "TF-BUS", "100")
        new_id = module_identifier("clu1", "TF-BUS", "101")
        old_module = {
            "clu_id": "clu1", "clu_serial": "221000001", "bus": "TF-BUS", "serial": "100",
            "enabled": True, "present": True,
            "objects": [{"id": "DOU100", "name": None, "class": 4, "channel": 0}],
        }
        saved = {} if cache == "empty" else {old_id: old_module}
        subentry = ConfigSubentry(
            data=MappingProxyType({CONF_PHYSICAL_MODULES: saved}),
            subentry_type=PHYSICAL, unique_id=PHYSICAL, title="Physical devices",
        )
        hass.config_entries.async_add_subentry(entry, subentry)
        flow = GrentonPhysicalDevicesFlow()
        flow.hass = hass
        flow.context = {"source": "reconfigure", "subentry_id": subentry.subentry_id}
        flow.handler = (entry.entry_id, PHYSICAL)
        flow.flow_id = "physical-flow"
        inventory = PhysicalDiscovery()
        if cache in {"available", "catalog_failed", "unsupported"}:
            inventory.modules[new_id] = {
                **old_module, "serial": "101", "enabled": False,
                "objects": [{"id": "DOU101", "name": None, "class": 4, "channel": 0}],
            }
            inventory.variables = {"clu1": {"sn": "221000001", "variables": {"Enabled": "boolean"}}}
        if cache == "catalog_failed":
            inventory.warning = "physical_catalog_unavailable"
        if cache == "unsupported":
            inventory.unsupported_modules = {old_id}

        with (
            patch("custom_components.homeassistant_grenton.physical_flow.cached_device_discovery", return_value=inventory) as cached,
            patch("custom_components.homeassistant_grenton.physical_flow.async_refresh_device_inventory", new_callable=AsyncMock) as refresh,
            patch.object(hass.config_entries, "async_schedule_reload"),
        ):
            form = await flow.async_step_configure_devices({"next_step_id": "configure_devices"})
            assert subentry.data[CONF_PHYSICAL_MODULES] == saved
            if cache == "empty":
                assert form["type"] == FlowResultType.ABORT
                assert form["reason"] == "physical_no_cached_devices"
            else:
                assert form["type"] == FlowResultType.FORM
                assert form["step_id"] == "select_devices"
                expected_error = {"base": "physical_cached_catalog_unavailable"} if cache == "catalog_failed" else None
                assert form["errors"] == expected_error
                assert form["data_schema"]({}) == {
                    CONF_PHYSICAL_MODULES: [] if cache == "unsupported" else [old_id],
                    CONF_REMOVE_DESELECTED: True,
                }
                selector = form["data_schema"].schema[CONF_PHYSICAL_MODULES]
                expected_ids = {old_id, *inventory.modules}
                selectable_ids = expected_ids - inventory.unsupported_modules
                assert {option["value"] for option in selector.config["options"]} == selectable_ids
                data = form["data_schema"]({CONF_PHYSICAL_MODULES: sorted(selectable_ids)})
                result = await flow.async_step_select_devices(data)
                assert result["reason"] == "reconfigure_successful"
                assert set(subentry.data[CONF_PHYSICAL_MODULES]) == expected_ids
                assert CONF_CLU_VARIABLE_INVENTORY not in entry.data
            cached.assert_called_once_with(entry)
            refresh.assert_not_awaited()
        await hass.async_stop()

    asyncio.run(run())


@pytest.mark.parametrize(("discovery", "reason"), [
    (PhysicalDiscovery(in_progress=True), "physical_discovery_in_progress"),
    (PhysicalDiscovery(complete_buses={"clu1": frozenset({"TF-BUS"})}), "physical_no_devices_found"),
    (PhysicalDiscovery(warning="physical_controller_unavailable"), "physical_discovery_failed"),
    (PhysicalDiscovery(warning="physical_catalog_unavailable"), "physical_discovery_skipped"),
])
def test_configure_physical_devices_reports_empty_cache_state(tmp_path, discovery, reason):
    async def run():
        entry = make_entry(interface=interface_data())
        hass = await make_hass(tmp_path, [entry])
        hass.config_entries.async_get_known_entry = hass.config_entries.async_get_entry
        flow = GrentonPhysicalDevicesFlow()
        flow.hass = hass
        flow.context = {"source": "user"}
        flow.handler = (entry.entry_id, PHYSICAL)
        with (
            patch("custom_components.homeassistant_grenton.physical_flow.cached_device_discovery", return_value=discovery),
            patch("custom_components.homeassistant_grenton.physical_flow.async_refresh_device_inventory", new_callable=AsyncMock) as refresh,
        ):
            result = await flow.async_step_configure_devices()
            assert result["type"] == FlowResultType.ABORT
            assert result["reason"] == reason
            refresh.assert_not_awaited()
        await hass.async_stop()

    asyncio.run(run())


def test_physical_selection_keeps_devices_saved_by_another_flow(tmp_path):
    async def run():
        entry = make_entry(interface=interface_data())
        hass = await make_hass(tmp_path, [])
        hass.config_entries = ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        with patch.object(hass.config_entries, "async_setup", new_callable=AsyncMock):
            await hass.config_entries.async_add(entry)
        old_id = module_identifier("clu1", "TF-BUS", "100")
        new_id = module_identifier("clu1", "TF-BUS", "101")
        module = {
            "clu_id": "clu1", "bus": "TF-BUS", "serial": "100", "enabled": True,
            "objects": [{"id": "DOU100", "name": None, "class": 4, "channel": 0}],
        }
        saved = {old_id: module}
        subentry = ConfigSubentry(
            data=MappingProxyType({CONF_PHYSICAL_MODULES: saved}),
            subentry_type=PHYSICAL, unique_id=PHYSICAL, title="Physical devices",
        )
        hass.config_entries.async_add_subentry(entry, subentry)
        flow = GrentonPhysicalDevicesFlow()
        flow.hass = hass
        flow.context = {"source": "reconfigure", "subentry_id": subentry.subentry_id}
        flow.handler = (entry.entry_id, PHYSICAL)

        with (
            patch("custom_components.homeassistant_grenton.physical_flow.cached_device_discovery", return_value=PhysicalDiscovery()),
            patch.object(hass.config_entries, "async_schedule_reload") as reload,
        ):
            form = await flow.async_step_configure_devices()
            inputs = form["data_schema"]({})
            assert inputs == {CONF_PHYSICAL_MODULES: [old_id], CONF_REMOVE_DESELECTED: True}
            updated = {**saved, new_id: {**module, "serial": "101"}}
            hass.config_entries.async_update_subentry(entry, subentry, data={CONF_PHYSICAL_MODULES: updated})
            result = await flow.async_step_select_devices(inputs)
            assert result["reason"] == "physical_selection_changed"
            assert subentry.data[CONF_PHYSICAL_MODULES] == updated
            reload.assert_not_called()
        await hass.async_stop()

    asyncio.run(run())


@pytest.mark.parametrize(("outcome", "reason"), [
    ("empty", "physical_no_devices_found"),
    ("catalog", "physical_discovery_skipped"),
    ("cancelled", "physical_discovery_failed"),
    ("failed", "physical_discovery_failed"),
    ("metadata", "physical_discovery_information_saved"),
])
def test_manual_physical_discovery_without_selectable_devices(tmp_path, outcome, reason):
    async def run():
        entry = make_entry(interface=interface_data())
        hass = await make_hass(tmp_path, [])
        hass.config_entries = ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        with patch.object(hass.config_entries, "async_setup", new_callable=AsyncMock):
            await hass.config_entries.async_add(entry)
        flow = GrentonPhysicalDevicesFlow()
        flow.hass = hass
        flow.context = {"source": "user"}
        flow.handler = (entry.entry_id, PHYSICAL)
        variables = {"clu1": {"sn": "221000001", "variables": {"Enabled": "boolean"}}} if outcome == "metadata" else {}
        discovery = PhysicalDiscovery(
            variables=variables,
            warning="physical_catalog_unavailable" if outcome in {"catalog", "metadata"} else None,
        )
        failure = {"cancelled": asyncio.CancelledError, "failed": OSError}.get(outcome)
        with (
            patch("custom_components.homeassistant_grenton.physical_flow.async_refresh_device_inventory",
                  AsyncMock(return_value=discovery, side_effect=failure)),
            patch.object(hass.config_entries, "async_schedule_reload") as reload,
        ):
            progress = await flow.async_step_discover_devices()
            if failure is not None:
                with pytest.raises(failure):
                    await progress["progress_task"]
            else:
                await progress["progress_task"]
            assert (await flow.async_step_discover_devices())["type"] == FlowResultType.SHOW_PROGRESS_DONE
            result = await flow.async_step_select_devices()
            if outcome == "metadata":
                assert result["step_id"] == "discovery_summary"
                assert result["data_schema"]({}) == {}
                assert CONF_CLU_VARIABLE_INVENTORY not in entry.data
                result = await flow.async_step_discovery_summary({})
                assert entry.data[CONF_CLU_VARIABLE_INVENTORY] == variables
                reload.assert_called_once_with(entry.entry_id)
            else:
                reload.assert_not_called()
            assert result["type"] == FlowResultType.ABORT
            assert result["reason"] == reason
            assert not entry.subentries
        await hass.async_stop()

    asyncio.run(run())


@pytest.mark.parametrize("exact", [False, True])
def test_analog_din_api_1_accepts_the_shared_descriptor_for_revision_2(tmp_path, exact):
    descriptor = """<module name="ANALOG_DIN" typeId="19">
      <!-- hwVer=0x1 -->
      <firmware typeId="2" version="1">
        <object class="12" count="7" name="AnalogIN"/>
        <object class="13" count="4" name="AnalogOUT"/>
      </firmware>
    </module>"""
    (tmp_path / "module_analog_shared.xml").write_text(descriptor)
    if exact:
        (tmp_path / "module_analog_exact.xml").write_text(descriptor.replace("hwVer=0x1", "hwVer=0x2"))
    module = {
        "bus": "TF-BUS", "hardware_type": 25, "hardware_revision": 2,
        "firmware_type": 2, "firmware_api": 1, "firmware": "1.2.13",
    }

    profiles = module_catalog(tmp_path, [module, {**module, "hardware_revision": 3}]).objects

    assert set(profiles) == {(25, 2, 2, 1), (25, 3, 2, 1)}
    for profile in profiles.values():
        for object_class, channel in ((12, 6), (13, 3)):
            binding = native_object(profile, {"class": object_class, "channel": channel})
            assert binding.model == "ANALOG_DIN"
            assert binding.descriptor == ("module_analog_exact.xml" if exact else "module_analog_shared.xml")


def test_newer_tfbus_revision_is_selectable_with_the_latest_compatible_descriptor(tmp_path):
    descriptor = '''<module name="TOUCH_PANEL_FM_8" typeId="1b">
      <!-- hwVer=0x1 -->
      <firmware typeId="2" version="1">
        <object class="7" count="8" name="BUTTON">
          <interface><features>
            <feature index="0" name="Value" unit="bool" type="num" get="true"/>
          </features></interface>
        </object>
      </firmware>
    </module>'''
    (tmp_path / "module_z_panel_rev_1.xml").write_text(descriptor)
    latest = "module_a_panel_rev_3.xml"
    (tmp_path / latest).write_text(descriptor.replace("hwVer=0x1", "hwVer=0x3"))
    (tmp_path / "module_panel_rev_5_api_2.xml").write_text(
        descriptor.replace("hwVer=0x1", "hwVer=0x5").replace('version="1"', 'version="2"')
    )
    clu = make_clu("clu1")
    device = {
        "bus": "TF-BUS", "serial": "261000001", "hardware_type": 27, "hardware_revision": 4,
        "firmware_type": 2, "firmware_api": 1, "firmware": "1.2.7", "status": "OK",
    }
    source = b'''mm_261000001 = OBJECT:new(2, 261000001, 0x1b, "0f8e9081")
BTN1234 = OBJECT:new(7, mm_261000001, 7, "BTN1234")
'''

    assert not module_catalog(tmp_path, [
        {**device, "hardware_revision": 2}, {**device, "firmware_type": 3}, {**device, "firmware_api": 3},
    ]).objects
    inventory = ModuleInventory(frozenset({"TF-BUS"}), [device], frozenset({int(device["serial"])}))
    project = analyze_project_inventory(read_project(source), inventory, tmp_path)
    modules, unsupported = _bind_modules(clu, project)
    identifier = module_identifier(clu.id, "TF-BUS", device["serial"])
    assert not unsupported
    selection = PhysicalDeviceSelection(PhysicalDiscovery(modules=modules))
    assert selection.candidates[identifier]["model"] == "TOUCH_PANEL_FM_8"

    saved = selection.validate({CONF_PHYSICAL_MODULES: [identifier]})
    native_modules, _ = load_native_definitions(tmp_path, saved, {})
    native = native_modules[identifier]
    assert native.enabled
    [(obj, binding)] = native.objects
    assert obj["channel"] == 7
    assert binding.descriptor == latest


def test_zwave_generic_api_requires_the_same_catalog_product(tmp_path):
    (tmp_path / "module_zwave.xml").write_text('''
<module name="ZWAVE_TEST" typeId="008600030084">
  <firmware typeId="0" version="ff">
    <object class="52" count="2" name="ZWAVE_DOUT"/>
  </firmware>
</module>''')
    signature = (0x008600030084, 2, 0, 7)
    metadata = dict(zip(("hardware_type", "hardware_revision", "firmware_type", "firmware_api"), signature))
    profiles = module_catalog(tmp_path, [{"bus": "Z-WAVE", **metadata}]).objects
    assert native_object(profiles[signature], {"class": 52, "channel": 1}).model == "ZWAVE_TEST"
    assert not module_catalog(tmp_path, [{
        "bus": "Z-WAVE", **metadata, "hardware_type": 0x008600030085,
    }]).objects


def test_catalog_update_checks_without_installing_then_applies_on_request(tmp_path):
    def archive():
        stream = io.BytesIO()
        with ZipFile(stream, "w") as package:
            package.writestr("device-interfaces/module_test.xml", CATALOG)
        return stream.getvalue()

    async def run():
        entry = make_entry()
        hass = await make_hass(tmp_path, [entry])
        catalog = async_get_interface_catalog(hass)
        assert catalog is async_get_interface_catalog(hass)
        entity = GrentonInterfaceCatalogUpdate(catalog, entry)
        platform = EntityPlatform(
            hass=hass, logger=logging.getLogger(__name__), domain="update",
            platform_name="grenton", platform=None, scan_interval=timedelta(seconds=30),
            entity_namespace=None,
        )
        platform.config_entry = entry
        translations = {"component.grenton.entity.update.interface_catalog.name": "Grenton interfaces"}
        platform.platform_data.platform_translations = translations
        platform.platform_data.object_id_platform_translations = translations
        platform.platform_data.default_language_platform_translations = translations
        await platform.async_add_entities([entity])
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
            assert hass.states.get(entity.entity_id).state == "off"
            await catalog.async_check_latest()
            assert entity.installed_version == "1.0.70-2648"
            assert entity.latest_version == "1.0.72-2650"
            state = hass.states.get(entity.entity_id)
            assert state.state == "on"
            assert state.attributes["supported_features"] & UpdateEntityFeature.INSTALL
            fetch.assert_awaited_once()
            await entity.async_install(None, False)
            assert entity.installed_version == entity.latest_version == "1.0.72-2650"
            assert hass.states.get(entity.entity_id).state == "off"
        hass.config_entries.async_schedule_reload.assert_called_once_with(entry.entry_id)
        await platform.async_reset()
        await hass.async_stop()

    asyncio.run(run())


def test_update_platform_registers_firmware_and_catalog_in_physical_devices(tmp_path):
    async def run():
        hass = await make_hass(tmp_path, [])
        catalog = async_get_interface_catalog(hass)
        firmware = SimpleNamespace(start=Mock())
        tasks = []

        def start_background(_hass, coroutine, name):
            tasks.append(asyncio.create_task(coroutine, name=name))

        entry = SimpleNamespace(
            entry_id="entry", unique_id="entry",
            subentries={"physical": SimpleNamespace(subentry_type=PHYSICAL, subentry_id="physical")},
            async_create_background_task=start_background,
        )
        firmware_entity = GrentonFirmwareUpdate(firmware, make_clu("clu1"))
        catalog_entity = GrentonInterfaceCatalogUpdate(catalog, entry)
        entry.runtime_data = SimpleNamespace(
            devices=[], clu_entities=[firmware_entity], physical_entities=[catalog_entity],
            firmware_checks=firmware, interface_catalog=catalog,
        )

        add_entities = Mock()
        with patch.object(catalog, "async_request_refresh", AsyncMock()) as refresh:
            await setup_updates(hass, entry, add_entities)
            await asyncio.gather(*tasks)
        add_entities.assert_called_once_with([firmware_entity, catalog_entity], config_subentry_id="physical")
        firmware.start.assert_called_once()
        refresh.assert_awaited_once()
        await hass.async_stop()

    asyncio.run(run())
