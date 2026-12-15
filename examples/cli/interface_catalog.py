"""Manage the CLI cache for Grenton Object Manager's native interfaces."""

import asyncio
import logging
from pathlib import Path

import _integration_path  # noqa: F401
import aiohttp
from homeassistant_grenton.domain.api.interface_catalog import (
    cached_catalog as _cached_catalog,
    fetch_catalog_archive,
    fetch_catalog_name,
    publish_catalog,
)

_LOGGER = logging.getLogger(__name__)
CATALOG_CACHE = Path.home() / ".grenton" / "cache" / "device-interfaces"


def cached_catalog(cache: Path = CATALOG_CACHE) -> Path | None:
    return _cached_catalog(cache)


async def update_catalog(timeout: float, cache: Path = CATALOG_CACHE) -> Path:
    """Check the pointer, downloading the ZIP only for an uncached version."""
    async with asyncio.timeout(timeout), aiohttp.ClientSession() as session:
        name = await fetch_catalog_name(session)
        release = cache / Path(name).stem
        if cached_catalog(cache) == release:
            _LOGGER.info("Interface catalog is up to date (%s)", name)
            return release
        payload = None if release.is_dir() else await fetch_catalog_archive(session, name)
    catalog = publish_catalog(cache, name, payload)
    _LOGGER.info("Using interface catalog %s", name)
    return catalog
