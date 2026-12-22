"""Resolve configured physical events with the installed Grenton catalog."""

import asyncio
import re
import secrets
from collections import Counter
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant

from ..discovery.variables import async_read_clu_project
from ..domain.api.clu import GrentonCluApi
from ..domain.api.clu_messages.base import GrentonCluApiRequest, GrentonCluApiResponse
from ..domain.module_inventory import parse_module_inventory
from ..domain.native_discovery import (
    catalog_objects,
    hardware_profile,
    interface_container,
    native_object,
    objects_for_device,
    read_project,
    readable_features,
)
from ..firmware.inventory import read_controller_inventory

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,31}")
LIBRARY_VERSION = "0.1.0"
VERSION_VARIABLE = "HAIntegrationLibVersion"
_VERSION_QUERY = f'getVar("{VERSION_VARIABLE}")'
_COMMIT_QUERY = 'getVar("HAEventSyncState")'


def _index(values: list[str], name: str) -> int:
    if (
        len(values) != 1
        or not re.fullmatch(r"[0-9]{1,5}", values[0])
        or int(values[0]) > 255
    ):
        raise ValueError(f"Unknown or ambiguous index for {name}")
    return int(values[0])


def resolve(
    rows: list[dict[str, Any]], source: bytes, report: dict[str, object], catalog: Path
) -> list[str]:
    """Build only validated helper calls. Never interpolate arbitrary Lua."""
    project = read_project(source)
    devices = parse_module_inventory(report).modules
    wanted = {row["object"] for row in rows}
    keys = Counter(obj["id"] for obj in project.objects)
    modules = {obj["module"] for obj in project.objects if obj["id"] in wanted}
    devices = [d for d in devices if f"mm_{d['serial']}" in modules]
    profiles = catalog_objects(catalog, devices)
    interfaces = {}
    for device in devices:
        profile = hardware_profile(device)
        if profile is None or profile not in profiles:
            continue
        objects = objects_for_device(project, device)
        channels = Counter((obj["class"], obj["channel"]) for obj in objects)
        for obj in objects:
            if (
                obj["id"] not in wanted
                or keys[obj["id"]] != 1
                or channels[obj["class"], obj["channel"]] != 1
            ):
                continue
            if native := native_object(profiles[profile], obj):
                interfaces[obj["id"]] = interface_container(native.element)

    calls = []
    slots = set()
    for row in rows:
        obj_id, event, fields = row["object"], row["event"], row["attributes"]
        if not all(_NAME.fullmatch(key) for key in (obj_id, event, *fields)):
            raise ValueError("Invalid event identifier")
        if obj_id not in interfaces:
            raise ValueError(f"No unique catalog binding for {obj_id}")
        interface = interfaces[obj_id]
        slot = _index(
            [
                e.get("address", "")
                for e in interface.findall("events/event")
                if e.get("name") == event
            ],
            event,
        )
        if (obj_id, slot) in slots:
            raise ValueError(f"Duplicate event slot for {obj_id}")
        slots.add((obj_id, slot))
        args = [f'"{obj_id}"', f'"{event}"', str(slot)]
        size = len(f'getVar("HA1|E|{obj_id}|{event}')
        for field in fields:
            index = _index(
                [i for i, name, _ in readable_features(interface) if name == field],
                field,
            )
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


async def sync(
    hass: HomeAssistant,
    api: GrentonCluApi,
    rows: list[dict],
    catalog: Path | None,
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

    bindings = []
    if rows:
        if catalog is None:
            raise ValueError("No installed Grenton interface catalog")
        async with asyncio.timeout(22):
            report = await read_controller_inventory(api.clu, api.encryption)
            source = await async_read_clu_project(api.clu, api.encryption)
        if source is None or str(report.get("sn")) != api.clu.serial_number:
            raise OSError("Controller inventory unavailable")
        bindings = await hass.async_add_executor_job(
            resolve, rows, source, report, catalog
        )

    # Recheck after potentially slow discovery. The CLU also guards each stage.
    if (
        await _query(api, _VERSION_QUERY) != version
        or await _query(api, _COMMIT_QUERY) != marker
    ):
        raise OSError("CLU state changed during discovery")
    calls = [f'HAEventSync("begin","{token}")']
    calls.extend(f'HAEventSync("bind","{token}",{args})' for args in bindings)
    calls.append(f'HAEventSync("commit","{token}")')
    for call in calls:
        if await _query(api, call) != "true":
            raise OSError("Registration unconfirmed")
    if await _query(api, _COMMIT_QUERY) != token:
        raise OSError("No matching commit marker")
    return "confirmed"


async def watch(
    hass: HomeAssistant,
    api: GrentonCluApi,
    rows: list[dict],
    catalog: Path | None,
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
            status = await sync(hass, api, rows, catalog, token)
            delay = 30 if status == "confirmed" else min(delay * 2, 30)
        except ValueError as err:
            status = f"configuration error: {err}"
            delay = 60
        except OSError:
            status = "unconfirmed"
            delay = min(delay * 2, 30)
        if previous != status:
            record(f"{api.clu.name} · Subscriptions ({len(rows)}) · {status}")
            previous = status
        try:
            await asyncio.wait_for(wake.wait(), timeout=delay)
            delay = 1
        except TimeoutError:
            pass
