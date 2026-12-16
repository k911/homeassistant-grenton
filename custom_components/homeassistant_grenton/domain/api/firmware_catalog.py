"""Read Grenton's stable firmware metadata without downloading images."""

import re

import aiohttp

FIRMWARE_INDEX_URL = "https://objectmanager.grenton.com/firmware/v5/firmware.list"
MAX_INDEX_BYTES = 65536
_RELEASE = r"(\d+)\.(\d+)\.(\d+)"
_VERSION = rf"{_RELEASE}-(\d+)([A-Z]?)"
_MODULE_VERSION = rf"{_RELEASE}-(\d{{4,6}})([A-Z]?)"
_FILE = re.compile(rf"([A-Z0-9_]+)-(\d+)-(\d+)-(\d+)-({_VERSION})\.fw")

type HardwareSignature = tuple[int, int, int]
type ReleaseKey = tuple[int, int, int]
type VersionKey = tuple[int, int, int, int, str]
type FirmwareCatalog = dict[HardwareSignature, dict[VersionKey, tuple[str, str]]]


def _parse_build(match: re.Match[str] | None) -> VersionKey:
    if match is None:
        raise ValueError("Unrecognized installed firmware version")
    major, minor, patch, build, revision = match.groups()
    return int(major), int(minor), int(patch), int(build), revision


def version_key(value: str) -> VersionKey:
    """Compare CLU releases by numeric components and build revision."""
    return _parse_build(re.fullmatch(_VERSION, value))


def module_version_key(value: str) -> ReleaseKey | VersionKey:
    """Accept module releases with no build or a complete module build."""
    if match := re.fullmatch(_RELEASE, value):
        major, minor, patch = map(int, match.groups())
        return major, minor, patch
    return _parse_build(re.fullmatch(_MODULE_VERSION, value))


def module_version_is_newer(latest: str, installed: str) -> bool:
    """Compare only the version components supplied by the module."""
    try:
        current = module_version_key(installed)
        return version_key(latest)[:len(current)] > current
    except ValueError:
        return False


def firmware_display_version(value: str | None) -> str | None:
    """Unpad the CLU's major version for display."""
    if value is not None and (match := re.fullmatch(_VERSION, value)):
        return f"{int(match[1])}{value[match.end(1):]}"
    return value


def parse_versions(text: str) -> FirmwareCatalog:
    """Keep the recognized versions for each hardware and firmware type."""
    versions: FirmwareCatalog = {}
    for line in text.splitlines():
        if match := _FILE.fullmatch(line.strip()):
            hardware_type, hardware_revision, firmware_type = map(
                int, match.group(2, 3, 4)
            )
            signature = hardware_type, hardware_revision, firmware_type
            version = match[5]
            versions.setdefault(signature, {}).setdefault(
                version_key(version), (version, match[0])
            )
    if not versions:
        raise ValueError("Firmware index contains no recognized firmware files")
    return versions


async def fetch_versions(
    session: aiohttp.ClientSession, timeout: float
) -> FirmwareCatalog:
    """Fetch a bounded index using the caller's HTTP session."""
    async with session.get(
        FIRMWARE_INDEX_URL,
        allow_redirects=False,
        timeout=aiohttp.ClientTimeout(total=timeout),
    ) as response:
        if response.status != 200:
            raise ValueError(f"Firmware index returned HTTP {response.status}")
        data = bytearray()
        async for chunk in response.content.iter_chunked(4096):
            data.extend(chunk)
            if len(data) > MAX_INDEX_BYTES:
                raise ValueError("Firmware index exceeds the 64 KiB metadata limit")
    return parse_versions(data.decode("utf-8"))


def compatible_release(
    catalog: FirmwareCatalog,
    signature: HardwareSignature,
    installed: str,
    *,
    allow_release_only: bool = False,
) -> str | None:
    """Report the latest stable version for the controller's hardware."""
    versions = catalog.get(signature)
    if not versions:
        return None
    try:
        if allow_release_only:
            module_version_key(installed)
        else:
            version_key(installed)
    except ValueError:
        return None
    return versions[max(versions)][0]
