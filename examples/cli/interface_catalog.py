"""Download and cache the native interfaces published for Grenton Object Manager."""

import asyncio
import io
import logging
import re
import stat
import tempfile
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile
from zlib import error as ZlibError

import aiohttp

from object_discovery import MAX_FILE_BYTES

_LOGGER = logging.getLogger(__name__)
CATALOG_CACHE = Path.home() / ".grenton" / "cache" / "device-interfaces"
CATALOG_URL = "https://objectmanager.grenton.com/interfaces/v4/"
_CURRENT = "device-interfaces.current"
_ARCHIVE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.zip")
_MAX_POINTER_BYTES = 1024
_MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
_MAX_CATALOG_BYTES = 32 * 1024 * 1024
_MAX_ENTRIES = 4096
_DESCRIPTOR_PREFIX = {"CLU": "clu", "module": "module_", "object": "object_"}


def _archive_name(payload: bytes) -> str:
    name = payload.decode("ascii").strip()
    if not _ARCHIVE_NAME.fullmatch(name):
        raise ValueError("Invalid interface catalog filename")
    return name


def cached_catalog(cache: Path = CATALOG_CACHE) -> Path | None:
    """Find the last successfully published catalog without using the network."""
    try:
        with (cache / _CURRENT).open("rb") as stream:
            name = _archive_name(stream.read(_MAX_POINTER_BYTES + 1))
    except (OSError, ValueError):
        return None
    path = cache / Path(name).stem
    return path if path.is_dir() else None


async def _fetch(session: aiohttp.ClientSession, filename: str, limit: int) -> bytes:
    async with session.get(CATALOG_URL + filename, allow_redirects=False) as response:
        if response.status != 200:
            raise ValueError(f"{filename} returned HTTP {response.status}")
        data = bytearray()
        async for chunk in response.content.iter_chunked(65536):
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError(f"{filename} exceeds the {limit:,}-byte limit")
        return bytes(data)


def _extract_catalog(payload: bytes, destination: Path) -> None:
    """Extract a flat catalog or the vendor's device-interfaces directory."""
    with ZipFile(io.BytesIO(payload)) as archive:
        entries = archive.infolist()
        if len(entries) > _MAX_ENTRIES or sum(item.file_size for item in entries) > _MAX_CATALOG_BYTES:
            raise ValueError("Interface catalog exceeds extraction limits")

        has_descriptor = False
        for item in entries:
            path = PurePosixPath(item.filename)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in item.filename
                or ":" in item.filename
                or stat.S_ISLNK(item.external_attr >> 16)
            ):
                raise ValueError("Unsafe path or link in the interface catalog ZIP")
            if item.is_dir():
                continue
            if (
                not path.parts
                or item.file_size > MAX_FILE_BYTES
                or item.flag_bits & 1
                or item.compress_type not in (ZIP_DEFLATED, ZIP_STORED)
            ):
                raise ValueError("Unsupported file in the interface catalog ZIP")
            if path.parts[0] == "device-interfaces":
                path = path.relative_to("device-interfaces")
            output = destination.joinpath(*path.parts)
            data = archive.read(item)
            if path.suffix == ".xml":
                prefix = _DESCRIPTOR_PREFIX.get(ET.fromstring(data).tag)
                if len(path.parts) == 1 and prefix and path.name.startswith(prefix):
                    has_descriptor = True
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("xb") as stream:
                stream.write(data)
        if not has_descriptor:
            raise ValueError("Interface catalog ZIP contains no native descriptors")


def _publish_catalog(cache: Path, name: str, payload: bytes | None) -> Path:
    """Publish the catalog and its pointer only after extraction succeeds."""
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    release = cache / Path(name).stem
    with tempfile.TemporaryDirectory(dir=cache, prefix=".catalog-") as directory:
        temporary = Path(directory)
        if payload is not None:
            staging = temporary / "interfaces"
            staging.mkdir()
            _extract_catalog(payload, staging)
            try:
                staging.rename(release)
            except OSError:
                if not release.is_dir():
                    raise
                # Another CLI process already published this version.
        pointer = temporary / _CURRENT
        pointer.write_text(f"{name}\n", encoding="ascii")
        pointer.replace(cache / _CURRENT)
    return release


async def update_catalog(timeout: float, cache: Path = CATALOG_CACHE) -> Path:
    """Check the pointer, downloading the ZIP only for an uncached version."""
    async with asyncio.timeout(timeout), aiohttp.ClientSession() as session:
        name = _archive_name(await _fetch(session, _CURRENT, _MAX_POINTER_BYTES))
        release = cache / Path(name).stem
        if cached_catalog(cache) == release:
            _LOGGER.info("Interface catalog is up to date (%s)", name)
            return release
        payload = None if release.is_dir() else await _fetch(session, name, _MAX_ARCHIVE_BYTES)
    try:
        catalog = _publish_catalog(cache, name, payload)
    except (BadZipFile, ET.ParseError, LookupError, ZlibError) as error:
        raise ValueError(f"Invalid interface catalog ZIP: {error}") from error
    _LOGGER.info("Using interface catalog %s", name)
    return catalog
