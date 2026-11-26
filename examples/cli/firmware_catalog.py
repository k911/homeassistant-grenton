"""Compare installed versions with Grenton's stable Object Manager index."""

import re
import sys
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "custom_components"))

from homeassistant_grenton.domain.api.firmware_catalog import (
    FIRMWARE_INDEX_URL,
    MAX_INDEX_BYTES as MAX_INDEX_BYTES,
    fetch_versions,
    parse_versions,
    version_key,
)

_RELEASE = r"(\d+)\.(\d+)\.(\d+)"


def parse_catalog(text: str) -> dict[tuple[int, int, int], tuple[str, str]]:
    """Ignore JSON duplicates, shell prompts and unrelated index entries."""
    return _latest_releases(parse_versions(text))


def _latest_releases(catalog):
    return {signature: builds[max(builds)] for signature, builds in catalog.items()}


async def fetch_catalog(timeout: float) -> dict:
    """Fetch metadata only, with a total deadline and bounded decoded bytes."""
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
        return _latest_releases(await fetch_versions(session, timeout))


def compare_device(device: dict, catalog: dict) -> dict:
    """Match all hardware/firmware type fields; never infer from a device name."""
    result = {"installed_version": device.get("fwVer")}
    try:
        values = [device.get(key) for key in ("hwType", "hwVer", "fwType")]
        if any(isinstance(value, bool) or not re.fullmatch(r"\d+", str(value)) for value in values):
            raise ValueError("Missing or invalid hardware/firmware type fields")
        signature = tuple(map(int, values))
        installed_version = device.get("fwVer", "")
        # TF-bus exports commonly omit the repository's build/revision suffix.
        # Compare only the reported components; never invent build zero or
        # claim that matching releases establish an exact installed build.
        release_only = (
            isinstance(installed_version, str)
            and re.fullmatch(_RELEASE, installed_version) is not None
        )
        installed = (
            tuple(map(int, installed_version.split(".")))
            if release_only else version_key(installed_version)
        )
    except (TypeError, ValueError) as error:
        return {**result, "status": "unknown", "reason": str(error)}
    latest = catalog.get(signature)
    if latest is None:
        return {**result, "status": "unknown", "reason": "No matching hardware/firmware type in stable index"}
    version, filename = latest
    available = version_key(version)
    if release_only:
        available = available[:3]
    status = "update_available" if installed < available else (
        ("version_matches" if release_only else "up_to_date")
        if installed == available else "newer_than_stable"
    )
    return {
        **result, "status": status, "latest_version": version, "filename": filename,
        "comparison_scope": "version" if release_only else "version_and_build",
    }


async def check_firmware(report: dict, kind: str, *, timeout: float) -> dict:
    """Repository failure must not hide successfully downloaded diagnostics."""
    result = {"source": FIRMWARE_INDEX_URL, "channel": "stable"}
    try:
        catalog = await fetch_catalog(timeout)
    except (aiohttp.ClientError, TimeoutError, ValueError, UnicodeError) as error:
        return {**result, "status": "unavailable", "reason": str(error) or type(error).__name__}
    result.update(compare_device(report, catalog))
    arrays = ("tfbusDiagnostic", "zwaveDiagnostic") if kind == "diagnostics" else (
        "tfbusDevices", "zwaveDevices"
    )
    result["devices"] = [
        {"sn": device.get("sn"), "bus": bus, **compare_device(device, catalog)}
        for bus in arrays for device in report.get(bus, [])
    ]
    return result
