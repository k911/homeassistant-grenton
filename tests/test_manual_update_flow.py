"""Verify how the settings dialog runs and reports its read-only update check."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntries
from test_clu_scripts import make_entry, make_hass

from custom_components.homeassistant_grenton.config_flow import GrentonConfigFlow
from custom_components.homeassistant_grenton.domain.api.firmware_catalog import (
    parse_versions,
)
from custom_components.homeassistant_grenton.domain.clu import GrentonClu
from custom_components.homeassistant_grenton.firmware.checks import FirmwareCheckResult
from custom_components.homeassistant_grenton.interface_updates import CatalogStatus
from custom_components.homeassistant_grenton.update_check import async_check_updates


def _update_runtime():
    primary = GrentonClu("primary", "221000001", "Main CLU", "192.0.2.1", 1234)
    beta = GrentonClu("beta", "221000002", "Beta CLU", "192.0.2.2", 1234)
    offline = GrentonClu("offline", "221000003", "Offline CLU", "192.0.2.3", 1234)
    clus = {clu.id: clu for clu in (primary, beta, offline)}
    installed = {primary.id: "05.15.32-2647", beta.id: "5.16.04-2650", offline.id: "5.15.32-2647"}
    tfbus = {"bus": "TF-BUS", "sn": "461000001", "hwType": 25, "hwVer": 2, "fwType": 2, "fwVer": "1.2.13"}
    zwave = {**tfbus, "bus": "Z-WAVE", "sn": "461000002"}
    cached = {**tfbus, "sn": "461000003"}
    checks = SimpleNamespace(
        clus=clus,
        profiles={
            primary.id: {"modules": [tfbus, zwave]},
            beta.id: {"modules": []},
            offline.id: {"modules": [cached]},
        },
        installed=installed.get,
        latest=lambda _: "5.16.03-2644",
        catalog=parse_versions("ANALOG_IN_DIN-25-2-2-2.0.1-2640A.fw"),
        async_check_now=AsyncMock(return_value=FirmwareCheckResult(True, frozenset({primary.id, beta.id}))),
    )
    return SimpleNamespace(
        interface_catalog=SimpleNamespace(async_check_latest=AsyncMock()),
        firmware_checks=checks,
        native_modules={},
    )


def _translation_loader():
    integration = SimpleNamespace(
        file_path=Path(__file__).parents[1] / "custom_components/homeassistant_grenton",
        has_translations=True,
        name="Grenton",
    )
    return patch(
        "homeassistant.helpers.translation.async_get_integrations",
        AsyncMock(return_value={"grenton": integration}),
    )


def test_update_check_options_show_progress_and_summary_without_saving_settings(tmp_path):
    async def run():
        entry = make_entry(interface={"clus": [{"serialNumber": "221000001"}]})
        hass = await make_hass(tmp_path, [])
        hass.config.language = "pl"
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
        with _translation_loader():
            progress = await manager.async_configure(flow_id, {"next_step_id": "check_updates_now"})
            assert progress["type"] == "progress"
            assert progress["progress_action"] == "check_updates_now"
            release.set()
            await hass.async_block_till_done(wait_background_tasks=True)

        summary = await manager.async_configure(flow_id)
        assert summary["step_id"] == "check_updates_summary"
        values = summary["description_placeholders"]
        catalog = values["catalog_summary"]
        assert "Zainstalowana wersja **1.0.1-1001**" in catalog
        assert "Najnowsza opublikowana wersja **1.0.2-1002**" in catalog
        assert "Dostępna jest aktualizacja katalogu." in catalog
        assert "](/config/updates)" in catalog
        firmware = values["firmware_summary"]
        stats, updates_heading, update_rows, unverified_heading, unverified_rows = firmware.split("\n\n")
        assert "Sprawdzone urządzenia **3 z 6**" in stats
        assert "Sterowniki CLU bez pełnej listy urządzeń **1**" in stats
        assert updates_heading == "**Dostępne aktualizacje oprogramowania sprzętowego (2)**"
        assert update_rows.splitlines() == [
            "- Main CLU (5.15.32-2647 → 5.16.03-2644)",
            r"- TF\-BUS 461000001 (1.2.13 → 2.0.1-2640A)",
        ]
        assert unverified_heading == "**Niezweryfikowane urządzenia (3)**"
        zwave, offline_clu, cached_module = unverified_rows.splitlines()
        assert r"Z\-WAVE 461000002 (ostatnia znana wersja **1\.2\.13**)" in zwave
        assert "Katalog Grenton nie pozwala zweryfikować aktualizacji Z-Wave." in zwave
        assert r"Offline CLU (ostatnia znana wersja **5\.15\.32\-2647**)" in offline_clu
        assert r"TF\-BUS 461000003 (ostatnia znana wersja **1\.2\.13**)" in cached_module
        assert "Beta CLU" not in firmware
        await manager.async_configure(flow_id, {})
        assert entry.options == settings
        runtime.interface_catalog.async_check_latest.assert_awaited_once()
        runtime.firmware_checks.async_check_now.assert_awaited_once()
        await hass.async_stop()

    asyncio.run(run())


def test_unavailable_catalogs_do_not_look_up_to_date(tmp_path):
    async def run():
        hass = await make_hass(tmp_path, [])
        runtime = _update_runtime()
        runtime.interface_catalog.async_check_latest.return_value = CatalogStatus(
            tmp_path / "device-interfaces-1.0.1-1001", None,
        )
        runtime.firmware_checks.profiles["primary"]["modules"][1].pop("fwVer")
        runtime.firmware_checks.async_check_now.return_value = FirmwareCheckResult(False, frozenset())
        with _translation_loader():
            result = await async_check_updates(hass, runtime)
        assert "Installed version **1.0.1-1001**" in result["catalog_summary"]
        assert "Could not check the latest catalog version." in result["catalog_summary"]
        assert "Could not check for firmware updates." in result["firmware_summary"]
        assert "Devices checked **0 of 6**" in result["firmware_summary"]
        assert "**Unverified devices (6)**" in result["firmware_summary"]
        assert r"Z\-WAVE 461000002 (firmware version unknown)" in result["firmware_summary"]
        await hass.async_stop()

    asyncio.run(run())


def test_current_catalog_and_all_verified_devices_omit_unavailable_lines(tmp_path):
    async def run():
        hass = await make_hass(tmp_path, [])
        hass.config.language = "pl"
        runtime = _update_runtime()
        runtime.firmware_checks.clus.pop("offline")
        runtime.firmware_checks.profiles["primary"]["modules"].pop()
        runtime.interface_catalog.async_check_latest.return_value = CatalogStatus(
            tmp_path / "device-interfaces-1.0.2-1002", "1.0.2-1002",
        )
        with _translation_loader():
            result = await async_check_updates(hass, runtime)
        assert result["catalog_summary"].endswith("Brak aktualizacji katalogu.")
        assert "/config/updates" not in result["catalog_summary"]
        assert "Sprawdzone urządzenia **3 z 3**" in result["firmware_summary"]
        assert "Niezweryfikowane urządzenia" not in result["firmware_summary"]
        await hass.async_stop()

    asyncio.run(run())
