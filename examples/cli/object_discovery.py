"""Discover devices and variables from a CLU's generated project files."""

import re
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET

from clu_management import download_file
from homeassistant_grenton.domain.device_types import DEVICE_ATTRIBUTES
from homeassistant_grenton.domain.native_discovery import (
    IDENTIFIER as _IDENTIFIER,
    NUMBER as _NUMBER,
    ObjectProfiles,
    active_source_lines as _active_source_lines,
    catalog_objects as _catalog_objects,
    clu_descriptor as _clu_descriptor,
    find_object as find_object,
    hardware_metadata as _hardware_metadata,
    hardware_profile as _hardware_profile,
    inventory_devices,
    lua_number as _lua_number,
    native_attributes as _native_attributes,
    native_interface as _native_interface,
    native_methods as _native_methods,
    objects_for_device as _objects_for_device,
    read_inventory as _read_inventory,
    read_project as _read_project,
    source_text as _source_text,
    _check_hardware,
)

MAX_FILE_BYTES = 1_000_000
_VARIABLE_TABLE = re.compile(r"\s*_type\s*=\s*\{\s*\}\s*;?\s*(?:--.*)?")
_VARIABLE_TYPE = re.compile(
    r'''\s*_type\s*\[\s*(?P<name_quote>["'])(?P<name>[^"'\\]+)(?P=name_quote)\s*\]'''
    rf'''\s*=\s*(?P<type_quote>["'])(?P<type>{_IDENTIFIER})(?P=type_quote)\s*;?\s*(?:--.*)?'''
)
_SCRIPT_HEADER = re.compile(rf"function\s+(?P<name>{_IDENTIFIER})\s*\((?P<args>[^()]*)\)\s*(?:--.*)?")
_SCRIPT_INIT = re.compile(r"--\s*BEGIN_INIT")
_VIRTUAL_OBJECT = re.compile(
    rf'\s*(?P<id>{_IDENTIFIER})\s*=\s*(?P<namespace>OBJECT|GATE):new\(\s*'
    rf'(?P<class>{_NUMBER})\s*,\s*"(?P=id)"\s*\)\s*;?\s*(?:--.*)?'
)
_VIRTUAL_LABEL = re.compile(rf"\s*--\s*NAME_PERIPHERY\s+(?P<label>[^=]+?)\s*=\s*(?P<id>{_IDENTIFIER})\s*")


def _inventory_devices(inventory: bytes, clu_serial: str) -> list[dict]:
    return inventory_devices(_read_inventory(inventory, clu_serial))


def _enrich_device(device: dict, objects: list[dict], catalog: ObjectProfiles) -> None:
    models = {entry.model for entries in catalog.values() for entry in entries if entry.model}
    if len(models) == 1:
        device["model"] = next(iter(models))
    for obj in objects:
        obj["interface"] = _native_interface(catalog, obj)


async def discover_object(
    clu, encryption, query: str | None = None, *, serial: str | None = None,
    timeout: float, catalog: Path | None, all_objects: bool = False,
) -> dict:
    """Find a module by object name or serial in one CLU's files."""
    if (query is None) == (serial is None):
        raise ValueError("Select one object name or module serial")

    async def read(path: str) -> bytes:
        return await download_file(clu, encryption, path, timeout=timeout, max_bytes=MAX_FILE_BYTES)

    obj = None
    related = []
    if query is not None:
        obj, related = find_object(await read(r"a:\OM.LUA"), query, all_objects=all_objects)
        serial = obj["module_serial"]
    assert serial is not None
    devices = _inventory_devices(await read(r"a:\CONFIG.JSON"), clu.serial_number)
    matches = [device for device in devices if device["serial"] == serial]
    if len(matches) != 1:
        raise ValueError(f"Module {serial} has no unique match in CONFIG.JSON")
    device = matches[0]
    if obj is not None:
        _check_hardware(device, obj["module_hardware_type"])
    elif all_objects:
        project = _read_project(await read(r"a:\OM.LUA"))
        related = _objects_for_device(project, device)

    catalog_objects = _catalog_objects(catalog, [device]) if catalog is not None else {}
    profile = catalog_objects.get(_hardware_profile(device), {})
    if catalog is not None:
        _enrich_device(device, related, profile)
    result = {
        "clu": {"name": clu.name, "serial": clu.serial_number},
        "object": obj,
        "device": device,
        "interface": _native_interface(profile, obj) if obj is not None else None,
    }
    if all_objects:
        result["objects"] = related
    return result


