"""Read and retain the controller fingerprint used for firmware checks."""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any, NotRequired, TypedDict

from pydantic import ValidationError

from .domain.api.clu_files import fetch_report
from .domain.api.firmware_catalog import HardwareSignature, version_key
from .domain.clu import GrentonClu
from .domain.device_types import CLU_Z_WAVE, attribute_index
from .domain.encryption import GrentonEncryption
from .dto.clu import GrentonCluDto
from .dto.encryption import GrentonEncryptionDto

CONF_CLU_INVENTORY = "clu_inventory"
INVENTORY_TIMEOUT = 8
_LOGGER = logging.getLogger(__name__)


class CluModule(TypedDict):
    bus: str
    sn: str
    fwVer: NotRequired[str]


class CluProfile(TypedDict):
    sn: str
    hwType: int
    hwVer: int
    fwType: int
    fwApiVer: int
    fwVer: str
    read_at: str
    modules: NotRequired[list[CluModule]]


def _read_modules(report: dict[str, Any]) -> list[CluModule]:
    modules: dict[tuple[str, str], CluModule] = {}
    for key, bus in (("tfbusDevices", "TF-BUS"), ("zwaveDevices", "Z-WAVE")):
        for record in report.get(key, []):
            serial = str(record.get("sn", ""))
            if not serial.isascii() or not serial.isdecimal() or not serial.strip("0"):
                continue
            module: CluModule = {"bus": bus, "sn": serial}
            if isinstance(version := record.get("fwVer"), str) and version.strip():
                module["fwVer"] = version.strip()
            modules[bus, serial] = module
    return list(modules.values())


def firmware_check_index(device_type: str | None) -> str | None:
    """Return the version index for CLUs with reliable inventory refreshes."""
    if device_type == CLU_Z_WAVE:
        return attribute_index(device_type, "FirmwareVersion")
    return None


def profile_signature(profile: CluProfile) -> HardwareSignature:
    return profile["hwType"], profile["hwVer"], profile["fwType"]


def same_version(first: str, second: str) -> bool:
    try:
        return version_key(first) == version_key(second)
    except ValueError:
        return first == second


async def read_clu_profile(
    clu: GrentonClu, encryption: GrentonEncryption
) -> CluProfile | None:
    """Return only validated controller metadata from a fresh CONFIG.JSON."""
    if firmware_check_index(clu.device_type) is None:
        return None
    try:
        async with asyncio.timeout(INVENTORY_TIMEOUT):
            report = await fetch_report(clu, encryption, "firmware", timeout=4)
        if str(report["sn"]) != clu.serial_number:
            raise ValueError("Unexpected controller serial")
        fields = [str(report[key]) for key in ("hwType", "hwVer", "fwType", "fwApiVer")]
        if any(not value.isascii() or not value.isdecimal() for value in fields):
            raise ValueError("Invalid controller profile")
        hw_type, hw_rev, fw_type, fw_api = map(int, fields)
        version = report["fwVer"]
        if not isinstance(version, str) or not version.strip():
            raise ValueError("Missing firmware version")
    except (KeyError, OSError, ValueError):
        _LOGGER.debug("Could not refresh firmware inventory for CLU %s", clu.id)
        return None
    profile: CluProfile = {
        "sn": clu.serial_number,
        "hwType": hw_type,
        "hwVer": hw_rev,
        "fwType": fw_type,
        "fwApiVer": fw_api,
        "fwVer": version.strip(),
        "read_at": datetime.now(UTC).isoformat(),
    }
    if "tfbusDevices" in report and "zwaveDevices" in report:
        profile["modules"] = _read_modules(report)
    return profile


async def collect_setup_inventory(
    interface: dict[str, Any], previous: dict[str, CluProfile]
) -> dict[str, CluProfile]:
    """Use a bounded setup pass, retaining snapshots for the same CLU identity."""
    controller_data = interface.get("clus")
    if not isinstance(controller_data, list) or not controller_data:
        return {}
    try:
        encryption = GrentonEncryption.from_dto(
            GrentonEncryptionDto.model_validate(interface.get("encryption"))
        )
        clus = [
            GrentonClu.from_dto(GrentonCluDto.model_validate(raw_clu))
            for raw_clu in controller_data
        ]
    except ValidationError:
        return {}
    clus = [clu for clu in clus if firmware_check_index(clu.device_type) is not None]
    profiles = {
        clu.id: profile
        for clu in clus
        if (profile := previous.get(clu.id)) and profile["sn"] == clu.serial_number
    }
    try:
        async with asyncio.timeout(12):
            for clu in clus:
                if profile := await read_clu_profile(clu, encryption):
                    profiles[clu.id] = profile
    except TimeoutError:
        # Missing profiles are filled after the integration has loaded.
        pass
    return profiles
