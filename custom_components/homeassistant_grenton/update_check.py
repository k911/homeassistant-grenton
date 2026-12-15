"""Run and summarize the update checks requested from Grenton's settings."""

import asyncio
import re

from homeassistant.core import HomeAssistant
from homeassistant.helpers.translation import async_get_translations

from .const import DOMAIN
from .discovery.physical import module_identifier, module_name
from .domain.api.firmware_catalog import (
    FirmwareCatalog,
    compatible_release,
    firmware_display_version,
    module_version_is_newer,
    version_key,
)
from .domain.device_types import CLU_Z_WAVE
from .domain.module_inventory import CluModule
from .firmware.checks import FirmwareCheckResult
from .integration_config import RuntimeData
from .interface_updates import CatalogStatus, catalog_version, catalog_version_is_newer


async def async_check_updates(hass: HomeAssistant, runtime: RuntimeData) -> dict[str, str]:
    """Refresh both catalogs and compare firmware from the controller inventory."""
    catalog = runtime.interface_catalog
    firmware = runtime.firmware_checks
    async with asyncio.TaskGroup() as tasks:
        catalog_task = tasks.create_task(catalog.async_check_latest()) if catalog else None
        firmware_task = (
            tasks.create_task(firmware.async_check_now()) if firmware and firmware.clus else None
        )
        translations = tasks.create_task(async_get_translations(
            hass, hass.config.language, "common", {DOMAIN},
        ))

    return {
        "catalog_summary": _catalog_summary(
            catalog_task.result() if catalog_task else None, translations.result(),
        ),
        "firmware_summary": _firmware_summary(
            runtime, firmware_task.result() if firmware_task else None, translations.result(),
        ),
    }


def _text(translations: dict[str, str], key: str, **values: int | str) -> str:
    return translations[f"component.{DOMAIN}.common.update_check.{key}"].format(**values)


def _catalog_summary(data: CatalogStatus | None, translations: dict[str, str]) -> str:
    installed = catalog_version(data.installed.name) if data and data.installed else None
    latest = data.latest if data else None
    lines = [
        _text(translations, "catalog_installed", version=installed)
        if installed else _text(translations, "catalog_not_installed")
    ]
    if latest is None:
        lines.append(_text(translations, "catalog_check_unavailable"))
    else:
        lines.append(_text(translations, "catalog_latest", version=latest))
        if installed is not None:
            if catalog_version_is_newer(latest, installed):
                lines.append(_text(translations, "catalog_update_available", updates_url="/config/updates"))
            else:
                lines.append(_text(translations, "catalog_no_update"))
    return "\n".join(f"- {line}" for line in lines)


def _firmware_summary(
    runtime: RuntimeData, result: FirmwareCheckResult | None, translations: dict[str, str],
) -> str:
    checks = runtime.firmware_checks
    if checks is None or not checks.clus:
        return _text(translations, "firmware_no_devices")

    catalog = checks.catalog if result and result.catalog_available else None
    checked_clus = result.checked_clus if catalog and result else frozenset()
    total = len(checks.clus)
    checked = 0
    incomplete_inventory = 0
    updates: list[str] = []
    for clu_id, controller in checks.clus.items():
        profile = checks.profiles.get(clu_id)
        modules = (
            profile.get("modules", profile.get("tfbus_modules", profile.get("zwave_modules", [])))
            if profile else []
        )
        total += len(modules)
        if controller.device_type == CLU_Z_WAVE and (
            clu_id not in checked_clus or not profile or "modules" not in profile
        ):
            incomplete_inventory += 1
        if clu_id not in checked_clus or catalog is None:
            continue

        if (installed := checks.installed(clu_id)) and (latest := checks.latest(clu_id)):
            checked += 1
            if version_key(latest) > version_key(installed):
                updates.append(_version_line(controller.name, installed, latest))

        for module in modules:
            if (versions := _module_versions(catalog, module)) is None:
                continue
            checked += 1
            installed, latest = versions
            if module_version_is_newer(latest, installed):
                configured = runtime.native_modules.get(module_identifier(clu_id, module["bus"], module["sn"]))
                name = module_name(configured.inventory) if configured else f"{module['bus']} {module['sn']}"
                updates.append(_version_line(name, installed, latest))

    lines = [_text(translations, "firmware_checked", checked=checked, total=total)]
    if catalog is None:
        lines.append(_text(translations, "firmware_check_unavailable"))
    elif checked:
        lines.append(_text(translations, "firmware_updates", count=len(updates)))
    if checked < total:
        lines.append(_text(translations, "firmware_unavailable", count=total - checked))
    if catalog is not None and incomplete_inventory:
        lines.append(_text(translations, "firmware_inventory_unavailable", count=incomplete_inventory))
    summary = "\n".join(f"- {line}" for line in lines)
    return summary + ("\n\n" + "\n".join(updates) if updates else "")


def _module_versions(catalog: FirmwareCatalog, module: CluModule) -> tuple[str, str] | None:
    # The firmware list identifies TF-BUS hardware, not Z-Wave vendors and products.
    if module["bus"] != "TF-BUS" or not (installed := module.get("fwVer")):
        return None
    hardware_type = module.get("hwType")
    revision = module.get("hwVer")
    firmware_type = module.get("fwType")
    if hardware_type is None or revision is None or firmware_type is None:
        return None
    latest = compatible_release(catalog, (hardware_type, revision, firmware_type), installed, allow_release_only=True)
    return (installed, latest) if latest else None


def _version_line(name: str, installed: str, latest: str) -> str:
    label = re.sub(r"([\\`*_{}\[\]()#+.!|<>-])", r"\\\1", " ".join(name.split()))
    return f"- {label} ({firmware_display_version(installed)} → {firmware_display_version(latest)})"
