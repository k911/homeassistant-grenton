"""Verify read-only firmware checks initiated from the integration dialog."""

import asyncio
from datetime import time
from unittest.mock import AsyncMock, patch

from test_firmware_checks import CATALOG, checks_for, profile

from custom_components.homeassistant_grenton.domain.api.firmware_catalog import (
    parse_versions,
)
from custom_components.homeassistant_grenton.firmware import checks as firmware
from custom_components.homeassistant_grenton.firmware.schedule import FirmwareSchedule


def started_checks(version="5.15.24-2635", *, gate=False):
    checks, clu = checks_for(version, gate=gate)
    checks.set_schedule(FirmwareSchedule(0, "off", 0, time()))
    checks._started = True
    checks.hass.data = {}
    checks.hass.async_create_background_task = lambda coro, name: asyncio.create_task(coro, name=name)
    return checks, clu


def test_manual_check_forces_refresh_with_schedule_off_and_shares_inflight_results():
    async def run():
        checks, clu = started_checks()
        checks._retry_at[clu.id] = float("inf")
        cache = firmware.CatalogCache()
        cache.catalog = CATALOG
        cache._attempted = firmware.monotonic()
        checks.hass.data[firmware._CATALOG_CACHE] = cache
        new_catalog = parse_versions("CLU_ZWAVE_2-19-1-3-5.16.03-2644.fw")
        network_started = asyncio.Event()
        network_finish = asyncio.Event()

        async def fetch_index(*_args):
            network_started.set()
            await network_finish.wait()
            return new_catalog

        with (
            patch.object(firmware, "async_get_clientsession"),
            patch.object(firmware, "fetch_versions", AsyncMock(side_effect=fetch_index)) as fetch,
            patch.object(firmware, "read_clu_profile", AsyncMock(return_value=profile("5.15.24-2635"))) as read,
            patch.object(firmware, "async_dispatcher_send") as dispatch,
        ):
            first = asyncio.create_task(checks.async_check_now())
            await network_started.wait()
            second = asyncio.create_task(checks.async_check_now())
            await asyncio.sleep(0)
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
            network_finish.set()
            result = await second

        assert result == firmware.FirmwareCheckResult(True, frozenset({clu.id}))
        fetch.assert_awaited_once()
        read.assert_awaited_once_with(clu, checks.encryption)
        assert checks.latest(clu.id) == "5.16.03-2644"
        assert not checks.schedule.catalog_hours
        assert checks.schedule.inventory_interval == "off"
        assert clu.id not in checks._retry_at
        dispatch.assert_called_with(checks.hass, checks.signal)
        await checks.async_shutdown()

    asyncio.run(run())


def test_manual_check_reports_failed_catalog_and_skips_offline_and_restarting_clus():
    async def run():
        checks, clu = started_checks()
        with (
            patch.object(firmware, "async_get_clientsession"),
            patch.object(
                firmware, "fetch_versions", AsyncMock(side_effect=[OSError("offline"), CATALOG, CATALOG]),
            ) as fetch,
            patch.object(firmware, "read_clu_profile", AsyncMock()) as read,
            patch.object(firmware, "async_dispatcher_send"),
        ):
            assert await checks.async_check_now() == firmware.FirmwareCheckResult(False, frozenset())
            assert checks.catalog is None
            checks.coordinator.connection_health[clu.id].connected = False
            assert await checks.async_check_now() == firmware.FirmwareCheckResult(True, frozenset())
            checks.coordinator.connection_health[clu.id].connected = True
            checks._recovery_at[clu.id] = firmware.monotonic() + firmware.RESTART_DELAY
            assert await checks.async_check_now() == firmware.FirmwareCheckResult(True, frozenset())
        read.assert_not_awaited()
        assert fetch.await_count == 3
        await checks.async_shutdown()

    asyncio.run(run())


