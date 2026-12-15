"""Run and summarize the update checks requested from Grenton's settings."""

import asyncio
import re

from .discovery.physical import module_name
from .domain.api.firmware_catalog import firmware_display_version
from .firmware.checks import FirmwareCheckResult
from .integration_config import RuntimeData
from .interface_updates import CatalogStatus, catalog_version, catalog_version_is_newer
from .update import GrentonFirmwareUpdate, GrentonModuleFirmwareUpdate


async def async_check_updates(runtime: RuntimeData) -> dict[str, str]:
    """Refresh both catalogs and compare the firmware supported by this entry."""
    catalog = runtime.interface_catalog
    firmware = runtime.firmware_checks
    async with asyncio.TaskGroup() as tasks:
        catalog_task = tasks.create_task(catalog.async_check_latest()) if catalog else None
        firmware_task = (
            tasks.create_task(firmware.async_check_now()) if firmware and firmware.clus else None
        )

    return {
        **_catalog_summary(catalog_task.result() if catalog_task else None),
        **_firmware_summary(runtime, firmware_task.result() if firmware_task else None),
    }


def _catalog_summary(data: CatalogStatus | None) -> dict[str, str]:
    installed = catalog_version(data.installed.name) if data and data.installed else None
    latest = data.latest if data else None
    has_update = latest is not None and (
        installed is None or catalog_version_is_newer(latest, installed)
    )
    return {
        "catalog_installed": installed or "—",
        "catalog_latest": latest or "—",
        "catalog_updates": str(int(has_update)) if latest else "—",
    }


def _firmware_summary(runtime: RuntimeData, result: FirmwareCheckResult | None) -> dict[str, str]:
    devices = [
        entity for entity in (*runtime.clu_entities, *runtime.physical_entities)
        if isinstance(entity, (GrentonFirmwareUpdate, GrentonModuleFirmwareUpdate))
    ]
    updates: list[str] = []
    checked = 0
    if result is not None and result.catalog_available:
        for entity in devices:
            if isinstance(entity, GrentonModuleFirmwareUpdate):
                inventory = entity.module.inventory
                if inventory["clu_id"] not in result.checked_clus:
                    continue
                installed = firmware_display_version(entity.checks.module_installed(
                    inventory, entity.signature, allow_cached=False,
                ))
                name = module_name(inventory)
            else:
                if entity.clu_id not in result.checked_clus:
                    continue
                installed = entity.installed_version
                name = entity.checks.clus[entity.clu_id].name
            if not installed or not (latest := entity.latest_version):
                continue
            checked += 1
            if entity.version_is_newer(latest, installed):
                updates.append(f"- {_markdown_text(name)} ({installed} → {latest})")
    return {
        "firmware_total": str(len(devices)),
        "firmware_checked": str(checked),
        "firmware_updates": str(len(updates)) if not devices or (result and result.catalog_available) else "—",
        "firmware_unavailable": str(len(devices) - checked),
        "firmware_update_list": "\n\n" + "\n".join(updates) if updates else "",
    }


def _markdown_text(name: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()#+.!|<>-])", r"\\\1", " ".join(name.split()))
