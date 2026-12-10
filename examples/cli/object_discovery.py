"""Discover devices and variables from a CLU's generated project files."""

import json
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from clu_management import download_file
from homeassistant_grenton.domain.device_types import DEVICE_ATTRIBUTES

MAX_FILE_BYTES = 1_000_000
_IDENTIFIER = r"[A-Za-z_][A-Za-z_0-9]*"
_NUMBER = r"(?:0[xX][0-9a-fA-F]+|[0-9]+)"
_OBJECT = re.compile(
    rf'\s*(?P<id>{_IDENTIFIER})\s*=\s*OBJECT:new\(\s*(?P<class>{_NUMBER})\s*,\s*'
    rf'(?P<module>mm_[0-9]+)\s*,\s*(?P<channel>{_NUMBER})\s*,\s*"(?P=id)"\s*\)\s*;?\s*'
)
_MODULE = re.compile(
    rf'\s*(?P<id>mm_[0-9]+)\s*=\s*OBJECT:new\(\s*2\s*,\s*(?P<serial>{_NUMBER})\s*,\s*'
    rf'(?P<hardware>{_NUMBER})\s*,\s*"[0-9a-fA-F]+"\s*\)\s*;?\s*(?:--.*)?'
)
_LABEL = re.compile(rf"\s*--\s*NAME_IO\s+(?P<label>[^=]+?)\s*=\s*(?P<id>{_IDENTIFIER})\s*")
_HARDWARE_REVISION = re.compile(r"\bhwVer\s*=\s*0x([0-9a-fA-F]+)\b")
_VARIABLE_TABLE = re.compile(r"\s*_type\s*=\s*\{\s*\}\s*;?\s*(?:--.*)?")
_VARIABLE_TYPE = re.compile(
    r'''\s*_type\s*\[\s*(?P<name_quote>["'])(?P<name>[^"'\\]+)(?P=name_quote)\s*\]'''
    rf'''\s*=\s*(?P<type_quote>["'])(?P<type>{_IDENTIFIER})(?P=type_quote)\s*;?\s*(?:--.*)?'''
)
_SCRIPT_HEADER = re.compile(rf"function\s+(?P<name>{_IDENTIFIER})\s*\((?P<args>[^()]*)\)\s*(?:--.*)?")
_SCRIPT_INIT = re.compile(r"--\s*BEGIN_INIT")
_LONG_COMMENT = re.compile(r"--\[(=*)\[")
_VIRTUAL_OBJECT = re.compile(
    rf'\s*(?P<id>{_IDENTIFIER})\s*=\s*(?P<namespace>OBJECT|GATE):new\(\s*'
    rf'(?P<class>{_NUMBER})\s*,\s*"(?P=id)"\s*\)\s*;?\s*(?:--.*)?'
)
_VIRTUAL_LABEL = re.compile(rf"\s*--\s*NAME_PERIPHERY\s+(?P<label>[^=]+?)\s*=\s*(?P<id>{_IDENTIFIER})\s*")


def _lua_number(value: str) -> int:
    return int(value, 16 if value.lower().startswith("0x") else 10)


def _describe_object(obj: dict[str, str], labels: dict[str, set[str]]) -> dict:
    names = labels.get(obj["id"], set())
    return {
        "id": obj["id"],
        "name": next(iter(names)) if len(names) == 1 else None,
        "class": _lua_number(obj["class"]),
        "channel": _lua_number(obj["channel"]),
    }


@dataclass(frozen=True)
class ProjectDeclarations:
    objects: list[dict[str, str]]
    labels: dict[str, set[str]]
    modules: dict[str, set[tuple[int, int]]]

    def objects_on_module(self, module: str) -> list[dict]:
        return [
            _describe_object(obj, self.labels)
            for obj in self.objects if obj["module"] == module
        ]

    def module_identity(self, module: str) -> tuple[str, int]:
        declarations = self.modules.get(module, set())
        if len(declarations) != 1:
            raise ValueError(f"No unambiguous module declaration for {module} in OM.LUA")
        serial, hardware = next(iter(declarations))
        if serial != int(module.removeprefix("mm_")):
            raise ValueError(f"Module serial conflicts with its declaration name {module}")
        return str(serial), hardware


