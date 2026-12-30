"""Small, fixed-size RCLU messages shared with HAIntegrationLib.lua."""

import asyncio
import math
import re
from typing import Any

from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError

from ..domain.api.clu import GrentonCluApi

# 21..29 header bytes + 96 ASCII bytes + optional CRLF, padded by Grenton.
FRAME_SIZE = 128
_REQUEST = re.compile(rb"req:([0-9.]{7,15}):([0-9a-fA-F]{8}):(.{96})(?:\r\n)?")
_VARIABLE = re.compile(rb'getVar\("HA1\|([A-Za-z0-9_.|+-]+)~*"\)')
# Only the fixed read grammar is valid. Never evaluate incoming expressions.
_GET = re.compile(rb"HA_([A-Za-z_][A-Za-z0-9_]{0,31}):get\(0 *\)")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,31}")
_NUMBER = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
EVENT = "grenton_rclu_event"


def decode(
    api: GrentonCluApi, data: bytes, host: str
) -> tuple[bytes, list[str]] | None:
    if host != api.clu.ip or len(data) != FRAME_SIZE:
        return None
    match = _REQUEST.fullmatch(api.cipher.decrypt(data) or b"")
    if not match or match[1] != host.encode():
        return None
    if read := _GET.fullmatch(match[3]):
        return match[2], ["G", read[1].decode("ascii")]
    if var := _VARIABLE.fullmatch(match[3]):
        parts = var[1].decode("ascii").split("|")
        if parts[0] in ("R", "E", "A"):
            return match[2], parts
    return None


def _scalar(value: str) -> bool | int | float | str:
    if value in ("true", "false"):
        return value == "true"
    if _NUMBER.fullmatch(value) and math.isfinite(float(value)):
        return int(value) if value.lstrip("+-").isdigit() else float(value)
    if value.startswith("s") and len(value) > 1:
        return value[1:]
    raise ValueError("Invalid RCLU scalar")


def read_value(hass: HomeAssistant, entity_id: str, attribute: str | None) -> str:
    state = hass.states.get(entity_id)
    if state is None or state.state in ("unknown", "unavailable"):
        return "nil"
    value = state.state if attribute is None else state.attributes.get(attribute)
    if isinstance(value, bool):
        return "true" if value else "false"
    if not isinstance(value, (str, int, float)):
        return "nil"
    if value in ("on", "off"):
        return "true" if value == "on" else "false"
    text = str(value)
    if len(text) <= 32 and _NUMBER.fullmatch(text) and math.isfinite(float(text)):
        return text
    return "nil"


async def _call_script(hass: HomeAssistant, action: dict, variables: dict) -> str:
    script = action["script"]
    if not (state := hass.states.get(script)) or state.state in (
        "unknown",
        "unavailable",
    ):
        raise ValueError("Script unavailable")
    try:
        if "response_key" not in action:
            await hass.services.async_call(
                "script",
                "turn_on",
                {"entity_id": script, "variables": variables},
                blocking=False,
            )
            return "true"
        # Only a named HA script service supports returning a response.
        service = script.split(".", 1)[1]
        if not hass.services.has_service("script", service) or (
            hass.services.supports_response("script", service) == SupportsResponse.NONE
        ):
            raise ValueError("Script does not support responses")
        async with asyncio.timeout(0.2):
            response = await hass.services.async_call(
                "script", service, variables, blocking=True, return_response=True
            )
    except (TimeoutError, HomeAssistantError) as err:
        raise ValueError("Script did not respond") from err
    result = (response or {}).get(action["response_key"])
    if isinstance(result, bool):
        return "true" if result else "false"
    if (
        isinstance(result, (float, int))
        and len(str(result)) <= 32
        and math.isfinite(result)
    ):
        return str(result)
    raise ValueError("Missing or unsupported script response")


async def dispatch(
    hass: HomeAssistant, config: dict[str, Any], clu: str, parts: list[str]
) -> tuple[str, str]:
    """The CLU selects its events. Only HA selects entities and action targets."""
    match parts:
        case ["R" | "G", alias] if alias in config["exposed_entities"]:
            entity = config["exposed_entities"][alias]
            value = read_value(hass, entity["entity_id"], entity.get("attribute"))
            method = ":get" if parts[0] == "G" else "getVar"
            return value, f"{method} · Read {alias}"
        case ["A", alias, *args] if alias in config["actions"]:
            action = config["actions"][alias]
            variables = dict(zip(action["arguments"], map(_scalar, args), strict=True))
            result = await _call_script(hass, action, variables)
            verb = "Received result for" if "response_key" in action else "Queued"
            return result, f"{verb} {alias}"
        case ["E", obj, event, *args]:
            names = args[::2]
            if (
                len(names) > 8
                or len(set(names)) != len(names)
                or not all(_NAME.fullmatch(name) for name in (obj, event, *names))
            ):
                raise ValueError("Invalid event or attributes")
            attributes = dict(zip(names, map(_scalar, args[1::2]), strict=True))
            hass.bus.async_fire(
                EVENT,
                {
                    "clu": clu,
                    "object": obj,
                    "event": event,
                    "attributes": attributes,
                },
            )
            return "true", f"Event {obj}.{event}"
    raise ValueError("Unsupported RCLU message")
