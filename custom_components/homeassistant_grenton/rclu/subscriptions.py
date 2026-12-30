"""Resolve configured physical events with the installed Grenton catalog."""

from __future__ import annotations

import asyncio
import re
import secrets
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from xml.etree.ElementTree import Element

from ..discovery.variables import async_read_clu_project
from ..domain.api.clu import GrentonCluApi
from ..domain.api.clu_messages.base import GrentonCluApiRequest, GrentonCluApiResponse
from ..domain.module_inventory import (
    inventory_number,
    module_records,
    parse_module_inventory,
)
from ..domain.native_discovery import (
    HardwareProfile,
    ObjectProfiles,
    ProjectDeclarations,
    ProjectObject,
    catalog_objects,
    hardware_profile,
    interface_container,
    lua_number,
    native_object,
    objects_for_device,
    read_project,
    readable_features,
)
from ..firmware.inventory import read_controller_inventory

if TYPE_CHECKING:
    from .inventory import EventInventory

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,31}")
LIBRARY_VERSION = "0.1.0"
VERSION_VARIABLE = "HAIntegrationLibVersion"
_VERSION_QUERY = f'getVar("{VERSION_VARIABLE}")'
_COMMIT_QUERY = 'getVar("HAEventSyncState")'
_ONE_WIRE_HARDWARE = 0xFF
_ONE_WIRE_CLASS = 23
_ONE_WIRE_MODEL = "ONE_WIRE"
_ONE_WIRE_SENSOR = "ONEW_SENSOR"
_ONE_WIRE_PROFILES = (
    (_ONE_WIRE_HARDWARE, 1, 0x10, 1),
    (_ONE_WIRE_HARDWARE, 1, 0x28, 1),
    (_ONE_WIRE_HARDWARE, 1, 0x28, 2),
    (_ONE_WIRE_HARDWARE, 1, 0x28, 3),
)
_ONE_WIRE_CATALOG_METADATA = tuple(
    {
        "hardware_type": hardware,
        "hardware_revision": revision,
        "firmware_type": family,
        "firmware_api": api,
    }
    for hardware, revision, family, api in _ONE_WIRE_PROFILES
)
_ONE_WIRE_EVENT_ALIASES = {
    "OnChange": "OnValueChange",
    "OnRise": "OnValueRise",
    "OnLower": "OnValueLower",
}


@dataclass(frozen=True)
class EventObject:
    label: str
    events: dict[str, int]
    fields: dict[str, int]
    device_type: str | None = None


def _unique_indexes(pairs) -> dict[str, int]:
    values: dict[str, list[str]] = {}
    for name, value in pairs:
        if _NAME.fullmatch(name):
            values.setdefault(name, []).append(value)
    return {
        name: int(items[0])
        for name, items in values.items()
        if len(items) == 1 and re.fullmatch(r"[0-9]{1,5}", items[0]) and int(items[0]) <= 255
    }


def _interface_indexes(
    element: Element, aliases: dict[str, str] | None = None
) -> tuple[dict[str, int], dict[str, int]]:
    interface = interface_container(element)
    names = aliases or {}
    events = _unique_indexes(
        (names.get(name, name), event.get("address", ""))
        for event in interface.findall("events/event")
        if (name := event.get("name")) is not None
    )
    fields = _unique_indexes((name, index) for index, name, _ in readable_features(interface))
    return events, fields


def _project_one_wire_sensors(
    project: ProjectDeclarations,
    report: dict[str, object],
    keys: Counter[str],
    wanted: set[str] | None,
) -> list[ProjectObject]:
    module_names = {
        obj["module"] for obj in project.objects
        if (wanted is None or obj["id"] in wanted)
        and lua_number(obj["class"]) == _ONE_WIRE_CLASS and lua_number(obj["channel"]) == 0
    }
    if not module_names:
        return []
    # A reported serial owns its binding even when its records are invalid or duplicated.
    reported = {
        inventory_number(record.get("sn"))
        for devices in module_records(report).values()
        for record in devices
    }
    sensors = []
    for module in module_names:
        try:
            serial, hardware = project.module_identity(module)
        except ValueError:
            continue
        serial_number = int(serial)
        if hardware != _ONE_WIRE_HARDWARE or serial_number == 0 or serial_number in reported:
            continue
        objects = project.objects_on_module(module)
        if len(objects) == 1:
            obj = objects[0]
            if _NAME.fullmatch(obj["id"]) and keys[obj["id"]] == 1:
                sensors.append(obj)
    return sensors


