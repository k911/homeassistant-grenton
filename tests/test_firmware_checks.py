"""Regression coverage for read-only firmware offers and CLU traffic."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

import pytest
from homeassistant.helpers import device_registry as dr
from test_clu_scripts import make_entry, make_hass

from custom_components.homeassistant_grenton.firmware import checks as firmware
from custom_components.homeassistant_grenton.domain.api.firmware_catalog import (
    compatible_release,
    parse_versions,
)
from custom_components.homeassistant_grenton.domain.clu import GrentonClu
from custom_components.homeassistant_grenton.firmware.inventory import (
    CONF_CLU_INVENTORY,
    async_register_clu_mac,
    collect_setup_inventory,
    read_clu_profile,
)
from custom_components.homeassistant_grenton.options_flow import GrentonOptionsFlow
from custom_components.homeassistant_grenton.entities.modules.physical_devices import NativeModule
from custom_components.homeassistant_grenton.update import GrentonFirmwareUpdate, GrentonModuleFirmwareUpdate

CATALOG = parse_versions(
    "CLU_ZWAVE_2-19-1-3-5.15.22-2600.fw\n"
    "CLU_ZWAVE_2-19-1-3-5.15.24-2635.fw\n"
    "CLU_ZWAVE_2-19-2-3-5.15.28-2640.fw\n"
)


def profile(version):
    return {
        "sn": "221000001", "hwType": 19, "hwVer": 1, "fwType": 3,
        "fwApiVer": 515, "fwVer": version, "read_at": "2026-11-25T00:00:00+00:00",
    }


def checks_for(version, *, gate=False):
    serial = "521000001" if gate else "221000001"
    clu = GrentonClu("CLU1", serial, "Test CLU", "192.0.2.1", 1234)
    snapshot = profile(version)
    if gate:
        snapshot.update(sn=serial, hwType=18, hwVer=2, fwApiVer=1400)
    entry = SimpleNamespace(
        data={CONF_CLU_INVENTORY: {clu.id: snapshot}},
        options={},
        entry_id="test",
    )
    hass = SimpleNamespace(config_entries=SimpleNamespace(async_update_entry=Mock()))
    coord = SimpleNamespace(
        connection_health={clu.id: SimpleNamespace(connected=True)},
        restarts=SimpleNamespace(records={
            clu.id: SimpleNamespace(detected_at=None),
        }),
        get_value_for_component=Mock(return_value=version),
        last_polled=Mock(return_value=None),
        async_refresh_clu_state=AsyncMock(return_value=True),
    )
    checks = firmware.FirmwareChecks(hass, entry, coord, [clu], object())
    checks.catalog = parse_versions(
        "CLU_GATE_HTTP-18-2-3-1.3.1-2243.fw\n"
        "CLU_GATE_HTTP-18-2-3-1.4.2-2346.fw\n"
    ) if gate else CATALOG
    return checks, clu


@pytest.mark.parametrize(
    ("signature", "installed", "expected"),
    [
        ((19, 1, 3), "05.15.22-2600", "5.15.24-2635"),
        ((19, 1, 3), "5.15.32-2647", "5.15.24-2635"),
        ((19, 1, 3), "5.15.23-2610", "5.15.24-2635"),
        ((19, 1, 3), "5.15.22", None),      # Build unknown.
        ((19, 2, 3), "5.15.22-2600", "5.15.28-2640"),
        ((19, 3, 3), "5.15.22-2600", None),  # No catalog versions for this hardware.
    ],
)
def test_catalog_comparison_uses_the_matching_hardware(signature, installed, expected):
    assert compatible_release(CATALOG, signature, installed) == expected


def test_firmware_update_summary_uses_polish_translation(tmp_path):
    async def run():
        checks, clu = checks_for("5.15.32-2647")
        entity = GrentonFirmwareUpdate(checks, clu)
        hass = await make_hass(tmp_path, [])
        hass.config.language = "pl"
        entity.hass = hass
        integration = SimpleNamespace(
            file_path=Path(__file__).parents[1] / "custom_components/homeassistant_grenton",
            has_translations=True,
            name="Grenton",
        )
        with patch(
            "homeassistant.helpers.translation.async_get_integrations",
            AsyncMock(return_value={"grenton": integration}),
        ):
            await entity.async_added_to_hass()
        assert entity.release_summary == (
            "Zainstaluj aktualizację oprogramowania sprzętowego w Grenton Object Manager."
        )
        await hass.async_stop()

    asyncio.run(run())


def test_tfbus_firmware_offer_uses_module_hardware_and_latest_controller_inventory():
    checks, clu = checks_for("5.16.03-2644")
    checks.catalog = parse_versions(
        "ANALOG_IN_DIN-25-2-2-2.0.1-2640A.fw\n"
        "ANALOG_IN_DIN-25-1-2-3.0.0-2650.fw\n"
    )
    module = NativeModule("module_CLU1_TF-BUS_461000001", {
        "clu_id": clu.id, "bus": "TF-BUS", "serial": "461000001", "firmware": "1.2.13",
        "hardware_type": 25, "hardware_revision": 2, "firmware_type": 2, "firmware_api": 1,
        "read_at": "2026-11-25T01:00:00+00:00",
    }, [])
    entity = GrentonModuleFirmwareUpdate(checks, module)

    assert entity.installed_version == "1.2.13"
    assert entity.latest_version == "2.0.1-2640A"
    assert entity.state == "on"
    assert not entity.supported_features
    assert entity.device_info.identifiers == module.device_info().identifiers
    assert entity.release_summary == "Install firmware updates through Grenton Object Manager."

    checks.profiles[clu.id] = {
        **profile("5.16.03-2644"), "read_at": "2026-11-25T02:00:00+00:00",
        "modules": [{
            "bus": "TF-BUS", "sn": "461000001", "hwType": 25, "hwVer": 2, "fwType": 2,
            "fwVer": "2.0.1",
        }],
    }
    assert entity.installed_version == "2.0.1"
    assert entity.state == "off"
    checks.profiles[clu.id]["modules"][0]["fwVer"] = "2.0.1-2640"
    assert entity.state == "on"
    checks.profiles[clu.id]["modules"][0]["fwVer"] = "2.0.1-264"
    assert entity.latest_version is None
    assert entity.state is None
    checks.profiles[clu.id]["modules"].append({"bus": "Z-WAVE", "sn": "461000001"})
    assert entity.installed_version is None
    checks.profiles[clu.id]["modules"] = []
    assert entity.state is None


def test_firmware_update_compares_release_before_build_number():
    catalog = parse_versions(
        "CLU_ZWAVE_2-19-1-3-5.16.03-2644.fw\n"
    )

    async def run():
        installed = "05.15.32-2647"
        checks, clu = checks_for(installed)
        checks.catalog = catalog
        entity = GrentonFirmwareUpdate(checks, clu)
        with (
            patch.object(firmware, "read_clu_profile", AsyncMock(return_value=profile(installed))),
            patch.object(firmware, "async_dispatcher_send"),
        ):
            await checks._refresh_inventory()
        assert entity.latest_version == "5.16.03-2644"
        assert entity.state == "on"

    asyncio.run(run())


@pytest.mark.parametrize(
    ("installed", "expected_installed", "expected_state", "latest"),
    [
        ("05.15.22-2600", "5.15.22-2600", "on", "5.15.24-2635"),
        ("5.15.23-2610", "5.15.23-2610", "on", "5.15.24-2635"),
        ("5.15.32-2647", "5.15.32-2647", "off", "5.15.24-2635"),
    ],
)
def test_new_offer_is_confirmed_once(installed, expected_installed, expected_state, latest):
    async def run():
        checks, clu = checks_for(installed)
        entity = GrentonFirmwareUpdate(checks, clu)
        assert entity.state != "on"
        with (
            patch.object(firmware, "read_clu_profile", AsyncMock(return_value=profile(installed))) as read,
            patch.object(firmware, "async_dispatcher_send"),
        ):
            await checks._refresh_inventory()
            await checks._refresh_inventory()
        assert read.await_count == int(expected_state == "on")
        assert entity.state == expected_state
        assert entity.installed_version == expected_installed
        assert entity.latest_version == latest

    asyncio.run(run())


def test_gate_update_requires_matching_live_firmware_and_saved_inventory():
    async def run():
        checks, gate = checks_for("1.3.1-2243", gate=True)
        entity = GrentonFirmwareUpdate(checks, gate)
        coord = checks.coordinator
        coord.get_value_for_component.return_value = None
        assert entity.installed_version == "1.3.1-2243"
        assert entity.latest_version is None
        coord.get_value_for_component.return_value = "01.3.1-2243"
        with patch.object(firmware, "async_dispatcher_send"):
            checks._observe(gate.id)
            assert entity.latest_version is None
            with patch.object(
                firmware, "read_clu_profile", AsyncMock(return_value=checks.profiles[gate.id]),
            ):
                await checks._refresh_inventory()
            assert entity.latest_version == "1.4.2-2346"

            coord.get_value_for_component.return_value = "01.4.2-2346"
            checks._observe(gate.id)
            assert entity.latest_version is None
            with patch.object(
                firmware, "read_clu_profile", AsyncMock(return_value=checks.profiles[gate.id]),
            ):
                await checks._refresh_inventory()
            assert entity.latest_version is None
            assert gate.id in checks._retry_at

    asyncio.run(run())


def test_gate_current_version_stays_unknown_until_live_feedback():
    checks, gate = checks_for("1.4.2-2346", gate=True)
    assert checks.latest(gate.id) is None
    with patch.object(firmware, "async_dispatcher_send"):
        checks._observe(gate.id)
    assert checks.latest(gate.id) == "1.4.2-2346"
    assert not checks._needs_inventory(gate.id)


def test_inventory_confirms_that_the_offered_build_is_already_installed():
    async def run():
        checks, clu = checks_for("5.15.22-2600")
        entity = GrentonFirmwareUpdate(checks, clu)

        async def report_new_build(*_args, **_kwargs):
            checks.coordinator.get_value_for_component.return_value = "05.15.24-2635"
            return True

        checks.coordinator.async_refresh_clu_state.side_effect = report_new_build
        with (
            patch.object(firmware, "read_clu_profile", AsyncMock(return_value=profile("5.15.24-2635"))) as read,
            patch.object(firmware, "async_dispatcher_send"),
        ):
            await checks._refresh_inventory()
            await checks._refresh_inventory()
        read.assert_awaited_once()
        assert entity.installed_version == "5.15.24-2635"
        assert entity.state == "off"

    asyncio.run(run())


def test_weekly_refresh_defers_offline_clus_and_coalesces_with_restart():
    async def run():
        checks, clu = checks_for("5.15.24-2635")
        coordinator = checks.coordinator
        sunday = datetime(2026, 11, 29, 4, tzinfo=UTC)
        monday = datetime(2026, 11, 30, 4, tzinfo=UTC)
        with (
            patch.object(firmware, "monotonic", return_value=100) as clock,
            patch.object(firmware, "read_clu_profile", AsyncMock(return_value=profile("5.15.32-2647"))) as read,
            patch.object(firmware, "async_dispatcher_send"),
            patch.object(checks, "_start_inventory"),
        ):
            checks._schedule_inventory(monday)
            assert not checks._scheduled
            coordinator.connection_health[clu.id].connected = False
            checks._schedule_inventory(sunday)
            assert not checks._scheduled

            coordinator.connection_health[clu.id].connected = True
            coordinator.restarts.records[clu.id].detected_at = sunday
            checks._observe(clu.id)
            checks._schedule_inventory(sunday)
            await checks._refresh_inventory()
            read.assert_not_awaited()
            coordinator.async_refresh_clu_state.assert_not_awaited()

            clock.return_value += firmware.RESTART_DELAY
            coordinator.get_value_for_component.return_value = "05.15.32-2647"
            await checks._refresh_inventory()
            await checks._refresh_inventory()
            coordinator.async_refresh_clu_state.assert_awaited_once()
            read.assert_awaited_once()
            assert checks.latest(clu.id) == "5.15.24-2635"
            saved = checks.hass.config_entries.async_update_entry.call_args.kwargs["data"]
            assert saved[CONF_CLU_INVENTORY][clu.id]["fwVer"] == "5.15.32-2647"

    asyncio.run(run())


def test_fresh_post_boot_sample_unblocks_recovery_before_version_retry():
    async def run():
        checks, clu = checks_for("5.15.24-2635")
        coord = checks.coordinator
        boot = datetime(2026, 11, 29, 4, tzinfo=UTC)
        coord.restarts.records[clu.id].detected_at = boot
        coord.async_refresh_clu_state.return_value = False
        with (
            patch.object(firmware, "monotonic", return_value=100) as clock,
            patch.object(firmware, "read_clu_profile", AsyncMock()) as read,
            patch.object(firmware, "async_dispatcher_send"),
        ):
            checks._observe(clu.id)
            clock.return_value += firmware.RESTART_DELAY
            await checks._refresh_inventory()
            assert checks.latest(clu.id) is None
            assert clu.id not in checks._retry_at
            await checks._refresh_inventory()
            coord.async_refresh_clu_state.assert_awaited_once()

            clock.return_value += 1
            coord.last_polled.return_value = boot.isoformat()
            checks._observe(clu.id)
            await checks._refresh_inventory()
            assert checks.latest(clu.id) == "5.15.24-2635"
            coord.async_refresh_clu_state.assert_awaited_once()
            read.assert_not_awaited()

    asyncio.run(run())


def test_catalog_cache_shares_requests_and_records_failures():
    async def run():
        cache = firmware.CatalogCache()
        hass = object()
        with (
            patch.object(firmware, "monotonic", return_value=100) as clock,
            patch.object(firmware, "async_get_clientsession"),
            patch.object(firmware, "fetch_versions", AsyncMock(side_effect=[CATALOG, ValueError("HTTP 403")])) as fetch,
        ):
            assert await asyncio.gather(cache.refresh(hass, 8), cache.refresh(hass, 24)) == [
                CATALOG, CATALOG,
            ]
            fetch.assert_awaited_once()
            clock.return_value += 8 * 3600
            assert await cache.refresh(hass, 8) is None
            assert await cache.refresh(hass, 8) is None
            assert fetch.await_count == 2

    asyncio.run(run())


def test_inventory_keeps_only_validated_profile_fields():
    async def run():
        _, clu = checks_for("5.15.24-2635")
        response = {**profile("5.15.24-2635"), "hwType": "19", "mac": "private"}
        with patch(
            "custom_components.homeassistant_grenton.firmware.inventory.fetch_report",
            AsyncMock(side_effect=[response, {**response, "sn": "wrong"}]),
        ):
            captured = await read_clu_profile(clu, object())
            assert captured == {**profile("5.15.24-2635"), "read_at": captured["read_at"]}
            assert await read_clu_profile(clu, object()) is None

    asyncio.run(run())


def test_inventory_extracts_module_identity_and_optional_firmware():
    async def run():
        _, clu = checks_for("5.15.24-2635")
        response = {
            **profile("5.15.24-2635"),
            "mac": "02-AB-CD-EF-01-23",
            "tfbusDevices": [
                {"sn": 261000002, "fwVer": " 1.2.7 ", "fwApiVer": "2"}, {"sn": 0},
                {"sn": 110}, {"sn": "110", "fwVer": "1.2.7"}, {"sn": 111},
            ],
            "zwaveDevices": [{"sn": "330000004"}, {"sn": True}, {"sn": "111"}, {}],
        }
        with patch(
            "custom_components.homeassistant_grenton.firmware.inventory.fetch_report",
            AsyncMock(return_value=response),
        ):
            captured = await read_clu_profile(clu, object())
        assert captured["mac"] == "02:ab:cd:ef:01:23"
        assert captured["modules"] == [
            {"bus": "TF-BUS", "sn": "261000002", "fwVer": "1.2.7", "fwApiVer": 2},
            {"bus": "Z-WAVE", "sn": "330000004"},
        ]

    asyncio.run(run())


def test_setup_inventory_refreshes_fields_and_preserves_matching_cached_profiles():
    async def run():
        interface = {
            "encryption": {"key": "00" * 16, "iv": "00" * 16},
            "clus": [
                {
                    "id": "CLU1", "serialNumber": "221000001", "name": "Test CLU",
                    "ip": "192.0.2.1", "port": 1234, "connectionType": "LOCAL_ONLY",
                },
                {
                    "id": "GATE", "serialNumber": "521000001", "name": "Gate",
                    "ip": "192.0.2.2", "port": 1234, "connectionType": "LOCAL_ONLY",
                },
            ],
        }
        new = profile("5.15.32-2647")
        previous_gate = {
            **profile("1.4.2-2346"), "sn": "521000001", "hwType": 18, "mac": "02:00:00:00:00:01",
        }
        with patch(
            "custom_components.homeassistant_grenton.firmware.inventory.read_clu_profile",
            AsyncMock(side_effect=[new, previous_gate, None, None]),
        ) as read:
            assert await collect_setup_inventory(interface, {}) == {"CLU1": new, "GATE": previous_gate}
            assert await collect_setup_inventory(
                interface, {"CLU1": new, "GATE": previous_gate, "removed": new},
            ) == {"CLU1": new, "GATE": previous_gate}
            assert [call.args[0].id for call in read.await_args_list] == ["CLU1", "GATE", "CLU1", "GATE"]

    asyncio.run(run())


def test_gate_reads_saved_mac_without_requesting_an_inventory_refresh():
    async def run():
        gate = GrentonClu("GATE", "521000001", "Gate", "192.0.2.2", 1234)
        entry = SimpleNamespace(
            data={"interface": {"clus": [{"id": gate.id, "serialNumber": gate.serial_number}]}},
            options={}, entry_id="test",
        )
        checks = firmware.FirmwareChecks(SimpleNamespace(), entry, object(), [gate], object())
        assert checks.clus == {gate.id: gate}
        report = {
            **profile("1.4.2-2346"), "sn": gate.serial_number, "hwType": 18,
            "mac": "02:00:00:00:00:02",
        }
        encryption = object()
        with (
            patch(
                "custom_components.homeassistant_grenton.firmware.inventory.fetch_report",
                new_callable=AsyncMock,
            ) as fetch,
            patch(
                "custom_components.homeassistant_grenton.firmware.inventory.download_file",
                AsyncMock(side_effect=[
                    json.dumps(report).encode(), json.dumps({**report, "sn": "wrong"}).encode(),
                ]),
            ) as download,
        ):
            assert (await read_clu_profile(gate, encryption))["mac"] == "02:00:00:00:00:02"
            assert await read_clu_profile(gate, encryption) is None
            fetch.assert_not_awaited()
            assert download.await_count == 2
            download.assert_awaited_with(gate, encryption, r"a:\CONFIG.JSON", timeout=4, max_bytes=1_000_000)

        flow = GrentonOptionsFlow()
        flow.hass = SimpleNamespace()
        flow.flow_id = "gate-options"
        flow.handler = "grenton"
        flow.context = {}
        with (
            patch.object(GrentonOptionsFlow, "config_entry", new_callable=PropertyMock, return_value=entry),
            patch("custom_components.homeassistant_grenton.options_flow.async_register_scene_editor", new_callable=AsyncMock),
        ):
            menu = await flow.async_step_init()
        assert menu["menu_options"] == ["clu_read_settings", "entity_list", "firmware_checks"]

    asyncio.run(run())


def test_clu_mac_links_matching_registry_devices_across_config_entries(tmp_path):
    async def run():
        entry = make_entry()
        omada_entry = make_entry("omada-entry")
        object.__setattr__(omada_entry, "domain", "tplink_omada")
        hass = await make_hass(tmp_path, [entry, omada_entry])
        registry = dr.async_get(hass)
        clu = GrentonClu("CLU1", "221000001", "Main CLU", "192.0.2.1", 1234)
        other_clu = GrentonClu("CLU2", "221000002", "Other CLU", "192.0.2.2", 1234)
        mac = (dr.CONNECTION_NETWORK_MAC, "02:ab:cd:ef:01:23")
        old_mac = (dr.CONNECTION_NETWORK_MAC, "02:ab:cd:ef:01:01")
        grenton_device = registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={("grenton", "clu_CLU1")},
            connections={old_mac},
        )
        other_device = registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={("grenton", "clu_CLU2")},
        )
        omada_device = registry.async_get_or_create(
            config_entry_id=omada_entry.entry_id, connections={mac},
        )
        inventory = {**profile("5.15.24-2635"), "mac": "02-AB-CD-EF-01-23"}
        async_register_clu_mac(hass, entry.entry_id, clu, {**inventory, "sn": other_clu.serial_number})
        assert registry.async_get(grenton_device.id).connections == {old_mac}
        async_register_clu_mac(hass, entry.entry_id, clu, inventory)
        async_register_clu_mac(hass, entry.entry_id, other_clu, {**inventory, "sn": other_clu.serial_number})
        assert registry.async_get(grenton_device.id).connections == {mac}
        assert registry.async_get(other_device.id).connections == set()
        assert {device.id for device in registry.async_get_devices(connections={mac})} == {
            grenton_device.id, omada_device.id,
        }
        await hass.async_stop()

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["weekly", "daily", "off"])
def test_schedule_options_show_only_the_applicable_time_fields(mode):
    async def run():
        checks = SimpleNamespace(set_schedule=Mock())
        entry = SimpleNamespace(
            options={"existing": True},
            runtime_data=SimpleNamespace(firmware_checks=checks),
        )
        flow = GrentonOptionsFlow()
        flow.flow_id = "firmware-options"
        flow.handler = "grenton"
        flow.context = {}
        with patch.object(GrentonOptionsFlow, "config_entry", new_callable=PropertyMock, return_value=entry):
            initial = await flow.async_step_firmware_checks()
            values = initial["data_schema"]({"catalog_interval": "8_hours", "inventory_interval": mode})
            result = await flow.async_step_firmware_checks(values)
            if mode != "off":
                assert result["step_id"] == "firmware_check_time"
                fields = result["data_schema"]({})
                assert fields["inventory_time"] == "04:00:00"
                assert ("inventory_day" in fields) is (mode == "weekly")
                result = await flow.async_step_firmware_check_time(fields)
            assert result["type"] == "create_entry"
            assert result["data"]["existing"] is True
            schedule = checks.set_schedule.call_args.args[0]
            assert schedule.catalog_hours == 8
            assert schedule.inventory_interval == mode

    asyncio.run(run())
