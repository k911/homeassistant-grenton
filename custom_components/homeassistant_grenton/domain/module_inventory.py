"""Validate module identities and hardware fields in a CLU inventory."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, NotRequired, TypedDict

type ModuleBus = Literal["TF-BUS", "Z-WAVE"]

_DEVICE_LISTS: dict[ModuleBus, str] = {
    "TF-BUS": "tfbusDevices",
    "Z-WAVE": "zwaveDevices",
}


class ModuleHardware(TypedDict):
    serial: str
    hardware_type: int | None
    hardware_revision: int | None
    firmware_type: int | None
    firmware_api: int | None
    firmware: str | None
    status: object


class InventoryModule(ModuleHardware):
    bus: ModuleBus


class CluModule(TypedDict):
    """The module subset saved with a Home Assistant firmware profile."""

    bus: ModuleBus
    sn: str
    fwVer: NotRequired[str]
    hwType: NotRequired[int]
    hwVer: NotRequired[int]
    fwType: NotRequired[int]
    fwApiVer: NotRequired[int]


def inventory_number(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            return int(value)
        except ValueError:
            return None
    return None


def inventory_firmware(value: object) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    return None


def module_records(report: Mapping[str, object]) -> dict[ModuleBus, list[dict[str, Any]]]:
    """Return the reported buses and validate their wire structure."""
    buses: dict[ModuleBus, list[dict[str, Any]]] = {}
    for bus, key in _DEVICE_LISTS.items():
        if key not in report:
            continue
        records = report[key]
        if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
            raise ValueError(f"Invalid {key} in CONFIG.JSON")
        buses[bus] = records
    return buses


@dataclass(frozen=True)
class ModuleInventory:
    """The buses present in a report and their unambiguous module records."""

    buses: frozenset[ModuleBus]
    modules: list[InventoryModule]
    reported_serials: frozenset[int]

    def firmware_records(self) -> list[CluModule]:
        records: list[CluModule] = []
        for module in self.modules:
            record: CluModule = {"bus": module["bus"], "sn": module["serial"]}
            if version := module["firmware"]:
                record["fwVer"] = version
            if (firmware_api := module["firmware_api"]) is not None:
                record["fwApiVer"] = firmware_api
            hardware_type = module["hardware_type"]
            hardware_revision = module["hardware_revision"]
            firmware_type = module["firmware_type"]
            if hardware_type is not None and hardware_revision is not None and firmware_type is not None:
                record["hwType"] = hardware_type
                record["hwVer"] = hardware_revision
                record["fwType"] = firmware_type
            records.append(record)
        return records


def parse_module_inventory(report: Mapping[str, object]) -> ModuleInventory:
    buses = module_records(report)
    modules: list[InventoryModule] = []
    reported_serials: set[int] = set()
    for bus, records in buses.items():
        for record in records:
            value = record.get("sn")
            # Reported identities block project-only fallback even for unusable records.
            if (number := inventory_number(value)) is not None:
                reported_serials.add(number)
            if type(value) not in (str, int):
                continue
            serial = str(value)
            if not serial.isascii() or not serial.isdecimal() or not serial.strip("0"):
                continue
            modules.append(InventoryModule(
                bus=bus,
                serial=serial,
                hardware_type=inventory_number(record.get("hwType")),
                hardware_revision=inventory_number(record.get("hwVer")),
                firmware_type=inventory_number(record.get("fwType")),
                firmware_api=inventory_number(record.get("fwApiVer")),
                firmware=inventory_firmware(record.get("fwVer")),
                status=record.get("status"),
            ))

    # OM.LUA addresses a module by serial alone, including across bus types.
    counts = Counter(module["serial"] for module in modules)
    return ModuleInventory(
        frozenset(buses),
        [module for module in modules if counts[module["serial"]] == 1],
        frozenset(reported_serials),
    )
