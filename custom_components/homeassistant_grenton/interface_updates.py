"""Keep a shared local copy of the Grenton interface catalog."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import aiohttp
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DOMAIN
from .domain.api.firmware_catalog import version_key
from .domain.api.interface_catalog import (
    cached_catalog,
    fetch_catalog_archive,
    fetch_catalog_name,
    publish_catalog,
)

_LOGGER = logging.getLogger(__name__)
_CATALOG = f"{DOMAIN}_interface_catalog"
CATALOG_ERRORS = (aiohttp.ClientError, OSError, ValueError)


@dataclass(frozen=True)
class CatalogStatus:
    installed: Path | None
    latest: str | None


def catalog_version(name: str) -> str:
    return name.removesuffix(".zip").removeprefix("device-interfaces-")


def catalog_version_is_newer(latest: str, installed: str) -> bool:
    try:
        return version_key(latest) > version_key(installed)
    except ValueError:
        return latest != installed


class InterfaceCatalogCoordinator(DataUpdateCoordinator[CatalogStatus]):
    """Check the vendor pointer daily and install ZIPs on request."""

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=None, name="Grenton interfaces",
            update_interval=timedelta(days=1), always_update=False,
        )
        self.cache = Path(hass.config.path(".storage", "grenton.interfaces"))
        self._lock = asyncio.Lock()
        self.data = CatalogStatus(None, None)

    async def async_cached_catalog(self) -> Path | None:
        return await self.hass.async_add_executor_job(cached_catalog, self.cache)

    async def async_load_installed(self) -> Path | None:
        async with self._lock:
            installed = await self.async_cached_catalog()
            if installed != self.data.installed:
                self.async_set_updated_data(CatalogStatus(installed, self.data.latest))
            return installed

    async def async_ensure_catalog(self) -> Path:
        """Use the installed catalog when available, even offline."""
        async with self._lock:
            if installed := await self.async_cached_catalog():
                return installed
            data = await self._download_latest()
        self.async_set_updated_data(data)
        assert data.installed is not None
        return data.installed

    async def _download_latest(self) -> CatalogStatus:
        session = async_get_clientsession(self.hass)
        async with asyncio.timeout(15):
            name = await fetch_catalog_name(session)
        return await self._install(session, name)

    async def _install(self, session: aiohttp.ClientSession, name: str) -> CatalogStatus:
        release = self.cache / Path(name).stem
        installed = await self.async_cached_catalog()
        if installed != release:
            payload = None
            if not await self.hass.async_add_executor_job(release.is_dir):
                async with asyncio.timeout(15):
                    payload = await fetch_catalog_archive(session, name)
            installed = await self.hass.async_add_executor_job(publish_catalog, self.cache, name, payload)
        return CatalogStatus(installed, catalog_version(name))

    async def _async_update_data(self) -> CatalogStatus:
        return await self._async_check_catalog(install_missing=True)

    async def async_check_latest(self) -> CatalogStatus:
        """Refresh the advertised catalog version without installing it."""
        data = await self._async_check_catalog(install_missing=False)
        self.async_set_updated_data(data)
        return data

    async def _async_check_catalog(self, *, install_missing: bool) -> CatalogStatus:
        async with self._lock:
            installed = await self.async_cached_catalog()
            session = async_get_clientsession(self.hass)
            try:
                async with asyncio.timeout(15):
                    name = await fetch_catalog_name(session)
                if install_missing and installed is None:
                    data = await self._install(session, name)
                    self._reload_entries()
                    return data
            except CATALOG_ERRORS as error:
                _LOGGER.debug("Could not check the Grenton interface catalog (%s)", error)
                return CatalogStatus(installed, None)
        return CatalogStatus(installed, catalog_version(name))

    async def async_install_latest(self) -> None:
        async with self._lock:
            previous = await self.async_cached_catalog()
            data = await self._download_latest()
        self.async_set_updated_data(data)
        if previous != data.installed:
            self._reload_entries()

    @callback
    def _reload_entries(self) -> None:
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if entry.state is ConfigEntryState.LOADED:
                self.hass.config_entries.async_schedule_reload(entry.entry_id)


@callback
def async_get_interface_catalog(hass: HomeAssistant) -> InterfaceCatalogCoordinator:
    if _CATALOG not in hass.data:
        hass.data[_CATALOG] = InterfaceCatalogCoordinator(hass)
    return hass.data[_CATALOG]
