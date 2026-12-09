"""Regression coverage for read-only firmware offers and CLU traffic."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

import pytest

from custom_components.homeassistant_grenton import firmware
from custom_components.homeassistant_grenton.domain.api.firmware_catalog import (
    compatible_release,
    parse_versions,
)
from custom_components.homeassistant_grenton.domain.clu import GrentonClu
from custom_components.homeassistant_grenton.firmware_inventory import (
    CONF_CLU_INVENTORY,
    collect_setup_inventory,
    read_clu_profile,
)
from custom_components.homeassistant_grenton.options_flow import GrentonOptionsFlow
from custom_components.homeassistant_grenton.update import GrentonFirmwareUpdate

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


def checks_for(version):
    clu = GrentonClu("CLU1", "221000001", "Test CLU", "192.0.2.1", 1234)
    entry = SimpleNamespace(
        data={CONF_CLU_INVENTORY: {clu.id: profile(version)}},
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
    checks.catalog = CATALOG
    return checks, clu


@pytest.mark.parametrize(
    ("signature", "installed", "expected"),
    [
        ((19, 1, 3), "05.15.22-2600", "5.15.24-2635"),
        ((19, 1, 3), "5.15.32-2647", None),  # Beta ahead of stable.
        ((19, 1, 3), "5.15.23-2610", None),  # Older, but absent from the index.
        ((19, 1, 3), "5.15.22", None),      # Build unknown.
        ((19, 2, 3), "5.15.22-2600", None),  # Known on different hardware.
    ],
)
def test_catalog_match_requires_a_listed_installed_build(signature, installed, expected):
    assert compatible_release(CATALOG, signature, installed) == expected


@pytest.mark.parametrize(
    ("installed", "offers_update"),
    [("05.15.22-2600", True), ("5.15.23-2610", False), ("5.15.32-2647", False)],
)
def test_new_offer_is_confirmed_once(installed, offers_update):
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
        assert read.await_count == int(offers_update)
        assert (entity.state == "on") is offers_update
        assert entity.installed_version == installed

    asyncio.run(run())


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
            assert checks.latest(clu.id) is None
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
            "custom_components.homeassistant_grenton.firmware_inventory.fetch_report",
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
            "tfbusDevices": [{"sn": 261000002, "fwVer": " 1.2.7 "}, {"sn": 0}],
            "zwaveDevices": [{"sn": "330000004"}, {"sn": True}, {}],
        }
        with patch(
            "custom_components.homeassistant_grenton.firmware_inventory.fetch_report",
            AsyncMock(return_value=response),
        ):
            captured = await read_clu_profile(clu, object())
        assert captured["modules"] == [
            {"bus": "TF-BUS", "sn": "261000002", "fwVer": "1.2.7"},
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
        previous_gate = {**profile("1.4.2-2346"), "sn": "521000001", "hwType": 18}
        with patch(
            "custom_components.homeassistant_grenton.firmware_inventory.read_clu_profile",
            AsyncMock(side_effect=[new, None]),
        ) as read:
            assert await collect_setup_inventory(interface, {}) == {"CLU1": new}
            assert await collect_setup_inventory(
                interface, {"CLU1": new, "GATE": previous_gate, "removed": new},
            ) == {"CLU1": new}
            assert [call.args[0].id for call in read.await_args_list] == ["CLU1", "CLU1"]

    asyncio.run(run())


def test_gate_only_entry_has_no_firmware_inventory_checks_or_menu():
    async def run():
        gate = GrentonClu("GATE", "521000001", "Gate", "192.0.2.2", 1234)
        entry = SimpleNamespace(
            data={"interface": {"clus": [{"id": gate.id, "serialNumber": gate.serial_number}]}},
            options={}, entry_id="test",
        )
        checks = firmware.FirmwareChecks(SimpleNamespace(), entry, object(), [gate], object())
        checks.start()
        assert not checks.clus and not checks._started
        with patch(
            "custom_components.homeassistant_grenton.firmware_inventory.fetch_report",
            new_callable=AsyncMock,
        ) as fetch:
            assert await read_clu_profile(gate, object()) is None
            fetch.assert_not_awaited()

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
        assert menu["menu_options"] == ["clu_read_settings", "entity_list"]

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
