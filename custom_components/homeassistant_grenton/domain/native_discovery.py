"""Parse native Grenton object addresses and catalog descriptors."""

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict
from xml.etree import ElementTree as ET

from .api.interface_catalog import MAX_INTERFACE_FILE_BYTES
from .module_inventory import InventoryModule, inventory_number, module_records

IDENTIFIER = r"[A-Za-z_][A-Za-z_0-9]*"
NUMBER = r"(?:0[xX][0-9a-fA-F]+|[0-9]+)"
_OBJECT = re.compile(
    rf'\s*(?P<id>{IDENTIFIER})\s*=\s*OBJECT:new\(\s*(?P<class>{NUMBER})\s*,\s*'
    rf'(?P<module>mm_[0-9]+)\s*,\s*(?P<channel>{NUMBER})\s*,\s*"(?P=id)"\s*\)\s*;?\s*'
)
_MODULE = re.compile(
    rf'\s*(?P<id>mm_[0-9]+)\s*=\s*OBJECT:new\(\s*2\s*,\s*(?P<serial>{NUMBER})\s*,\s*'
    rf'(?P<hardware>{NUMBER})\s*,\s*"[0-9a-fA-F]+"\s*\)\s*;?\s*(?:--.*)?'
)
_LABEL = re.compile(rf"\s*--\s*NAME_IO\s+(?P<label>[^=]+?)\s*=\s*(?P<id>{IDENTIFIER})\s*")
_HARDWARE_REVISION = re.compile(r"\bhwVer\s*=\s*0x([0-9a-fA-F]+)\b")
_LONG_COMMENT = re.compile(r"--\[(=*)\[")
_VARIABLE_TABLE = re.compile(r"\s*_type\s*=\s*\{\s*\}\s*;?\s*(?:--.*)?")
_VARIABLE_TYPE = re.compile(
    r'''\s*_type\s*\[\s*(?P<name_quote>["'])(?P<name>[^"'\\]+)(?P=name_quote)\s*\]'''
    rf'''\s*=\s*(?P<type_quote>["'])(?P<type>{IDENTIFIER})(?P=type_quote)\s*;?\s*(?:--.*)?'''
)


def lua_number(value: str) -> int:
    return int(value, 16 if value.lower().startswith("0x") else 10)


ProjectObject = TypedDict("ProjectObject", {"id": str, "name": str | None, "class": int, "channel": int})


class NativeModuleRecord(InventoryModule):
    """Saved identity and project bindings for a discovered module."""

    clu_id: str
    clu_serial: str
    objects: list[ProjectObject]
    model: NotRequired[str | None]
    present: NotRequired[bool]
    enabled: NotRequired[bool]
    read_at: NotRequired[str]


def _describe_object(obj: dict[str, str], labels: dict[str, set[str]]) -> ProjectObject:
    names = labels.get(obj["id"], set())
    return {
        "id": obj["id"],
        "name": next(iter(names)) if len(names) == 1 else None,
        "class": lua_number(obj["class"]),
        "channel": lua_number(obj["channel"]),
    }


@dataclass(frozen=True)
class ProjectDeclarations:
    objects: list[dict[str, str]]
    labels: dict[str, set[str]]
    modules: dict[str, set[tuple[int, int]]]

    def objects_on_module(self, module: str) -> list[ProjectObject]:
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


def source_text(source: bytes) -> str:
    try:
        return source.decode("utf-8-sig")
    except UnicodeDecodeError:
        return source.decode("cp1250", errors="replace")


def read_project(source: bytes) -> ProjectDeclarations:
    objects: list[dict[str, str]] = []
    labels: dict[str, set[str]] = {}
    modules: dict[str, set[tuple[int, int]]] = {}
    for line in active_source_lines(source):
        if match := _OBJECT.fullmatch(line):
            objects.append(match.groupdict())
        elif match := _LABEL.fullmatch(line):
            labels.setdefault(match["id"], set()).add(match["label"].strip())
        elif match := _MODULE.fullmatch(line):
            modules.setdefault(match["id"], set()).add((
                lua_number(match["serial"]), lua_number(match["hardware"]),
            ))
    return ProjectDeclarations(objects, labels, modules)


def project_variables(source: bytes) -> dict[str, str]:
    """Read Object Manager variable names and types from a generated project."""
    variables: dict[str, str] = {}
    has_table = False
    for line in active_source_lines(source):
        if match := _VARIABLE_TYPE.fullmatch(line):
            name, kind = match["name"], match["type"]
            if variables.setdefault(name, kind) != kind:
                raise ValueError(f"Conflicting types for variable {name!r} in OM.LUA")
        elif _VARIABLE_TABLE.fullmatch(line):
            has_table = True
    if not variables and not has_table:
        raise ValueError("Object Manager variable declarations are unavailable in OM.LUA")
    return variables


