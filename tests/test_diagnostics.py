"""Verify that diagnostics describe controllers and their TF-BUS inventory."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET

from homeassistant.config_entries import ConfigSubentry
from homeassistant.helpers import device_registry as dr
from test_clu_scripts import make_entry, make_hass
from test_clu_state import coordinator

from custom_components.homeassistant_grenton.diagnostics import (
    async_get_config_entry_diagnostics,
    async_get_device_diagnostics,
)
from custom_components.homeassistant_grenton.discovery.physical import (
    CONF_PHYSICAL_MODULES,
    module_identifier,
)
from custom_components.homeassistant_grenton.domain.api.clu_health import (
    CONNECTION_STALE_AFTER,
)
from custom_components.homeassistant_grenton.domain.clu import GrentonClu
from custom_components.homeassistant_grenton.domain.device_types import (
    CLU_GATE_HTTP,
    CLU_Z_WAVE,
)
from custom_components.homeassistant_grenton.domain.module_inventory import CluModule
from custom_components.homeassistant_grenton.domain.native_discovery import (
    CatalogObject,
    NativeModuleRecord,
)
from custom_components.homeassistant_grenton.domain.state_object import (
    GrentonAttributeValueObject,
    GrentonVariableValueObject,
)
from custom_components.homeassistant_grenton.entities.clu.clu import clu_device_info
from custom_components.homeassistant_grenton.entities.modules.physical_devices import (
    NativeModule,
)
from custom_components.homeassistant_grenton.entity_groups import PHYSICAL
from custom_components.homeassistant_grenton.firmware.checks import FirmwareChecks
from custom_components.homeassistant_grenton.firmware.inventory import (
    CONF_CLU_INVENTORY,
    CluProfile,
    clu_profile,
)
from custom_components.homeassistant_grenton.integration_config import RuntimeData
from custom_components.homeassistant_grenton.interface_updates import CatalogStatus
from custom_components.homeassistant_grenton.state import GrentonCluStateAttributeKey


def _saved_module(
    clu: GrentonClu, serial: str, hardware_type: int, model: str
) -> NativeModuleRecord:
    return {
        "bus": "TF-BUS",
        "clu_id": clu.id,
        "clu_serial": clu.serial_number,
        "serial": serial,
        "hardware_type": hardware_type,
        "hardware_revision": 1,
        "firmware_type": 2,
        "firmware_api": 2,
        "firmware": "2.0.1",
        "model": model,
        "status": "OK",
        "enabled": True,
        "present": True,
        "objects": [
            {"id": "DOU6424", "name": "Private kitchen lights", "class": 4, "channel": 0}
        ],
        "read_at": "2026-12-10T00:00:00+00:00",
    }


def _profile(clu: GrentonClu, modules: list[CluModule] | None = None) -> CluProfile:
    profile: CluProfile = {
        "sn": clu.serial_number,
        "mac": "00:11:22:33:44:55",
        "hwType": 19,
        "hwVer": 1,
        "fwType": 3,
        "fwApiVer": 515,
        "fwVer": "5.15.24-2635",
        "read_at": "2026-12-15T00:00:00+00:00",
    }
    if modules is not None:
        profile["modules"] = modules
    return profile


def _controllers() -> tuple[GrentonClu, GrentonClu, GrentonClu]:
    return (
        GrentonClu("controller-private-a", "221000941", "Private kitchen CLU", "192.0.2.41", 10041),
        GrentonClu("controller-private-b", "221000942", "Private garage CLU", "192.0.2.42", 10042),
        GrentonClu("controller-private-c", "521000943", "Private gateway", "192.0.2.43", 10043),
    )


def test_diagnostics_exports_clu_and_tfbus_metadata_without_identifying_data(tmp_path):
    async def run():
        primary, offline, gateway = _controllers()
        entry = make_entry(interface={
            "name": "Private project",
            "pin": "private-mobile-pin",
            "password": "private-device-password",
            "encryption": {"key": "private-connection-key", "iv": "private-encryption-iv"},
        })
        profiles = {
            primary.id: _profile(primary, [
                {"bus": "TF-BUS", "sn": "330010841", "hwType": 30, "hwVer": 1, "fwType": 2, "fwVer": "2.0.2"},
                {"bus": "TF-BUS", "sn": "330010842", "hwType": 25, "hwVer": 2, "fwType": 2, "fwVer": "1.2.13"},
                {"bus": "Z-WAVE", "sn": "461000043", "hwType": 255},
            ]),
            offline.id: _profile(offline),
        }
        object.__setattr__(entry, "data", MappingProxyType({**entry.data, CONF_CLU_INVENTORY: profiles}))

        selected = _saved_module(primary, "330010841", 30, "IO_MODULE_DIN_8")
        disconnected = _saved_module(primary, "330010843", 31, "MISSING_MODULE")
        cached = _saved_module(offline, "330010844", 32, "CACHED_MODULE")
        replaced = _saved_module(offline, "330010845", 33, "OLD_CONTROLLER_MODULE")
        replaced["clu_serial"] = "221000950"
        records = {
            module_identifier(record["clu_id"], record["bus"], record["serial"]): record
            for record in (selected, disconnected, cached, replaced)
        }
        subentry = ConfigSubentry(
            data=MappingProxyType({CONF_PHYSICAL_MODULES: records}),
            subentry_type=PHYSICAL,
            unique_id=PHYSICAL,
            title="Private device group",
        )
        object.__setattr__(entry, "subentries", MappingProxyType({subentry.subentry_id: subentry}))

        hass = await make_hass(tmp_path, [entry])
        clus = [primary, offline, gateway]
        coord = coordinator(hass, entry, clus)
        coord.connection_health[primary.id].record_response()
        coord.connection_health[offline.id].started_at -= CONNECTION_STALE_AFTER + 1
        checks = FirmwareChecks(hass, entry, coord, clus, coord.encryption)
        module_id = module_identifier(primary.id, "TF-BUS", selected["serial"])
        native_module = NativeModule(module_id, selected, [
            (selected["objects"][0], CatalogObject("module_test.xml", "IO_MODULE_DIN_8", 8, ET.Element("object"))),
        ])
        entry.runtime_data = RuntimeData(
            coord,
            [],
            firmware_checks=checks,
            native_modules={module_id: native_module},
            interface_catalog=SimpleNamespace(data=CatalogStatus(tmp_path / "device-interfaces-1.0.72-2650", None)),
        )

        try:
            controller_device = dr.async_get(hass).async_get_or_create_from_info(
                config_entry_id=entry.entry_id, device_info=clu_device_info(primary)
            )
            with patch(
                "custom_components.homeassistant_grenton.domain.api.clu_health.monotonic",
                return_value=coord.connection_health[primary.id].last_seen_at,
            ):
                diagnostics = await async_get_config_entry_diagnostics(hass, entry)
                device_payload = await async_get_device_diagnostics(hass, entry, controller_device)
            assert diagnostics["interface_catalog_version"] == "1.0.72-2650"
            controllers = diagnostics["clus"]
            assert len(controllers) == 3
            online_payload = next(clu for clu in controllers if clu["connected"] is True)
            assert online_payload["model"] == CLU_Z_WAVE
            assert online_payload["firmware"] == "5.15.24-2635"
            assert online_payload["hardware_type"] == 19
            assert online_payload["hardware_revision"] == 1
            assert online_payload["firmware_type"] == 3
            assert online_payload["firmware_api"] == 515
            assert online_payload["tfbus_inventory_available"] is True

            modules = online_payload["tfbus_devices"]
            assert len(modules) == 3
            by_type = {module["inventory"]["hardware_type"]: module for module in modules}
            assert set(by_type) == {25, 30, 31}
            assert by_type[30]["inventory"] == {
                "bus": "TF-BUS",
                "model": "IO_MODULE_DIN_8",
                "hardware_type": 30,
                "hardware_revision": 1,
                "firmware_type": 2,
                "firmware_api": 2,
                "firmware": "2.0.2",
            }
            assert by_type[30]["catalog_match"] is True
            assert by_type[30]["selected"] is True
            assert by_type[30]["present"] is True
            assert by_type[30]["object_classes"] == [4]
            assert by_type[25]["inventory"]["firmware"] == "1.2.13"
            assert by_type[25]["selected"] is False
            assert by_type[25]["present"] is True
            assert by_type[31]["selected"] is True
            assert by_type[31]["present"] is False

            offline_payload = next(clu for clu in controllers if clu["connected"] is False)
            assert offline_payload["tfbus_inventory_available"] is False
            (cached_module,) = offline_payload["tfbus_devices"]
            assert cached_module["inventory"]["model"] == "CACHED_MODULE"
            assert cached_module["selected"] is True
            assert cached_module["present"] is True
            gateway_payload = next(clu for clu in controllers if clu["model"] == CLU_GATE_HTTP)
            assert gateway_payload["tfbus_inventory_available"] is False
            assert gateway_payload["tfbus_devices"] == []

            assert device_payload == online_payload
            encoded = json.dumps([diagnostics, device_payload])
            private_values = [
                "00:11:22:33:44:55", "Private project", "Private device group",
                "private-mobile-pin", "private-device-password",
                "private-connection-key", "private-encryption-iv", "DOU6424",
                "Private kitchen lights", "461000043", "OLD_CONTROLLER_MODULE",
                *(record["serial"] for record in records.values()),
                *(value for clu in clus for value in (clu.id, clu.serial_number, clu.ip, clu.name)),
            ]
            assert all(value not in encoded for value in private_values)
        finally:
            await hass.async_stop()

    asyncio.run(run())


def test_diagnostics_covers_a_tfbus_only_controller_report(tmp_path):
    async def run():
        clu = GrentonClu("controller-private-a", "221000941", "Private CLU", "192.0.2.41", 10041)
        report = {
            "sn": clu.serial_number,
            "hwType": 19,
            "hwVer": 1,
            "fwType": 3,
            "fwApiVer": 515,
            "fwVer": "5.15.24-2635",
            "tfbusDevices": [
                {"sn": "330010842", "hwType": 25, "hwVer": 2, "fwType": 2, "fwApiVer": 1, "fwVer": "1.2.13"}
            ],
        }
        profile = clu_profile(clu, report)
        assert "modules" not in profile
        entry = make_entry()
        object.__setattr__(entry, "data", MappingProxyType({CONF_CLU_INVENTORY: {clu.id: profile}}))
        hass = await make_hass(tmp_path, [entry])
        entry.runtime_data = RuntimeData(coordinator(hass, entry, [clu]), [])

        try:
            diagnostics = await async_get_config_entry_diagnostics(hass, entry)
            (controller,) = diagnostics["clus"]
            assert controller["tfbus_inventory_available"] is True
            (module,) = controller["tfbus_devices"]
            assert module["selected"] is False
            assert module["present"] is True
            assert module["inventory"]["hardware_type"] == 25
            assert module["inventory"]["firmware_api"] == 1
            assert module["inventory"]["firmware"] == "1.2.13"
            assert "330010842" not in json.dumps(diagnostics)
        finally:
            await hass.async_stop()

    asyncio.run(run())


def test_diagnostics_exports_clu_observations_and_anonymous_labels(tmp_path):
    async def run():
        primary, offline, gateway = _controllers()
        clus = [primary, offline, gateway]
        entry = make_entry()
        hass = await make_hass(tmp_path, [entry])
        initial = datetime(2026, 12, 15, 12, tzinfo=UTC)
        elapsed = 0

        def wall_clock(_timezone):
            return initial + timedelta(seconds=elapsed)

        def monotonic_clock():
            return 100 + elapsed

        with (
            patch("custom_components.homeassistant_grenton.coordinator.monotonic", monotonic_clock),
            patch("custom_components.homeassistant_grenton.restarts.monotonic", monotonic_clock),
            patch("custom_components.homeassistant_grenton.domain.api.clu_health.monotonic", monotonic_clock),
            patch("custom_components.homeassistant_grenton.restarts.datetime") as restart_clock,
            patch("custom_components.homeassistant_grenton.domain.api.clu_health.datetime") as communication_clock,
            patch(
                "custom_components.homeassistant_grenton.diagnostics.async_get_loaded_integration",
                return_value=SimpleNamespace(version="0.5.0", manifest={"version": "0.5.0"}),
            ),
        ):
            restart_clock.now.side_effect = wall_clock
            communication_clock.now.side_effect = wall_clock
            coord = coordinator(hass, entry, clus)
            entry.runtime_data = RuntimeData(coord, [])

            fresh = GrentonAttributeValueObject(primary.id, "PrivateObjectFresh", "1")
            stale = GrentonVariableValueObject(primary.id, "", "PrivateVariableStale")
            unobserved = GrentonAttributeValueObject(primary.id, "PrivateObjectUnobserved", "2")
            disabled = GrentonAttributeValueObject(primary.id, "PrivateObjectDisabled", "3")
            slow = GrentonAttributeValueObject(primary.id, "PrivateObjectSlow", "4")
            for binding in (fresh, stale, unobserved, disabled):
                coord.register_component_state(binding)
            coord.register_component_state(slow, read_mode="slow")
            coord.set_enabled_entity_reads([disabled], [fresh, stale, unobserved, slow])
            uptime = GrentonCluStateAttributeKey(primary.object_name, "0")
            offline_uptime = GrentonCluStateAttributeKey(offline.object_name, "0")

            try:
                coord.connection_health[primary.id].record_response()
                coord.connection_health[offline.id].record_response()
                coord.connection_health[offline.id].request_timeouts = 4
                coord.restarts.observe(offline.id, [offline_uptime], [1200])
                await coord._process_report(primary.id, [uptime, coord._state_key(stale)], [1000, 3])

                elapsed = 123
                coord.connection_health[primary.id].record_response()
                coord.connection_health[primary.id].request_timeouts = 2
                await coord._process_report(primary.id, [uptime, coord._state_key(fresh)], [5, 23])

                elapsed = 130
                with patch.object(
                    coord, "subscription_count", side_effect=lambda clu_id: 2 if clu_id == primary.id else 0,
                ):
                    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
                    registry = dr.async_get(hass)
                    device = registry.async_get_or_create_from_info(
                        config_entry_id=entry.entry_id, device_info=clu_device_info(offline)
                    )
                    device_payload = await async_get_device_diagnostics(hass, entry, device)

                assert diagnostics["integration_version"] == "0.5.0"
                online, disconnected, http = diagnostics["clus"]
                assert [payload["label"] for payload in diagnostics["clus"]] == ["CLU 1", "CLU 2", "CLU 3"]
                assert device_payload == disconnected

                last_seen = initial + timedelta(seconds=123)
                assert online["uptime"] == {
                    "seconds": 5,
                    "observed_at": last_seen.isoformat(),
                    "status": "fresh",
                    "restart": {
                        "boot_time": (last_seen - timedelta(seconds=5)).isoformat(),
                        "detected_at": last_seen.isoformat(),
                        "previous_uptime_seconds": 1000,
                        "uptime_at_detection_seconds": 5,
                        "evidence": "uptime_drop",
                    },
                }
                assert online["communication"] == {
                    "last_successful_at": last_seen.isoformat(),
                    "last_success_age_seconds": 7,
                    "request_timeouts": 2,
                    "status": "fresh",
                }
                assert online["subscriptions"] == {
                    "active_groups": 2,
                    "renewal_interval_seconds": 45,
                    "tracked_keys": 3,
                    "fresh_keys": 1,
                    "stale_keys": 1,
                    "unobserved_keys": 1,
                    "status": "stale",
                }

                assert disconnected["connected"] is False
                assert disconnected["uptime"]["seconds"] == 1200
                assert disconnected["uptime"]["observed_at"] == initial.isoformat()
                assert disconnected["uptime"]["status"] == "stale"
                assert disconnected["uptime"]["restart"]["evidence"] is None
                assert disconnected["uptime"]["restart"]["detected_at"] is None
                assert disconnected["communication"] == {
                    "last_successful_at": initial.isoformat(),
                    "last_success_age_seconds": 130,
                    "request_timeouts": 4,
                    "status": "stale",
                }
                assert disconnected["subscriptions"]["status"] == "inactive"
                assert http["uptime"]["seconds"] is None
                assert http["uptime"]["status"] == "unavailable"
                assert http["communication"]["status"] == "unavailable"
                assert http["subscriptions"]["status"] == "unsupported"
                assert http["subscriptions"]["renewal_interval_seconds"] is None

                encoded = json.dumps([diagnostics, device_payload])
                assert all(
                    value not in encoded
                    for value in [
                        *(value for clu in clus for value in (clu.id, clu.serial_number, clu.ip, clu.name)),
                        fresh.object_name, stale.index, unobserved.object_name, disabled.object_name,
                        slow.object_name,
                    ]
                )
            finally:
                await coord.async_shutdown()
                await hass.async_stop()

    asyncio.run(run())