def test_manual_inventory_waits_for_an_automatic_read_and_can_retry_it():
    async def run():
        checks, clu = started_checks()
        checks._scheduled.add(clu.id)
        first_read_started = asyncio.Event()
        first_read_finish = asyncio.Event()

        async def read_profile(*_args):
            if not first_read_started.is_set():
                first_read_started.set()
                await first_read_finish.wait()
                return None
            return profile("5.15.24-2635")

        with (
            patch.object(firmware, "async_get_clientsession"),
            patch.object(firmware, "fetch_versions", AsyncMock(return_value=CATALOG)),
            patch.object(firmware, "read_clu_profile", AsyncMock(side_effect=read_profile)) as read,
            patch.object(firmware, "async_dispatcher_send"),
        ):
            checks._start_inventory()
            await first_read_started.wait()
            manual = asyncio.create_task(checks.async_check_now())
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            read.assert_awaited_once()
            first_read_finish.set()
            assert await manual == firmware.FirmwareCheckResult(True, frozenset({clu.id}))
        assert read.await_count == 2
        await checks.async_shutdown()

    asyncio.run(run())


def test_manual_gate_check_requires_fresh_version_feedback():
    async def run():
        checks, gate = started_checks("1.3.1-2243", gate=True)
        snapshot = checks.profiles[gate.id]

        async def read_version(*_args, **_kwargs):
            checks.coordinator.get_value_for_component.return_value = "1.4.2-2346"
            return True

        checks.coordinator.async_refresh_clu_state.side_effect = read_version
        with (
            patch.object(firmware, "async_get_clientsession"),
            patch.object(firmware, "fetch_versions", AsyncMock(return_value=checks.catalog)),
            patch.object(firmware, "read_clu_profile", AsyncMock(return_value=snapshot)) as read,
            patch.object(firmware, "async_dispatcher_send"),
        ):
            assert await checks.async_check_now() == firmware.FirmwareCheckResult(True, frozenset())
        read.assert_awaited_once_with(gate, checks.encryption)
        checks.coordinator.async_refresh_clu_state.assert_awaited_once()
        assert checks.latest(gate.id) is None
        await checks.async_shutdown()

    asyncio.run(run())


def test_manual_check_stops_when_the_entry_unloads():
    async def run():
        checks, _ = started_checks()
        network_started = asyncio.Event()

        async def wait_for_index(*_args):
            network_started.set()
            await asyncio.Future()

        with (
            patch.object(firmware, "async_get_clientsession"),
            patch.object(firmware, "fetch_versions", AsyncMock(side_effect=wait_for_index)) as fetch,
        ):
            dialog = asyncio.create_task(checks.async_check_now())
            await network_started.wait()
            await checks.async_shutdown()
            await asyncio.gather(dialog, return_exceptions=True)
            assert dialog.cancelled()
            assert await checks.async_check_now() == firmware.FirmwareCheckResult(False, frozenset())
        fetch.assert_awaited_once()

    asyncio.run(run())


def test_manual_inventory_tracks_tfbus_only_profiles_without_falling_back():
    checks, clu = checks_for("5.15.24-2635")
    module = {
        "clu_id": clu.id, "clu_serial": clu.serial_number, "serial": "261000001",
        "bus": "TF-BUS", "firmware": "1.2.13",
    }
    signature = (25, 2, 2)
    assert checks.module_installed(module, signature) == "1.2.13"
    assert checks.module_installed(module, signature, allow_cached=False) is None
    checks.profiles[clu.id]["tfbus_modules"] = [{
        "bus": "TF-BUS", "sn": module["serial"], "hwType": 25, "hwVer": 2,
        "fwType": 2, "fwVer": "2.0.1",
    }]
    assert checks.module_installed(module, signature) == "2.0.1"
    assert checks.module_installed(module, signature, allow_cached=False) == "2.0.1"
    assert checks.module_installed(module, (25, 1, 2), allow_cached=False) is None
    checks.profiles[clu.id]["tfbus_modules"] = []
    assert checks.module_installed(module, signature) is None
