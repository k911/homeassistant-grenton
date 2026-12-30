"""Project-only One Wire sensors share safe physical and RCLU bindings."""

import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, patch

from test_clu_scripts import make_clu, make_hass
from test_rclu_subscriptions import ONE_WIRE_SOURCE, write_one_wire_catalog

from custom_components.homeassistant_grenton.discovery.physical import (
    async_scan_clu_inventory,
    module_identifier,
    module_name,
)
from custom_components.homeassistant_grenton.domain.native_discovery import (
    ONE_WIRE_BUS,
    readable_features,
)
from custom_components.homeassistant_grenton.entities.modules.native_attributes import (
    NativeReadout,
)
from custom_components.homeassistant_grenton.entities.modules.physical_devices import (
    load_native_definitions,
    native_entities,
)
from custom_components.homeassistant_grenton.rclu.subscriptions import event_objects


def test_project_one_wire_sensor_survives_reload_without_firmware_or_writes(tmp_path):
    async def run():
        clu = replace(make_clu("clu1"), serial_number="221000001")
        hass = await make_hass(tmp_path, [])
        write_one_wire_catalog(tmp_path)
        report = {
            "sn": clu.serial_number,
            "hwType": 19,
            "hwVer": 1,
            "fwType": 3,
            "fwApiVer": 515,
            "fwVer": "5.15.24-2635",
            "tfbusDevices": [],
            "zwaveDevices": [],
        }
        with (
            patch(
                "custom_components.homeassistant_grenton.discovery.physical.read_controller_inventory",
                AsyncMock(return_value=report),
            ) as read_inventory,
            patch(
                "custom_components.homeassistant_grenton.discovery.physical.async_read_clu_project",
                AsyncMock(return_value=ONE_WIRE_SOURCE),
            ) as read_project,
        ):
            scan = await async_scan_clu_inventory(hass, clu, Mock(), tmp_path)
            read_inventory.assert_awaited_once()
            read_project.assert_awaited_once()
            assert scan.project is not None
            assert scan.physical.profiles[clu.id]["modules"] == []

            identifier = module_identifier(clu.id, ONE_WIRE_BUS, "101")
            assert set(scan.physical.modules) == {identifier}
            sensor = scan.physical.modules[identifier]
            assert module_name(sensor) == "Floor probe · One Wire Sensor (101)"
            for field in ("hardware_revision", "firmware_type", "firmware_api", "firmware"):
                assert sensor[field] is None
            persisted = json.loads(json.dumps({identifier: {**sensor, "enabled": True}}))
            devices, controllers = load_native_definitions(tmp_path, persisted, {})
            _, definition = devices[identifier].objects[0]
            fields = {
                name: (int(index), element.get("set"))
                for index, name, element in readable_features(definition.element)
            }
            events = event_objects(scan.project)["Probe"]
            assert fields == {name: (index, "false") for name, index in events.fields.items()}

            coordinator = Mock()
            coordinator.get_value_for_component.return_value = 22.5
            exposed = native_entities(coordinator, [clu], [], devices, controllers)
            assert len(exposed) == 2
            assert all(isinstance(entity, NativeReadout) for entity in exposed)
            value = next(entity for entity in exposed if entity.state_object.index == "0")
            assert value.unique_id == f"{identifier}_23_0_0"
            assert value.entity_registry_enabled_default
            assert value.state_object.object_name == "Probe"
            assert value.native_value == 22.5

            read_project.return_value = None
            unreadable = await async_scan_clu_inventory(hass, clu, Mock(), tmp_path)
            assert unreadable.project is None
            assert unreadable.physical.candidates(persisted)[identifier]["present"]

            read_project.return_value = b""
            removed = await async_scan_clu_inventory(hass, clu, Mock(), tmp_path)
            assert removed.physical.candidates(persisted)[identifier]["present"] is False

            read_project.return_value = ONE_WIRE_SOURCE + b'_type["LivingRoom"] = "number"\n'
            read_inventory.return_value = {**report, "sn": "different"}
            wrong_controller = await async_scan_clu_inventory(hass, clu, Mock(), tmp_path)
            assert wrong_controller.project is None
            assert wrong_controller.physical.modules == {}
            assert wrong_controller.physical.candidates(persisted)[identifier]["present"]
            assert wrong_controller.physical.variables[clu.id] == {
                "sn": clu.serial_number, "variables": {"LivingRoom": "number"},
            }

            (tmp_path / "module_one_wire_28_3.xml").unlink()
            assert load_native_definitions(tmp_path, persisted, {}) == ({}, {})
        await hass.async_stop()

    asyncio.run(run())
