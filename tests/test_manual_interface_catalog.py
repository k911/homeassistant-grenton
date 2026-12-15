"""Manual interface catalog checks refresh the version without installing it."""

import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.homeassistant_grenton.interface_updates import (
    CatalogStatus,
    InterfaceCatalogCoordinator,
)


@pytest.mark.parametrize("has_cache", [False, True])
@pytest.mark.parametrize("online", [False, True])
def test_manual_catalog_check_reports_current_versions(tmp_path, has_cache, online):
    async def run():
        hass = HomeAssistant(str(tmp_path))
        catalog = InterfaceCatalogCoordinator(hass)
        installed = tmp_path / "device-interfaces-1.0.70-2648" if has_cache else None
        catalog.data = CatalogStatus(installed, "1.0.71-2649")
        session = object()
        fetch = AsyncMock(
            return_value="device-interfaces-1.0.72-2650.zip",
            side_effect=None if online else TimeoutError,
        )
        listener = Mock()
        unsubscribe = catalog.async_add_listener(listener)
        try:
            with (
                patch.object(catalog, "async_cached_catalog", AsyncMock(return_value=installed)),
                patch.object(catalog, "_install", AsyncMock()) as install,
                patch.object(catalog, "_reload_entries") as reload_entries,
                patch("custom_components.homeassistant_grenton.interface_updates.async_get_clientsession", return_value=session),
                patch("custom_components.homeassistant_grenton.interface_updates.fetch_catalog_name", fetch),
            ):
                result = await catalog.async_check_latest()
            assert catalog.data == result == CatalogStatus(installed, "1.0.72-2650" if online else None)
            fetch.assert_awaited_once_with(session)
            install.assert_not_called()
            reload_entries.assert_not_called()
            listener.assert_called_once_with()
        finally:
            unsubscribe()
            await hass.async_stop()

    asyncio.run(run())