def _stable_one_wire_indexes(
    profiles: dict[HardwareProfile, ObjectProfiles],
) -> tuple[dict[str, int], dict[str, int]] | None:
    events: dict[str, int] | None = None
    fields: dict[str, int] = {}
    for profile in _ONE_WIRE_PROFILES:
        descriptors = profiles.get(profile, {}).get(_ONE_WIRE_CLASS, [])
        if len(descriptors) != 1:
            return None
        descriptor = descriptors[0]
        if (
            descriptor.model != _ONE_WIRE_MODEL or descriptor.channels != 1
            or descriptor.element.get("name") != _ONE_WIRE_SENSOR
        ):
            return None
        found_events, found_fields = _interface_indexes(descriptor.element, _ONE_WIRE_EVENT_ALIASES)
        if events is None:
            events, fields = found_events, found_fields
            continue
        events = {
            name: index for name, index in events.items() if found_events.get(name) == index
        }
        fields = {
            name: index for name, index in fields.items() if found_fields.get(name) == index
        }
    return (events, fields) if events else None


def event_objects(
    source: bytes, report: dict[str, object], catalog: Path, wanted: set[str] | None = None
) -> dict[str, EventObject]:
    """Use exactly the same project and catalog matching for the picker and registration."""
    project = read_project(source)
    devices = parse_module_inventory(report).modules
    keys = Counter(obj["id"] for obj in project.objects)
    modules = {obj["module"] for obj in project.objects if wanted is None or obj["id"] in wanted}
    devices = [d for d in devices if f"mm_{d['serial']}" in modules]
    one_wire_sensors = _project_one_wire_sensors(project, report, keys, wanted)
    fallback_metadata = _ONE_WIRE_CATALOG_METADATA if one_wire_sensors else ()
    profiles = catalog_objects(catalog, [*fallback_metadata, *devices])
    interfaces = {}
    for device in devices:
        profile = hardware_profile(device)
        if profile is None or profile not in profiles:
            continue
        try:
            objects = objects_for_device(project, device)
        except ValueError:
            continue
        channels = Counter((obj["class"], obj["channel"]) for obj in objects)
        for obj in objects:
            if (
                (wanted is not None and obj["id"] not in wanted)
                or not _NAME.fullmatch(obj["id"])
                or keys[obj["id"]] != 1
                or channels[obj["class"], obj["channel"]] != 1
            ):
                continue
            if native := native_object(profiles[profile], obj):
                events, fields = _interface_indexes(native.element)
                if events:
                    interfaces[obj["id"]] = EventObject(
                        obj["name"] or obj["id"], events, fields,
                        native.element.get("name") or native.model,
                    )
    if one_wire_sensors and (indexes := _stable_one_wire_indexes(profiles)):
        events, fields = indexes
        for obj in one_wire_sensors:
            interfaces[obj["id"]] = EventObject(
                obj["name"] or obj["id"], events, fields, _ONE_WIRE_SENSOR,
            )
    return interfaces


def resolve(
    rows: list[dict[str, Any]], source: bytes, report: dict[str, object], catalog: Path
) -> list[str]:
    objects = event_objects(source, report, catalog, {row["object"] for row in rows})
    return bindings(rows, objects)