def find_object(source: bytes, query: str, *, all_objects: bool = False) -> tuple[dict[str, object], list[ProjectObject]]:
    project = read_project(source)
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


def read_inventory(inventory: bytes, clu_serial: str) -> dict[str, object]:
    report = json.loads(inventory)
    if not isinstance(report, dict) or str(report.get("sn")) != clu_serial:
        raise ValueError("CONFIG.JSON does not match the selected CLU serial")
    return report


def hardware_metadata(record: Mapping[str, object]) -> dict[str, object]:
    return {
        "hardware_type": record.get("hwType"),
        "hardware_revision": record.get("hwVer"),
        "firmware_type": record.get("fwType"),
        "firmware_api": record.get("fwApiVer"),
        "firmware": record.get("fwVer"),
        "status": record.get("status"),
    }


def inventory_devices(report: Mapping[str, object]) -> list[dict[str, object]]:
    devices = []
    for bus, records in module_records(report).items():
        for record in records:
            serial = record.get("sn")
            devices.append({
                "bus": bus,
                "serial": str(serial) if type(serial) in (str, int) else None,
                **hardware_metadata(record),
            })
    return devices


def _check_hardware(device: Mapping[str, object], hardware: int) -> None:
    if inventory_number(device.get("hardware_type")) != hardware:
        raise ValueError(f"Hardware type for module {device['serial']} differs between the two files")


def objects_for_device(project: ProjectDeclarations, device: Mapping[str, object]) -> list[ProjectObject]:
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


@dataclass(frozen=True)
class ModuleCatalog:
    objects: dict[HardwareProfile, ObjectProfiles]
    models: dict[int, str]


def hardware_profile(device: Mapping[str, object]) -> HardwareProfile | None:
    hardware = inventory_number(device.get("hardware_type"))
    revision = inventory_number(device.get("hardware_revision"))
    firmware_type = inventory_number(device.get("firmware_type"))
    api_version = inventory_number(device.get("firmware_api"))
    if hardware is None or revision is None or firmware_type is None or api_version is None:
        return None
    return hardware, revision, firmware_type, api_version


def module_catalog(catalog: Path, devices: Iterable[Mapping[str, object]]) -> ModuleCatalog:
    requested: dict[int, dict[HardwareProfile, bool]] = {}
    for device in devices:
        if (profile := hardware_profile(device)) is not None:
            requested.setdefault(profile[0], {})[profile] = device.get("bus") == "Z-WAVE"
    objects: dict[HardwareProfile, ObjectProfiles] = {}
    latest_tfbus: dict[HardwareProfile, tuple[int, ObjectProfiles]] = {}
    generic_zwave: dict[HardwareProfile, ObjectProfiles] = {}
    names: dict[int, set[str]] = {}
    if not requested:
        return ModuleCatalog({}, {})
    for path in sorted(catalog.glob("module_*.xml")):
        if path.stat().st_size > MAX_INTERFACE_FILE_BYTES:
            continue
        try:
            root = ET.parse(path, parser=ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))).getroot()
            if root.tag != "module":
                continue
            hardware = int(root.get("typeId", ""), 16)
            if hardware not in requested:
                continue
            if name := root.get("name"):
                names.setdefault(hardware, set()).add(name)
        except (ET.ParseError, ValueError):
            continue
        revisions = {
            int(match[1], 16) for child in root if child.tag is ET.Comment  # type: ignore[comparison-overlap]
            if (match := _HARDWARE_REVISION.search(child.text or ""))
        }
        if len(revisions) > 1:
            continue
        descriptor_revision = next(iter(revisions), None)
        for firmware in root.findall("firmware"):
            try:
                firmware_selector = (
                    int(firmware.get("typeId", ""), 16), int(firmware.get("version", ""), 16),
                )
            except ValueError:
                continue
            for profile, zwave in requested[hardware].items():
                _, revision, firmware_type, firmware_api = profile
                exact_revision = descriptor_revision == revision or (zwave and descriptor_revision is None)
                if firmware_selector == (firmware_type, firmware_api):
                    if exact_revision:
                        classes = objects.setdefault(profile, {})
                    elif not zwave and descriptor_revision is not None:
                        latest = latest_tfbus.get(profile)
                        if latest is None or descriptor_revision > latest[0]:
                            latest = latest_tfbus[profile] = (descriptor_revision, {})
                        if descriptor_revision < latest[0]:
                            continue
                        classes = latest[1]
                    else:
                        continue
                elif zwave and exact_revision and firmware_selector == (firmware_type, 0xFF):
                    # The Z-Wave catalog supplies generic API descriptors per product ID.
                    classes = generic_zwave.setdefault(profile, {})
                else:
                    continue
                for native in firmware.findall("object"):
                    try:
                        native_class = int(native.get("class", ""))
                        channels = int(native.get("count", ""))
                    except ValueError:
                        continue
                    classes.setdefault(native_class, []).append(
                        CatalogObject(path.name, root.get("name"), channels, native)
                    )
    newer_tfbus = {
        profile: classes for profile, (revision, classes) in latest_tfbus.items()
        if profile[1] > revision
    }
    models = {hardware: next(iter(matches)) for hardware, matches in names.items() if len(matches) == 1}
    return ModuleCatalog(generic_zwave | newer_tfbus | objects, models)


