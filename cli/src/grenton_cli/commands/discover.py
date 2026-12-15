import argparse
import asyncio
import json
import logging
from collections.abc import Callable
from pathlib import Path

import aiohttp

from grenton_cli.config import get_config_path, load_configuration
from grenton_cli.interface_catalog import cached_catalog, update_catalog
from grenton_cli.object_discovery import (
    MAX_FILE_BYTES,
    discover_clu,
    discover_devices,
    discover_object,
    discover_variables,
    discover_virtual_objects,
)

_LOGGER = logging.getLogger(__name__)


def _format_attributes(attributes: list[dict], indent: str = "") -> list[str]:
    lines = [f"{indent}Attributes ({len(attributes)})"]
    for attribute in attributes:
        access = "/".join(
            label for flag, label in (("get", "read"), ("set", "write"))
            if attribute.get(flag) == "true"
        )
        fields = (attribute.get("index"), attribute.get("name"), attribute.get("unit"), access)
        lines.append(f"{indent}  " + "  ".join(field for field in fields if field))
    return lines


def _format_interface(interface: dict, indent: str = "") -> list[str]:
    lines = _format_attributes(interface["attributes"], indent)
    lines.append(f"{indent}Methods ({len(interface['methods'])})")
    for method in interface["methods"]:
        params = []
        for param in method["parameters"]:
            details = " ".join(
                value for value in (
                    param.get("type"), param.get("unit"), param.get("range"),
                    "optional" if param.get("optional") == "true" else None,
                ) if value
            )
            name = param.get("name", "argument")
            params.append(f"{name} [{details}]" if details else name)
        signature = f"{method.get('name', '')}({', '.join(params)})"
        fields = (method.get("call"), method.get("index"), signature, method.get("return"))
        lines.append(f"{indent}  " + "  ".join(field for field in fields if field))
    return lines


def _module_label(device: dict, model: str | None = None) -> str:
    fields = (model or device.get("model"), device["bus"], device["serial"] or "serial unknown")
    return "  ".join(field for field in fields if field)


def _inventory_lines(device: dict) -> list[str]:
    return [
        f"Hardware      type {device['hardware_type']}  ·  revision {device['hardware_revision']}",
        f"Firmware      {device['firmware']}  ·  type {device['firmware_type']}  ·  API {device['firmware_api']}",
        f"Inventory     {device['status'] or 'status unknown'} (saved CONFIG.JSON)",
    ]


def _format_objects(device: dict, objects: list[dict]) -> list[str]:
    lines = ["", f"Objects on module {device['serial'] or '(serial unknown)'} ({len(objects)})"]
    if error := device.get("object_error"):
        lines.append(f"  {error}")
    for obj in objects:
        interface = obj.get("interface")
        fields = (
            obj["id"], interface.get("object_type") if interface else None,
            f"class {obj['class']}", f"channel {obj['channel']}", obj["name"],
        )
        lines.append("  " + "  ".join(field for field in fields if field))
        if interface:
            lines.extend(_format_interface(interface, indent="    "))
        elif "interface" in obj:
            lines.append("    No unique catalog interface")
    return lines


def _format_result(result: dict) -> str:
    obj, device, clu = (result[key] for key in ("object", "device", "clu"))
    interface = result["interface"]
    identity = _module_label(device, interface.get("model") if interface else None)
    lines = []
    if obj is not None:
        lines.append(f"{obj['id']}  {obj['name']}" if obj["name"] else obj["id"])
    lines.extend((
        f"CLU           {clu['name']}  ({clu['serial']})",
        f"Module        {identity}",
    ))
    if obj is not None:
        object_type = f"class {obj['class']}"
        if interface:
            object_type = f"{interface['object_type']}  ({object_type})"
        lines.append(f"Object        {object_type}  ·  channel index {obj['channel']} (zero-based)")
    lines.extend(_inventory_lines(device))
    if "objects" in result:
        lines.extend(_format_objects(device, result["objects"]))
    elif interface:
        lines.extend(("", f"Native interface  ({interface['descriptor']})"))
        lines.extend(_format_interface(interface))
    return "\n".join(lines)


def _format_devices(result: dict) -> str:
    devices, clu = result["devices"], result["clu"]
    lines = [f"CLU           {clu['name']}  ({clu['serial']})", f"Modules       {len(devices)}"]
    for device in devices:
        lines.extend(("", f"Module        {_module_label(device)}"))
        lines.extend(_inventory_lines(device))
        if "objects" in device:
            lines.extend(_format_objects(device, device["objects"]))
    return "\n".join(lines)