def _source_text(source: bytes) -> str:
    try:
        return source.decode("utf-8-sig")
    except UnicodeDecodeError:
        return source.decode("cp1250", errors="replace")


def _read_project(source: bytes) -> ProjectDeclarations:
    objects: list[dict[str, str]] = []
    labels: dict[str, set[str]] = {}
    modules: dict[str, set[tuple[int, int]]] = {}
    for line in _source_text(source).splitlines():
        if match := _OBJECT.fullmatch(line):
            objects.append(match.groupdict())
        elif match := _LABEL.fullmatch(line):
            labels.setdefault(match["id"], set()).add(match["label"].strip())
        elif match := _MODULE.fullmatch(line):
            modules.setdefault(match["id"], set()).add((
                _lua_number(match["serial"]), _lua_number(match["hardware"]),
            ))
    return ProjectDeclarations(objects, labels, modules)


def find_object(source: bytes, query: str, *, all_objects: bool = False) -> tuple[dict, list[dict]]:
    project = _read_project(source)
    id_matches = [obj for obj in project.objects if obj["id"] == query]
    matches = id_matches or [
        obj for obj in project.objects if query in project.labels.get(obj["id"], ())
    ]
    if not matches:
        raise ValueError(f"No physical object named {query!r} found in OM.LUA")
    if len(matches) != 1:
        raise ValueError(f"More than one physical object matches {query!r} in OM.LUA")
    obj = matches[0]
    module = obj["module"]
    serial, hardware = project.module_identity(module)
    matched = {
        **_describe_object(obj, project.labels),
        "module_serial": serial,
        "module_hardware_type": hardware,
    }
    related = project.objects_on_module(module) if all_objects else []
    return matched, related


def _read_inventory(inventory: bytes, clu_serial: str) -> dict:
    report = json.loads(inventory)
    if not isinstance(report, dict) or str(report.get("sn")) != clu_serial:
        raise ValueError("CONFIG.JSON does not match the selected CLU serial")
    return report


def _hardware_metadata(record: dict) -> dict:
    return {
        "hardware_type": record.get("hwType"),
        "hardware_revision": record.get("hwVer"),
        "firmware_type": record.get("fwType"),
        "firmware_api": record.get("fwApiVer"),
        "firmware": record.get("fwVer"),
        "status": record.get("status"),
    }


def _inventory_devices(inventory: bytes, clu_serial: str) -> list[dict]:
    report = _read_inventory(inventory, clu_serial)
    devices = []
    for key, bus in (("tfbusDevices", "TF-BUS"), ("zwaveDevices", "Z-WAVE")):
        records = report.get(key, [])
        if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
            raise ValueError(f"Invalid {key} in CONFIG.JSON")
        for record in records:
            serial = record.get("sn")
            devices.append({
                "bus": bus,
                "serial": str(serial) if type(serial) in (str, int) else None,
                **_hardware_metadata(record),
            })
    return devices


def _check_hardware(device: dict, hardware: int) -> None:
    if str(device["hardware_type"]) != str(hardware):
        raise ValueError(f"Hardware type for module {device['serial']} differs between the two files")


def _objects_for_device(project: ProjectDeclarations, device: dict) -> list[dict]:
    if not device["serial"]:
        raise ValueError("Module serial unavailable in CONFIG.JSON")
    module = f"mm_{device['serial']}"
    objects = project.objects_on_module(module)
    if objects or module in project.modules:
        _, hardware = project.module_identity(module)
        _check_hardware(device, hardware)
    return objects


@dataclass(frozen=True)
class CatalogObject:
    descriptor: str
    model: str | None
    channels: int
    element: ET.Element


type HardwareProfile = tuple[int, int, int, int]
type ObjectProfiles = dict[int, list[CatalogObject]]


