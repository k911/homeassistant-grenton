"""Discover and cache the variables declared in each CLU's Object Manager project."""

import asyncio
import logging
from typing import Any, Final, TypedDict

from homeassistant.core import HomeAssistant

from ..domain.api.clu_files import download_file
from ..domain.api.interface_catalog import MAX_INTERFACE_FILE_BYTES
from ..domain.clu import GrentonClu
from ..domain.encryption import GrentonEncryption
from ..domain.native_discovery import ProjectDeclarations, project_variables
from ..dto.clu import GrentonCluDto
from ..dto.encryption import GrentonEncryptionDto

_LOGGER = logging.getLogger(__name__)
CONF_CLU_VARIABLE_INVENTORY: Final = "clu_variable_inventory"


class CluVariableInventory(TypedDict):
    sn: str
    variables: dict[str, str]


async def async_read_clu_project(clu: GrentonClu, encryption: GrentonEncryption) -> bytes | None:
    try:
        async with asyncio.timeout(8):
            return await download_file(
                clu, encryption, r"a:\OM.LUA", timeout=4, max_bytes=MAX_INTERFACE_FILE_BYTES,
            )
    except (OSError, ValueError) as error:
        _LOGGER.debug("Could not read the project on CLU %s (%s)", clu.id, error)
        return None


def read_variable_inventory(
    clu: GrentonClu, source: bytes | ProjectDeclarations,
) -> CluVariableInventory | None:
    try:
        variables = source.variables() if isinstance(source, ProjectDeclarations) else project_variables(source)
        return {"sn": clu.serial_number, "variables": variables}
    except ValueError as error:
        _LOGGER.debug("Could not read variable declarations on CLU %s (%s)", clu.id, error)
        return None


def merge_clu_variable_inventory(
    interface: dict[str, Any],
    previous: dict[str, CluVariableInventory],
    discovered: dict[str, CluVariableInventory],
) -> dict[str, CluVariableInventory]:
    """Keep the freshest complete project inventory for each configured CLU."""
    inventory = {}
    for clu in interface.get("clus", []):
        clu_id, serial = clu["id"], str(clu["serialNumber"])
        if (report := discovered.get(clu_id)) and report["sn"] == serial:
            inventory[clu_id] = report
        elif (report := previous.get(clu_id)) and report["sn"] == serial:
            inventory[clu_id] = report
    return inventory


async def async_collect_clu_variables(
    hass: HomeAssistant,
    interface: dict[str, Any],
    previous: dict[str, CluVariableInventory],
    *,
    refresh: bool = False,
) -> dict[str, CluVariableInventory]:
    inventory = merge_clu_variable_inventory(interface, previous, {})
    clus = [
        GrentonClu.from_dto(GrentonCluDto.model_validate(raw))
        for raw in interface.get("clus", [])
        if refresh or raw["id"] not in inventory
    ]
    if not clus:
        return inventory
    encryption = GrentonEncryption.from_dto(GrentonEncryptionDto.model_validate(interface["encryption"]))

    async def scan(clu: GrentonClu) -> CluVariableInventory | None:
        source = await async_read_clu_project(clu, encryption)
        if source is not None:
            return await hass.async_add_executor_job(read_variable_inventory, clu, source)
        return None

    for clu, report in zip(clus, await asyncio.gather(*(scan(clu) for clu in clus))):
        if report is not None:
            inventory[clu.id] = report
    return inventory
