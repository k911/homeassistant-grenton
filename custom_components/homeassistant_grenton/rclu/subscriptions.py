"""Resolve configured physical events with the installed Grenton catalog."""

from __future__ import annotations

import asyncio
import re
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING
from xml.etree.ElementTree import Element

from ..discovery.project_inventory import ProjectInventory
from ..domain.api.clu import GrentonCluApi
from ..domain.api.clu_messages.base import GrentonCluApiRequest, GrentonCluApiResponse
from ..domain.native_discovery import (
    interface_container,
    readable_features,
    unique_interface_indexes,
)

if TYPE_CHECKING:
    from .inventory import EventInventory

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,31}")
LIBRARY_VERSION = "0.1.0"
VERSION_VARIABLE = "HAIntegrationLibVersion"
_VERSION_QUERY = f'getVar("{VERSION_VARIABLE}")'
_COMMIT_QUERY = 'getVar("HAEventSyncState")'


@dataclass(frozen=True)
class EventObject:
    label: str
    events: dict[str, int]
    fields: dict[str, int]
    device_type: str | None = None


@dataclass
class SubscriptionState:
    """Remember marker changes after a successful registration."""

    marker: str | None = None


def _interface_indexes(element: Element) -> tuple[dict[str, int], dict[str, int]]:
    interface = interface_container(element)
    events = unique_interface_indexes(
        (name, event.get("address", ""))
        for event in interface.findall("events/event")
        if (name := event.get("name")) is not None
    )
    fields = unique_interface_indexes((name, index) for index, name, _ in readable_features(interface))
    return events, fields


def event_objects(project: ProjectInventory) -> dict[str, EventObject]:
    """Keep every matched object with events, including objects without HA entities."""
    interfaces = {}
    for member in project.modules:
        for obj, native in member.bindings:
            if not _NAME.fullmatch(obj["id"]):
                continue
            events, fields = _interface_indexes(native.element)
            if events:
                interfaces[obj["id"]] = EventObject(
                    obj["name"] or obj["id"], events, fields,
                    native.element.get("name") or native.model,
                )
    if one_wire := project.one_wire_descriptor:
        events, fields = _interface_indexes(one_wire.element)
        if events:
            for obj in project.one_wire_sensors.values():
                interfaces[obj["id"]] = EventObject(
                    obj["name"] or obj["id"], events, fields, one_wire.element.get("name"),
                )
    return interfaces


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


async def sync(
    api: GrentonCluApi,
    rows: list[dict],
    inventory: EventInventory,
    token: str,
    state: SubscriptionState,
) -> str:
    """Only a live, compatible version reply permits registration."""
    version = await _query(api, _VERSION_QUERY)
    if version == "nil":
        return "waiting for CLU initialization"
    if version != LIBRARY_VERSION:
        return f"requires HAIntegrationLib {LIBRARY_VERSION}"
    marker = await _query(api, _COMMIT_QUERY)
    if marker == token:
        state.marker = token
        return "confirmed"
    if marker != "nil" and not re.fullmatch(r"v1_[a-f0-9]{16}", marker):
        raise OSError("Unrecognized subscription marker")
    if state.marker is not None and marker != state.marker:
        # A reboot or library reload can clear the marker before uptime detects it.
        state.marker = marker
        inventory.invalidate(api)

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
    state.marker = token
    return "confirmed"


async def watch(
    api: GrentonCluApi,
    rows: list[dict],
    inventory: EventInventory,
    wake: asyncio.Event,
    record,
    state: SubscriptionState,
) -> None:
    """Monitor one CLU while the listener is enabled, including UDP-only peers."""
    token = "v1_" + secrets.token_hex(8)
    previous = None
    delay = 1
    while True:
        wake.clear()
        try:
            status = await sync(api, rows, inventory, token, state)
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