def _hardware_profile(device: dict) -> HardwareProfile | None:
    selectors = tuple(str(device[key]) for key in (
        "hardware_type", "hardware_revision", "firmware_type", "firmware_api",
    ))
    if not all(value.isascii() and value.isdecimal() for value in selectors):
        return None
    hardware, revision, firmware_type, version = (int(value) for value in selectors)
    return hardware, revision, firmware_type, version


def _catalog_objects(catalog: Path, devices: Iterable[dict]) -> dict[HardwareProfile, ObjectProfiles]:
    requested = {profile for device in devices if (profile := _hardware_profile(device)) is not None}
    hardware_types = {profile[0] for profile in requested}
    objects: dict[HardwareProfile, ObjectProfiles] = {}
    if not requested:
        return objects
    for path in sorted(catalog.glob("module_*.xml")):
        if path.stat().st_size > MAX_FILE_BYTES:
            continue
        try:
            root = ET.parse(path, parser=ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))).getroot()
            if root.tag != "module":
                continue
            hardware = int(root.get("typeId", ""), 16)
            if hardware not in hardware_types:
                continue
        except (ET.ParseError, ValueError):
            continue
        revisions = {
            int(match[1], 16) for child in root if child.tag is ET.Comment
            if (match := _HARDWARE_REVISION.search(child.text or ""))
        }
        if len(revisions) != 1:
            continue
        revision = next(iter(revisions))
        for firmware in root.findall("firmware"):
            try:
                firmware_selector = (
                    int(firmware.get("typeId", ""), 16), int(firmware.get("version", ""), 16),
                )
            except ValueError:
                continue
            profile = (hardware, revision, *firmware_selector)
            if profile not in requested:
                continue
            classes = objects.setdefault(profile, {})
            for native in firmware.findall("object"):
                try:
                    native_class = int(native.get("class", ""))
                    channels = int(native.get("count", ""))
                except ValueError:
                    continue
                classes.setdefault(native_class, []).append(
                    CatalogObject(path.name, root.get("name"), channels, native)
                )
    return objects


def _native_interface(objects: ObjectProfiles, obj: dict) -> dict | None:
    matches = [
        entry for entry in objects.get(obj["class"], ()) if obj["channel"] < entry.channels
    ]
    if len(matches) != 1:
        return None
    entry = matches[0]
    native = entry.element
    return {
        "descriptor": entry.descriptor,
        "model": entry.model,
        "object_type": native.get("name"),
        "attributes": _native_attributes(native),
        "methods": _native_methods(native),
    }


def _interface_container(element: ET.Element) -> ET.Element:
    interface = element.find("interface")
    return interface if interface is not None else element


def _native_attributes(element: ET.Element) -> list[dict]:
    fields = ("index", "name", "type", "unit", "range", "get", "set")
    return [
        {key: feature.attrib[key] for key in fields if key in feature.attrib}
        for feature in _interface_container(element).findall("features/feature")
    ]


def _native_methods(element: ET.Element) -> list[dict]:
    return [
        {**method.attrib, "parameters": [dict(param.attrib) for param in method.findall("param")]}
        for method in _interface_container(element).findall("methods/method")
    ]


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


def _clu_descriptor(catalog: Path, profile: HardwareProfile) -> tuple[Path, ET.Element] | None:
    matches = []
    selectors = ("hardwareType", "hardwareVersion", "firmwareType", "firmwareVersion")
    for path in sorted(catalog.glob("clu*.xml")):
        if path.stat().st_size > MAX_FILE_BYTES:
            continue
        try:
            root = ET.parse(path).getroot()
            if root.tag != "CLU":
                continue
            candidate = tuple(int(root.attrib[key], 16) for key in selectors)
        except (ET.ParseError, KeyError, ValueError):
            continue
        if candidate == profile:
            matches.append((path, root))
    return matches[0] if len(matches) == 1 else None


def _active_source_lines(source: bytes) -> Iterator[str]:
    comment_end = None
    for line in _source_text(source).splitlines():
        if comment_end is not None:
            if comment_end in line:
                comment_end = None
            continue
        text = line.strip()
        if comment := _LONG_COMMENT.match(text):
            closing = f"]{comment[1]}]"
            if closing not in text[comment.end():]:
                comment_end = closing
            continue
        yield line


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