async def discover_devices(
    clu, encryption, *, timeout: float, catalog: Path | None, all_objects: bool = False,
) -> dict:
    """List the modules from one inventory and optionally join one project source."""
    inventory = await download_file(
        clu, encryption, r"a:\CONFIG.JSON", timeout=timeout, max_bytes=MAX_FILE_BYTES,
    )
    devices = _inventory_devices(inventory, clu.serial_number)
    project = None
    if all_objects and devices:
        source = await download_file(
            clu, encryption, r"a:\OM.LUA", timeout=timeout, max_bytes=MAX_FILE_BYTES,
        )
        project = _read_project(source)

    catalog_objects = _catalog_objects(catalog, devices) if catalog is not None else {}
    serial_counts = Counter(device["serial"] for device in devices)
    for device in devices:
        objects = []
        if project is not None:
            try:
                serial = device["serial"]
                if serial and serial_counts[serial] > 1:
                    raise ValueError(f"Module {serial} has no unique match in CONFIG.JSON")
                objects = _objects_for_device(project, device)
            except ValueError as error:
                device["object_error"] = str(error)
            device["objects"] = objects
        if catalog is not None:
            profile = catalog_objects.get(_hardware_profile(device), {})
            _enrich_device(device, objects, profile)

    return {"clu": {"name": clu.name, "serial": clu.serial_number}, "devices": devices}


def _project_variables(source: bytes) -> dict[str, str]:
    variables: dict[str, str] = {}
    has_table = False
    for line in _source_text(source).splitlines():
        if match := _VARIABLE_TYPE.fullmatch(line):
            name, kind = match["name"], match["type"]
            if variables.setdefault(name, kind) != kind:
                raise ValueError(f"Conflicting types for variable {name!r} in OM.LUA")
        elif _VARIABLE_TABLE.fullmatch(line):
            has_table = True
    if not variables and not has_table:
        raise ValueError("Object Manager variable declarations are unavailable in OM.LUA")
    return variables


async def discover_variables(clu, encryption, *, timeout: float) -> dict:
    """List the names and types registered by Object Manager on one CLU."""
    source = await download_file(
        clu, encryption, r"a:\OM.LUA", timeout=timeout, max_bytes=MAX_FILE_BYTES,
    )
    variables = _project_variables(source)
    return {
        "clu": {"name": clu.name, "serial": clu.serial_number},
        "variables": [{"name": name, "type": kind} for name, kind in sorted(variables.items())],
    }


def _project_scripts(source: bytes) -> list[dict]:
    scripts: dict[str, list[str]] = {}
    candidate = None
    for line in _active_source_lines(source):
        text = line.strip()
        if match := _SCRIPT_HEADER.fullmatch(line):
            candidate = match
        elif _SCRIPT_INIT.fullmatch(text) and candidate is not None:
            parameters = [name.strip() for name in candidate["args"].split(",")] if candidate["args"].strip() else []
            scripts[candidate["name"]] = parameters
            candidate = None
        elif text and not text.startswith("--"):
            candidate = None
    return [{"name": name, "parameters": parameters} for name, parameters in sorted(scripts.items())]