def bindings(rows: list[dict], interfaces: dict[str, EventObject]) -> list[str]:
    """Validate all rows, including YAML bindings, before generating helper calls."""
    calls = []
    slots = set()
    for row in rows:
        obj_id, event, fields = row["object"], row["event"], row["attributes"]
        if not all(_NAME.fullmatch(key) for key in (obj_id, event, *fields)):
            raise ValueError("Invalid event identifier")
        if obj_id not in interfaces:
            raise ValueError(f"No unique catalog binding for {obj_id}")
        interface = interfaces[obj_id]
        if event not in interface.events:
            raise ValueError(f"Unknown or ambiguous index for {event}")
        slot = interface.events[event]
        if (obj_id, slot) in slots:
            raise ValueError(f"Duplicate event slot for {obj_id}")
        slots.add((obj_id, slot))
        args = [f'"{obj_id}"', f'"{event}"', str(slot)]
        size = len(f'getVar("HA1|E|{obj_id}|{event}')
        for field in fields:
            if field not in interface.fields:
                raise ValueError(f"Unknown or ambiguous index for {field}")
            index = interface.fields[field]
            args.extend((f'"{field}"', str(index)))
            size += len(field) + 3
        if size > 94:
            raise ValueError(f"Event cannot fit one frame for {obj_id}")
        calls.append(",".join(args))
    return calls


async def _query(api: GrentonCluApi, call: str) -> str:
    protocol = api.protocol
    if protocol is None:
        raise OSError("Controller disconnected")
    request = GrentonCluApiRequest(call)
    wire = await protocol.send_request(request)
    if not wire or protocol is not api.protocol:
        raise OSError("No registration reply")
    try:
        response = GrentonCluApiResponse(wire)
    except ValueError:
        raise OSError("Invalid registration reply") from None
    if response.msg_id != request.msg_id or response.clu_ip != api.clu.ip:
        raise OSError("Unexpected registration reply")
    return response.payload


async def load_project(api: GrentonCluApi) -> tuple[bytes, dict[str, object]]:
    async with asyncio.timeout(22):
        report = await read_controller_inventory(api.clu, api.encryption)
        source = await async_read_clu_project(api.clu, api.encryption)
    if source is None or str(report.get("sn")) != api.clu.serial_number:
        raise OSError("Controller inventory unavailable")
    return source, report


async def sync(
    api: GrentonCluApi,
    rows: list[dict],
    inventory: EventInventory,
    token: str,
) -> str:
    """Only a live, compatible version reply permits registration."""
    version = await _query(api, _VERSION_QUERY)
    if version == "nil":
        return "waiting for CLU initialization"
    if version != LIBRARY_VERSION:
        return f"requires HAIntegrationLib {LIBRARY_VERSION}"
    marker = await _query(api, _COMMIT_QUERY)
    if marker == token:
        return "confirmed"
    if marker != "nil" and not re.fullmatch(r"v1_[a-f0-9]{16}", marker):
        raise OSError("Unrecognized subscription marker")

    binding_calls = bindings(rows, await inventory.async_objects(api)) if rows else []

    # Recheck after potentially slow discovery. The CLU also guards each stage.
    if await _query(api, _VERSION_QUERY) != version or await _query(api, _COMMIT_QUERY) != marker:
        raise OSError("CLU state changed during discovery")
    calls = [f'HAEventSync("begin","{token}")']
    calls.extend(f'HAEventSync("bind","{token}",{args})' for args in binding_calls)
    calls.append(f'HAEventSync("commit","{token}")')
    for call in calls:
        if await _query(api, call) != "true":
            raise OSError("Registration unconfirmed")
    if await _query(api, _COMMIT_QUERY) != token:
        raise OSError("No matching commit marker")
    return "confirmed"


async def watch(
    api: GrentonCluApi,
    rows: list[dict],
    inventory: EventInventory,
    wake: asyncio.Event,
    record,
) -> None:
    """Monitor one CLU while the listener is enabled, including UDP-only peers."""
    token = "v1_" + secrets.token_hex(8)
    previous = None
    delay = 1
    while True:
        wake.clear()
        try:
            status = await sync(api, rows, inventory, token)
            delay = 30 if status == "confirmed" else min(delay * 2, 30)
        except ValueError as err:
            status = f"configuration error: {err}"
            delay = 60
        except OSError:
            status = "unconfirmed"
            delay = min(delay * 2, 30)
        if previous != status:
            record(f"{api.clu.name} · Subscriptions ({len(rows)}) · {status}", status)
            previous = status
        try:
            await asyncio.wait_for(wake.wait(), timeout=delay)
            delay = 1
        except TimeoutError:
            pass