def catalog_objects(catalog: Path, devices: Iterable[Mapping[str, object]]) -> dict[HardwareProfile, ObjectProfiles]:
    return module_catalog(catalog, devices).objects


def catalog_model(catalog: ModuleCatalog, device: Mapping[str, object]) -> str | None:
    if (profile := hardware_profile(device)) is None:
        return None
    classes = catalog.objects.get(profile, {})
    models = {entry.model for entries in classes.values() for entry in entries if entry.model}
    return next(iter(models)) if len(models) == 1 else catalog.models.get(profile[0])


def native_object(objects: ObjectProfiles, obj: ProjectObject) -> CatalogObject | None:
    matches = [
        entry for entry in objects.get(obj["class"], ()) if 0 <= obj["channel"] < entry.channels
    ]
    return matches[0] if len(matches) == 1 else None


def native_object_bindings(catalog: ModuleCatalog, module: NativeModuleRecord) -> list[tuple[ProjectObject, CatalogObject]]:
    hardware = hardware_profile(module)
    profile = catalog.objects.get(hardware, {}) if hardware is not None else {}
    return [
        (obj, native)
        for obj in module.get("objects", ())
        if (native := native_object(profile, obj)) is not None
    ]


def has_native_entities(bindings: Iterable[tuple[ProjectObject, CatalogObject]]) -> bool:
    return any(
        re.fullmatch(IDENTIFIER, obj["id"]) is not None
        and next(readable_features(native.element), None) is not None
        for obj, native in bindings
    )


def native_interface(objects: ObjectProfiles, obj: ProjectObject) -> dict[str, object] | None:
    if (entry := native_object(objects, obj)) is None:
        return None
    native = entry.element
    return {
        "descriptor": entry.descriptor,
        "model": entry.model,
        "object_type": native.get("name"),
        "attributes": native_attributes(native),
        "methods": native_methods(native),
    }


def interface_container(element: ET.Element) -> ET.Element:
    interface = element.find("interface")
    return interface if interface is not None else element


def readable_features(element: ET.Element) -> Iterator[tuple[str, str, ET.Element]]:
    """Yield the indexed attributes that can back Home Assistant entities."""
    for feature in interface_container(element).findall("features/feature"):
        index, name = feature.get("index", ""), feature.get("name", "").strip()
        if feature.get("get") == "true" and name and re.fullmatch(r"[0-9]{1,5}", index):
            yield str(int(index)), name, feature


def native_attributes(element: ET.Element) -> list[dict[str, str]]:
    fields = ("index", "name", "type", "unit", "range", "get", "set")
    return [
        {key: feature.attrib[key] for key in fields if key in feature.attrib}
        for feature in interface_container(element).findall("features/feature")
    ]


def native_methods(element: ET.Element) -> list[dict[str, str | list[dict[str, str]]]]:
    return [
        {**method.attrib, "parameters": [dict(param.attrib) for param in method.findall("param")]}
        for method in interface_container(element).findall("methods/method")
    ]


def clu_descriptor(catalog: Path, profile: HardwareProfile) -> tuple[Path, ET.Element] | None:
    matches = []
    selectors = ("hardwareType", "hardwareVersion", "firmwareType", "firmwareVersion")
    for path in sorted(catalog.glob("clu*.xml")):
        if path.stat().st_size > MAX_INTERFACE_FILE_BYTES:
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


def active_source_lines(source: bytes) -> Iterator[str]:
    comment_end = None
    for line in source_text(source).splitlines():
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