async def discover_clu(
    clu, encryption, *, timeout: float, catalog: Path | None, include_attributes: bool = True,
) -> dict:
    """Read CLU identity, project scripts, and optional attribute definitions."""
    inventory = await download_file(
        clu, encryption, r"a:\CONFIG.JSON", timeout=timeout, max_bytes=MAX_FILE_BYTES,
    )
    report = _read_inventory(inventory, clu.serial_number)
    metadata = _hardware_metadata(report)
    mac = report.get("mac")
    result = {
        "clu": {
            "name": clu.name, "serial": clu.serial_number, "object": clu.object_name,
            "mac": (mac.strip() or None) if isinstance(mac, str) else None,
            **metadata,
        },
    }
    if include_attributes:
        profile = _hardware_profile(metadata)
        descriptor = _clu_descriptor(catalog, profile) if catalog is not None and profile is not None else None
        if descriptor is None:
            result.update(
                attribute_source="built-in",
                descriptor=None,
                attributes=[
                    {"index": str(index), "name": name}
                    for index, name in DEVICE_ATTRIBUTES.get(clu.device_type, {}).items()
                ],
            )
        else:
            path, element = descriptor
            result["clu"]["model"] = element.get("typeName")
            result.update(attribute_source="catalog", descriptor=path.name, attributes=_native_attributes(element))
    try:
        source = await download_file(
            clu, encryption, r"a:\USER.LUA", timeout=timeout, max_bytes=MAX_FILE_BYTES,
        )
    except (OSError, ValueError) as error:
        result["scripts"] = []
        result["script_error"] = str(error)
    else:
        result["scripts"] = _project_scripts(source)
    return result


def _project_virtual_objects(source: bytes) -> list[dict]:
    declarations = []
    labels: dict[str, set[str]] = {}
    for line in _active_source_lines(source):
        if match := _VIRTUAL_OBJECT.fullmatch(line):
            declarations.append(match.groupdict())
        elif match := _VIRTUAL_LABEL.fullmatch(line):
            labels.setdefault(match["id"], set()).add(match["label"].strip())
    return [
        {
            "id": obj["id"],
            "name": next(iter(names)) if len(names) == 1 else None,
            "class": _lua_number(obj["class"]),
            "namespace": obj["namespace"],
        }
        for obj in declarations if (names := labels.get(obj["id"]))
    ]


def _virtual_interfaces(catalog: Path, controller: ET.Element) -> dict[tuple[str, int], dict]:
    supported = {
        (ref.get("name"), ref.get("version")) for ref in controller.findall("objects/object")
        if ref.get("maxInstances") != "0"
    }
    candidates: dict[tuple[str, int], list[dict]] = {}
    for path in sorted(catalog.glob("object_*.xml")):
        if path.stat().st_size > MAX_FILE_BYTES:
            continue
        try:
            root = ET.parse(path).getroot()
            name, version = root.get("name"), root.get("version")
            if root.tag != "object" or (name, version) not in supported:
                continue
            key = (root.get("className", "OBJECT"), int(root.attrib["class"]))
        except (ET.ParseError, KeyError, ValueError):
            continue
        candidates.setdefault(key, []).append({
            "descriptor": path.name,
            "object_type": name,
            "version": version,
            "attributes": _native_attributes(root),
            "methods": _native_methods(root),
        })
    return {key: entries[0] for key, entries in candidates.items() if len(entries) == 1}


async def discover_virtual_objects(clu, encryption, *, timeout: float, catalog: Path | None) -> dict:
    """List the named virtual objects in the deployed Object Manager project."""
    source = await download_file(
        clu, encryption, r"a:\OM.LUA", timeout=timeout, max_bytes=MAX_FILE_BYTES,
    )
    objects = _project_virtual_objects(source)
    result = {"clu": {"name": clu.name, "serial": clu.serial_number}, "virtual_objects": objects}
    if catalog is None or not objects:
        return result

    interfaces = {}
    try:
        inventory = await download_file(
            clu, encryption, r"a:\CONFIG.JSON", timeout=timeout, max_bytes=MAX_FILE_BYTES,
        )
        profile = _hardware_profile(_hardware_metadata(_read_inventory(inventory, clu.serial_number)))
    except (OSError, ValueError) as error:
        result["catalog_error"] = str(error)
    else:
        descriptor = _clu_descriptor(catalog, profile) if profile is not None else None
        if descriptor is not None:
            path, controller = descriptor
            result["controller_descriptor"] = path.name
            interfaces = _virtual_interfaces(catalog, controller)
        else:
            result["catalog_error"] = "No unique controller interface matched the hardware and firmware profile"

    for obj in objects:
        obj["interface"] = interfaces.get((obj["namespace"], obj["class"]))
    return result