def _format_variables(result: dict) -> str:
    clu, variables = result["clu"], result["variables"]
    lines = [f"CLU           {clu['name']}  ({clu['serial']})", f"Variables     {len(variables)}"]
    width = max((len(variable["name"]) for variable in variables), default=0)
    lines.extend(f"  {variable['name']:<{width}}  {variable['type']}" for variable in variables)
    return "\n".join(lines)


def _format_clu(result: dict) -> str:
    clu = result["clu"]
    lines = [f"CLU           {clu['name']}  ({clu['serial']})", f"Object        {clu['object']}"]
    if mac := clu.get("mac"):
        lines.append(f"MAC address   {mac}")
    if model := clu.get("model"):
        lines.append(f"Model         {model}")
    lines.extend(_inventory_lines(clu))
    if "attributes" in result:
        source = result["descriptor"] or "Built-in attribute list"
        lines.extend(("", source))
        lines.extend(_format_attributes(result["attributes"]))
    if error := result.get("script_error"):
        lines.extend(("", f"Scripts unavailable (USER.LUA)  {error}"))
    else:
        scripts = result["scripts"]
        lines.extend(("", f"Scripts ({len(scripts)})  USER.LUA"))
        lines.extend(f"  {script['name']}({', '.join(script['parameters'])})" for script in scripts)
    return "\n".join(lines)


def _format_virtual_objects(result: dict) -> str:
    clu, objects = result["clu"], result["virtual_objects"]
    lines = [f"CLU              {clu['name']}  ({clu['serial']})", f"Virtual objects  {len(objects)}"]
    if error := result.get("catalog_error"):
        lines.append(f"Catalog          {error}")
    for obj in objects:
        interface = obj.get("interface")
        object_type = f"{obj['namespace']} class {obj['class']}"
        if interface:
            object_type = f"{interface['object_type']} v{interface['version']}  ·  {object_type}"
        fields = (obj["id"], obj["name"], object_type)
        lines.append("  " + "  ".join(field for field in fields if field))
        if interface:
            lines.extend(_format_interface(interface, indent="    "))
        elif "interface" in obj and "catalog_error" not in result:
            lines.append("    Catalog match unavailable")
    return "\n".join(lines)


async def _discover(args: argparse.Namespace, clu, encryption) -> tuple[dict, Callable[[dict], str]]:
    if args.discovery == "variables":
        result = await discover_variables(clu, encryption, timeout=args.timeout)
        return result, _format_variables

    use_cache = args.catalog == ""
    if args.catalog:
        catalog = Path(args.catalog).expanduser()
        if not catalog.is_dir():
            raise ValueError(f"Interface catalog directory does not exist: {catalog}")
    else:
        catalog = cached_catalog() if use_cache else None
    if args.update_catalog or (use_cache and catalog is None):
        try:
            catalog_update = await update_catalog(args.timeout)
        except (aiohttp.ClientError, OSError, ValueError) as error:
            _LOGGER.warning("Could not update the interface catalog (%s)", str(error) or type(error).__name__)
        else:
            if use_cache:
                catalog = catalog_update
    if args.discovery == "virtual-objects":
        result = await discover_virtual_objects(clu, encryption, timeout=args.timeout, catalog=catalog)
        return result, _format_virtual_objects
    if args.discovery == "clu":
        result = await discover_clu(
            clu, encryption, timeout=args.timeout, catalog=catalog,
            include_attributes=args.catalog is not None,
        )
        if catalog is not None and result.get("descriptor") is None:
            _LOGGER.info("No unique controller interface matched the hardware and firmware profile")
        return result, _format_clu

    options = {"timeout": args.timeout, "catalog": catalog, "all_objects": args.all_objects}
    if args.discovery == "devices":
        result = await discover_devices(clu, encryption, **options)
        return result, _format_devices

    result = await discover_object(clu, encryption, args.object, serial=args.device, **options)
    if catalog is not None and not (result["interface"] or result["device"].get("model")):
        _LOGGER.info("No unique native interface matched the module and object profile")
    return result, _format_result


def discover_command(args: argparse.Namespace) -> None:
    try:
        path = get_config_path(args.config)
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ValueError(f"Saved configuration exceeds {MAX_FILE_BYTES} bytes")
        config = load_configuration(path)
        if config is None:
            raise SystemExit(1)
        clu = next((clu for clu in config.clus if clu.name == args.clu), None)
        if clu is None:
            raise ValueError(f"CLU {args.clu!r} not found in the saved configuration")
        result, format_text = asyncio.run(_discover(args, clu, config.encryption))
    except (OSError, ValueError) as error:
        _LOGGER.error("Discovery failed: %s", error)
        raise SystemExit(1) from error
    print(json.dumps(result, indent=2, ensure_ascii=False) if args.output == "json" else format_text(result))
