"""Verify how the settings dialog runs and reports its read-only update check."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.config_entries import ConfigEntries
from test_clu_scripts import make_entry, make_hass

from custom_components.homeassistant_grenton.config_flow import GrentonConfigFlow
from custom_components.homeassistant_grenton.domain.api.firmware_catalog import (
    parse_versions,
)
from custom_components.homeassistant_grenton.domain.clu import GrentonClu
from custom_components.homeassistant_grenton.entities.modules.physical_devices import (
    NativeModule,
)
from custom_components.homeassistant_grenton.firmware.checks import FirmwareCheckResult
from custom_components.homeassistant_grenton.interface_updates import CatalogStatus
from custom_components.homeassistant_grenton.update import (
    GrentonFirmwareUpdate,
    GrentonModuleFirmwareUpdate,
)
from custom_components.homeassistant_grenton.update_check import async_check_updates


def _update_runtime():
    primary = GrentonClu("primary", "221000001", "Main CLU", "192.0.2.1", 1234)
    beta = GrentonClu("beta", "221000002", "Beta CLU", "192.0.2.2", 1234)
    offline = GrentonClu("offline", "221000003", "Offline CLU", "192.0.2.3", 1234)
    clus = {clu.id: clu for clu in (primary, beta, offline)}
    installed = {primary.id: "05.15.32-2647", beta.id: "5.16.04-2650", offline.id: "5.15.32-2647"}
    checks = SimpleNamespace(
        clus=clus,
        installed=installed.get,
        latest=lambda _: "5.16.03-2644",
        catalog=parse_versions("ANALOG_IN_DIN-25-2-2-2.0.1-2640A.fw"),
        async_check_now=AsyncMock(return_value=FirmwareCheckResult(True, frozenset({primary.id, beta.id}))),
        module_installed=Mock(return_value="1.2.13"),
    )
    native = NativeModule("analog", {
        "clu_id": primary.id, "serial": "461000001", "bus": "TF-BUS", "model": "ANALOG_IN_DIN",
        "hardware_type": 25, "hardware_revision": 2, "firmware_type": 2, "firmware_api": 1,
    }, [])
    module = GrentonModuleFirmwareUpdate(checks, native)
    return SimpleNamespace(
        interface_catalog=SimpleNamespace(async_check_latest=AsyncMock()),
        firmware_checks=checks,
        clu_entities=[GrentonFirmwareUpdate(checks, clu) for clu in clus.values()],
        physical_entities=[module],
    )


def test_update_check_options_show_progress_and_summary_without_saving_settings(tmp_path):
    async def run():
        entry = make_entry(interface={"clus": [{"serialNumber": "221000001"}]})
        hass = await make_hass(tmp_path, [])
        hass.config_entries = ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        with patch.object(hass.config_entries, "async_setup", new_callable=AsyncMock):
            await hass.config_entries.async_add(entry)
        settings = {"firmware_schedule": {"catalog_interval": "off", "inventory_interval": "off"}}
        hass.config_entries.async_update_entry(entry, options=settings)
        runtime = entry.runtime_data = _update_runtime()
        release = asyncio.Event()

        async def catalog():
            await release.wait()
            return CatalogStatus(tmp_path / "device-interfaces-1.0.1-1001", "1.0.2-1002")

        runtime.interface_catalog.async_check_latest.side_effect = catalog
        manager = hass.config_entries.options
        with patch("homeassistant.config_entries._async_get_flow_handler", return_value=GrentonConfigFlow):
            menu = await manager.async_init(entry.entry_id)
        assert menu["menu_options"] == ["check_updates_now", "firmware_checks"]
        flow_id = menu["flow_id"]
        progress = await manager.async_configure(flow_id, {"next_step_id": "check_updates_now"})
        assert progress["type"] == "progress"
        assert progress["progress_action"] == "check_updates_now"
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

        summary = await manager.async_configure(flow_id)
        assert summary["step_id"] == "check_updates_summary"
        values = summary["description_placeholders"]
        assert values["catalog_installed"] == "1.0.1-1001"
        assert values["catalog_latest"] == "1.0.2-1002"
        assert values["catalog_updates"] == "1"
        assert values["firmware_checked"] == "3"
        assert values["firmware_total"] == "4"
        assert values["firmware_updates"] == "2"
        assert values["firmware_unavailable"] == "1"
        assert "Main CLU (5.15.32-2647 → 5.16.03-2644)" in values["firmware_update_list"]
        assert "1.2.13 → 2.0.1-2640A" in values["firmware_update_list"]
        assert "Beta CLU" not in values["firmware_update_list"]
        assert "Offline CLU" not in values["firmware_update_list"]
        await manager.async_configure(flow_id, {})
        assert entry.options == settings
        runtime.interface_catalog.async_check_latest.assert_awaited_once()
        runtime.firmware_checks.async_check_now.assert_awaited_once()
        await hass.async_stop()

    asyncio.run(run())


def test_unavailable_catalogs_do_not_look_up_to_date(tmp_path):
    async def run():
        runtime = _update_runtime()
        runtime.interface_catalog.async_check_latest.return_value = CatalogStatus(
            tmp_path / "device-interfaces-1.0.1-1001", None,
        )
        runtime.firmware_checks.async_check_now.return_value = FirmwareCheckResult(False, frozenset())
        result = await async_check_updates(runtime)
        assert result["catalog_installed"] == "1.0.1-1001"
        assert result["catalog_latest"] == result["catalog_updates"] == "—"
        assert result["firmware_updates"] == "—"
        assert result["firmware_checked"] == "0"
        assert result["firmware_total"] == result["firmware_unavailable"] == "4"

    asyncio.run(run())
