"""Read and retain the controller fingerprint used for firmware checks."""

import asyncio
import json
import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, NotRequired, TypedDict

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from pydantic import ValidationError

from ..const import DOMAIN
from ..domain.api.clu_files import download_file, fetch_report
from ..domain.api.firmware_catalog import HardwareSignature, version_key
from ..domain.clu import GrentonClu
from ..domain.device_types import CLU_GATE_HTTP, CLU_Z_WAVE, attribute_index
from ..domain.encryption import GrentonEncryption
from ..domain.module_inventory import CluModule, ModuleInventory, parse_module_inventory
from ..dto.clu import GrentonCluDto
from ..dto.encryption import GrentonEncryptionDto

CONF_CLU_INVENTORY = "clu_inventory"
INVENTORY_TIMEOUT = 8
_LOGGER = logging.getLogger(__name__)
_MAC_ADDRESS = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}")


class CluProfile(TypedDict):
    sn: str
    hwType: int
    hwVer: int
    fwType: int
    fwApiVer: int
    fwVer: str
    read_at: str
    modules: NotRequired[list[CluModule]]
    tfbus_modules: NotRequired[list[CluModule]]
    zwave_modules: NotRequired[list[CluModule]]
    mac: NotRequired[str]


def _normalized_mac(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    mac = dr.format_mac(value.strip())
    if _MAC_ADDRESS.fullmatch(mac) and mac != "00:00:00:00:00:00" and int(mac[:2], 16) % 2 == 0:
        return mac
    return None


@callback
def async_register_clu_mac(
    hass: HomeAssistant, entry_id: str, clu: GrentonClu, profile: CluProfile | None,
) -> None:
    if not profile or profile.get("sn") != clu.serial_number:
        return
    mac = _normalized_mac(profile.get("mac"))
    if mac is None:
        return
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier((DOMAIN, f"clu_{clu.id}"), entry_id)
    if device is None:
        return
    connection = (dr.CONNECTION_NETWORK_MAC, mac)
    owner = registry.async_get_device_by_connection(connection, entry_id)
    if owner is not None and owner.id != device.id:
        _LOGGER.warning("CLU %s reported a MAC already registered to another Grenton device", clu.id)
        return
    connections = {item for item in device.connections if item[0] != dr.CONNECTION_NETWORK_MAC}
    connections.add(connection)
    if connections != device.connections:
        registry.async_update_device(device.id, new_connections=connections)


def firmware_check_index(device_type: str | None) -> str | None:
    """Return the live version index for CLUs supported by firmware checks."""
    if device_type in (CLU_Z_WAVE, CLU_GATE_HTTP):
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
    """Read the controller identity and available firmware inventory."""
    if clu.device_type not in (CLU_Z_WAVE, CLU_GATE_HTTP):
        return None
    try:
        async with asyncio.timeout(INVENTORY_TIMEOUT):
            return clu_profile(clu, await read_controller_inventory(clu, encryption))
    except (KeyError, OSError, ValueError):
        _LOGGER.debug("Could not refresh firmware inventory for CLU %s", clu.id)
        return None


async def read_controller_inventory(clu: GrentonClu, encryption: GrentonEncryption) -> dict[str, object]:
    """Use the controller's supported CONFIG.JSON retrieval path."""
    if clu.device_type == CLU_Z_WAVE:
        return await fetch_report(clu, encryption, "firmware", timeout=4)
    report = json.loads(await download_file(
        clu, encryption, r"a:\CONFIG.JSON", timeout=4, max_bytes=1_000_000,
    ))
    if not isinstance(report, dict) or str(report.get("sn")) != clu.serial_number:
        raise ValueError("Unexpected controller serial")
    return report


def clu_profile(
    clu: GrentonClu, report: Mapping[str, object], *, modules: ModuleInventory | None = None,
) -> CluProfile:
    """Build the firmware profile from the inventory already read for discovery."""
    if not isinstance(report, dict) or str(report.get("sn")) != clu.serial_number:
        raise ValueError("Unexpected controller serial")
    fields = [str(report[key]) for key in ("hwType", "hwVer", "fwType", "fwApiVer")]
    if any(not value.isascii() or not value.isdecimal() for value in fields):
        raise ValueError("Invalid controller profile")
    hw_type, hw_rev, fw_type, fw_api = map(int, fields)
    version = report["fwVer"]
    if not isinstance(version, str) or not version.strip():
        raise ValueError("Missing firmware version")
    profile: CluProfile = {
        "sn": clu.serial_number,
        "hwType": hw_type,
        "hwVer": hw_rev,
        "fwType": fw_type,
        "fwApiVer": fw_api,
        "fwVer": version.strip(),
        "read_at": datetime.now(UTC).isoformat(),
    }
    if clu.device_type == CLU_Z_WAVE:
        modules = modules if modules is not None else parse_module_inventory(report)
        if modules.buses == {"TF-BUS", "Z-WAVE"}:
            profile["modules"] = modules.firmware_records()
        elif "TF-BUS" in modules.buses:
            profile["tfbus_modules"] = modules.firmware_records()
        elif "Z-WAVE" in modules.buses:
            profile["zwave_modules"] = modules.firmware_records()
    if mac := _normalized_mac(report.get("mac")):
        profile["mac"] = mac
    return profile


def merge_clu_profiles(
    serials: Mapping[str, str], saved: Mapping[str, CluProfile], discovered: Mapping[str, CluProfile],
) -> dict[str, CluProfile]:
    """Keep the newest matching profile and any previously confirmed MAC."""
    profiles: dict[str, CluProfile] = {}
    for clu_id, serial in serials.items():
        matches = [
            profile for profile in (discovered.get(clu_id), saved.get(clu_id))
            if profile and profile["sn"] == serial
        ]
        if not matches:
            continue
        ordered = sorted(matches, key=lambda profile: profile["read_at"], reverse=True)
        newest = ordered[0]
        mac = next((profile["mac"] for profile in ordered if "mac" in profile), None)
        profiles[clu_id] = {**newest, "mac": mac} if mac and "mac" not in newest else newest
    return profiles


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
    clus = [clu for clu in clus if clu.device_type in (CLU_Z_WAVE, CLU_GATE_HTTP)]
    discovered: dict[str, CluProfile] = {}
    try:
        async with asyncio.timeout(12):
            for clu in clus:
                if profile := await read_clu_profile(clu, encryption):
                    discovered[clu.id] = profile
    except TimeoutError:
        pass
    return merge_clu_profiles({clu.id: clu.serial_number for clu in clus}, previous, discovered)
