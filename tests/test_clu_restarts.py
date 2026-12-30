"""Uptime-based restart observations without live CLU traffic."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from test_clu_scripts import make_entry, make_hass
from test_clu_state import coordinator, make_clu
from test_clu_variables import set_options

from custom_components.homeassistant_grenton.entities.clu.clu_diagnostics import (
    CluLastRestart,
    connection_diagnostics,
)
from custom_components.homeassistant_grenton.entities.clu.clu_state import (
    GrentonCluDebugLogging,
    GrentonCluUptime,
)
from custom_components.homeassistant_grenton.restarts import CluRestartMonitor
from custom_components.homeassistant_grenton.state import (
    MISSING_STATE,
    GrentonCluStateAttributeKey,
)


async def fixture(tmp_path, interval=60):
    entry = make_entry()
    hass = await make_hass(tmp_path, [entry])
    clu = make_clu("clu1")
    coord = coordinator(hass, entry, [clu])
    coord._slow_read_intervals[clu.id] = interval
    return hass, entry, clu, coord


@pytest.mark.parametrize(
    "seconds,interval,detected",
    [(65, 60, True), (66, 60, False), (15, 10, True), (16, 10, False), (0, 60, True)],
)
def test_startup_window_and_estimated_boot_time(
    tmp_path, caplog, seconds, interval, detected
):
    async def run():
        hass, _entry, clu, coord = await fixture(tmp_path, interval=interval)
        now = datetime(2026, 11, 3, 12, tzinfo=UTC)
        key = GrentonCluStateAttributeKey(clu.id, "0")
        with patch(
            "custom_components.homeassistant_grenton.restarts.datetime"
        ) as clock:
            clock.now.return_value = now
            coord.restarts.observe(clu.id, [key], [seconds])
            coord.restarts.observe(clu.id, [key], [seconds])
            coord.restarts.observe(clu.id, [key], [seconds + 1])
        record = coord.restarts.records[clu.id]
        assert record.boot_time == now - timedelta(seconds=seconds)
        assert (record.detected_at is not None) is detected
        assert coord.restarts.diagnostics(clu.id)["restart"] == {
            "boot_time": record.boot_time.isoformat(),
            "detected_at": now.isoformat() if detected else None,
            "previous_uptime_seconds": None,
            "uptime_at_detection_seconds": seconds if detected else None,
            "evidence": "recent_boot_after_startup" if detected else None,
        }
        assert sum("restart" in rec.message for rec in caplog.records) == int(detected)
        sensor = CluLastRestart(coord, clu, "clu_last_restart")
        assert sensor.native_value == record.boot_time
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


def test_invalid_samples_do_not_replace_baseline_or_emit_repeated_warning(
    tmp_path, caplog
):
    async def run():
        hass, _entry, clu, coord = await fixture(tmp_path)
        key = GrentonCluStateAttributeKey(clu.id, "0")
        coord.restarts.observe(clu.id, [key], [220104])
        for value in (
            MISSING_STATE,
            None,
            True,
            -1,
            1.5,
            "bad",
            float("nan"),
            float("inf"),
            10**100,
        ):
            coord.restarts.observe(clu.id, [key], [value])
            assert coord.restarts.last_uptime[clu.id] == 220104
        coord.restarts.observe(
            clu.id, [key], [200]
        )  # Beyond startup window, still a drop.
        coord.restarts.observe(clu.id, [key], [200])
        coord.restarts.observe(clu.id, [key], [201])
        assert len([r for r in caplog.records if "CLU restart" in r.message]) == 1
        assert coord.restarts.records[clu.id].previous_uptime == 220104
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


def test_poll_and_push_share_baseline_ignore_unrelated_objects(tmp_path, caplog):
    async def run():
        hass, _entry, clu, coord = await fixture(tmp_path)
        uptime = GrentonCluUptime(coord, clu)
        api = coord._apis[clu.id]
        api.poll_component_states = AsyncMock(return_value=[1000])
        await coord._send_slow_poll(clu.id)
        await coord._process_report(
            clu.id, [GrentonCluStateAttributeKey("OTHER", "0")], [0]
        )
        assert coord.restarts.last_uptime[clu.id] == 1000
        key = coord._state_key(uptime.state_object)
        await coord._process_report(clu.id, [key], [12])
        api.poll_component_states.return_value = [13]
        await coord._send_slow_poll(clu.id)
        assert sum("CLU restart" in r.message for r in caplog.records) == 1
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


def test_legacy_capture_setting_only_records_restart_evidence(tmp_path, caplog):
    async def run():
        hass, entry, clu, coord = await fixture(tmp_path)
        set_options(entry, {"clu_debug_capture": {clu.id: True}})
        GrentonCluUptime(coord, clu)
        key = GrentonCluStateAttributeKey(clu.id, "0")
        with (
            patch(
                "custom_components.homeassistant_grenton.domain.api.clu_files._prepare_download",
                new_callable=AsyncMock,
            ) as download,
            patch.object(coord.telnet_logs, "async_start") as start_telnet,
        ):
            await coord._process_report(clu.id, [key], [1000])
            await coord._process_report(clu.id, [key], [5])
            await asyncio.sleep(0)
        download.assert_not_awaited()
        start_telnet.assert_not_called()
        assert "CLU restart" in caplog.text

        entities = connection_diagnostics(coord, clu)
        assert f"clu_{clu.id}_debug_capture" not in {e.unique_id for e in entities}
        sensor = next(entity for entity in entities if isinstance(entity, CluLastRestart))
        assert sensor.extra_state_attributes == {
            "detected_at": coord.restarts.records[clu.id].detected_at.isoformat(),
            "previous_uptime": 1000,
            "uptime_at_detection": 5,
        }
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


@pytest.mark.parametrize("debug_enabled", [True, False])
def test_restart_restores_standalone_debug_only_when_requested(tmp_path, debug_enabled):
    async def run():
        hass, _entry, clu, coord = await fixture(tmp_path)
        switch = GrentonCluDebugLogging(coord, clu)
        api = coord._apis[clu.id]
        api.execute_action = AsyncMock(return_value=True)
        api.poll_component_states = AsyncMock(return_value=[4])
        uptime = GrentonCluStateAttributeKey(clu.id, "0")
        try:
            await switch.async_turn_on()
            await coord._process_report(clu.id, [uptime], [5])
            assert not coord._debug_restore_tasks
            await coord._process_report(clu.id, [uptime], [500])
            if not debug_enabled:
                api.poll_component_states.return_value = [0]
                await switch.async_turn_off()
            api.execute_action.reset_mock()
            api.execute_action.side_effect = [False, True]

            with patch("custom_components.homeassistant_grenton.coordinator.DEBUG_RETRY_INTERVAL", 0):
                await coord._process_report(clu.id, [uptime], [10])
                await coord._process_report(clu.id, [uptime], [11])
                if debug_enabled:
                    await asyncio.wait_for(coord._debug_restore_tasks[clu.id], 1)
                    assert api.execute_action.await_count == 2
                    assert switch.is_on
                else:
                    api.execute_action.assert_not_awaited()
                    assert not switch.is_on
                assert not coord._debug_restore_tasks
                assert not coord.telnet_logs.is_on(clu.id)
        finally:
            await coord.async_shutdown()
            await hass.async_stop()

    asyncio.run(run())


def test_runtime_interval_change_and_controller_identity_are_respected():
    clu = make_clu("clu1")
    second = make_clu("clu2", prefix="521")
    intervals = {clu.id: 60, second.id: 10}
    monitor = CluRestartMonitor([clu, second], intervals)
    monitor.observe(clu.id, [GrentonCluStateAttributeKey(clu.id, "0")], [66])
    monitor.observe(second.id, [GrentonCluStateAttributeKey(second.id, "0")], [16])
    assert all(r.detected_at is None for r in monitor.records.values())
    assert monitor.last_uptime == {clu.id: 66, second.id: 16}
    monitor.observe(second.id, [GrentonCluStateAttributeKey(clu.id, "0")], [0])
    assert monitor.last_uptime[second.id] == 16
    # A replacement coordinator uses the current interval with a new baseline.
    intervals[clu.id] = 120
    fresh = CluRestartMonitor([clu, second], intervals)
    fresh.observe(clu.id, [GrentonCluStateAttributeKey(clu.id, "0")], [66])
    assert fresh.records[clu.id].detected_at is not None
    assert fresh.records[second.id].boot_time is None
