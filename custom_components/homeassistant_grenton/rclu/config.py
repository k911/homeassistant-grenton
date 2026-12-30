"""Shared RCLU validation and ownership rules for YAML and entry options."""

from copy import deepcopy
from ipaddress import IPv4Address

import probatio as vol
from homeassistant.helpers import config_validation as cv

from ..const import DOMAIN
from ..domain.device_types import CLU_Z_WAVE, clu_device_type

SETTINGS = f"{DOMAIN}_rclu_settings"
DEFAULTS = {"enabled": False, "auto_start": True, "tcp_port": 2001}
UI_SETTINGS = ("enabled", "auto_start", "listen_ip")


def local_ip(value: str) -> str:
    ip = IPv4Address(value)
    if not ip.is_private or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        raise vol.Invalid("Use a local unicast IPv4 address")
    return str(ip)


def _controller(value: str) -> str:
    if not value or value != value.strip():
        raise vol.Invalid("Use the exact imported CLU name")
    try:
        IPv4Address(value)
    except ValueError:
        return value
    raise vol.Invalid("Use the imported CLU name instead of its IP address")


_NAME = vol.All(str, vol.Match(r"^[A-Za-z_][A-Za-z0-9_]{0,31}\Z"))
_EXPOSED_ENTITY = vol.All(
    vol.Any(
        cv.entity_id,
        {
            vol.Required("entity_id"): cv.entity_id,
            vol.Optional("attribute"): vol.Any(None, vol.Match(r"^[A-Za-z_][A-Za-z0-9_]*\Z")),
        },
    ),
    lambda value: {"entity_id": value} if isinstance(value, str) else value,
)
_SCRIPT = {
    vol.Required("script"): vol.All(
        cv.entity_id, vol.Match(r"^script\."), vol.NotIn(["script.all"])
    ),
    vol.Optional("arguments", default=list): vol.All([_NAME], vol.Unique(), vol.Length(max=8)),
    vol.Optional("response_key"): _NAME,
}
_SUBSCRIPTION = {
    vol.Required("object"): _NAME,
    vol.Required("event"): _NAME,
    vol.Optional("attributes", default=list): vol.All([_NAME], vol.Unique(), vol.Length(max=8)),
}
SUBSCRIPTION_ROWS = vol.Schema([_SUBSCRIPTION])
_SETTINGS = {
    vol.Optional("enabled"): cv.boolean,
    vol.Optional("auto_start"): cv.boolean,
    vol.Optional("listen_ip"): vol.All(str, local_ip),
    vol.Optional("tcp_port"): cv.port,
    vol.Optional("udp_port"): cv.port,
    vol.Optional("exposed_entities"): {_NAME: _EXPOSED_ENTITY},
    vol.Optional("actions"): {_NAME: _SCRIPT},
    vol.Optional("subscriptions"): {vol.All(str, _controller): vol.Any(None, SUBSCRIPTION_ROWS)},
}


def _validate(settings: dict) -> dict:
    if settings.get("enabled") and (
        "listen_ip" not in settings or not settings.get("subscriptions")
    ):
        raise vol.Invalid("RCLU requires listen_ip and at least one named CLU under subscriptions")
    for rows in settings.get("subscriptions", {}).values():
        if rows is None:
            continue
        if len({(row["object"], row["event"]) for row in rows}) != len(rows):
            raise vol.Invalid("Duplicate object event on one CLU")
    return settings


validate = vol.All(vol.Schema(_SETTINGS), _validate)


def zwave_names(entry) -> list[str]:
    return [
        clu["name"]
        for clu in entry.data.get("interface", {}).get("clus", [])
        if clu.get("name") and clu_device_type(str(clu.get("serialNumber", ""))) == CLU_Z_WAVE
    ]


def editable_options(yaml: dict, options: dict, names: list[str]) -> dict:
    """Drop shadowed grants permanently. Controller access is independent of callbacks."""
    result = {k: options[k] for k in UI_SETTINGS if k in options and k not in yaml}
    for section in ("exposed_entities", "actions"):
        if values := {
            k: v for k, v in options.get(section, {}).items() if k not in yaml.get(section, {})
        }:
            result[section] = values
    fixed = yaml.get("subscriptions", {})
    allowed = [n for n in options.get("controllers", []) if n in names and n not in fixed]
    if allowed:
        result["controllers"] = allowed
    for name, rows in options.get("subscriptions", {}).items():
        if name not in names:
            continue
        if name in allowed:
            # An empty list explicitly clears a previously managed set.
            result.setdefault("subscriptions", {})[name] = rows
        elif fixed.get(name):
            reserved = {(r["object"], r["event"]) for r in fixed[name]}
            if additions := [r for r in rows if (r["object"], r["event"]) not in reserved]:
                result.setdefault("subscriptions", {})[name] = additions
    return deepcopy(result)


def effective(yaml: dict, ui: dict) -> dict:
    """Build the runtime settings without writing YAML or defaults into options."""
    settings = {**DEFAULTS, **{k: ui[k] for k in UI_SETTINGS if k in ui}, **yaml}
    for section in ("exposed_entities", "actions"):
        settings[section] = {**ui.get(section, {}), **yaml.get(section, {})}
    rows = ui.get("subscriptions", {})
    groups = {name: rows.get(name) for name in ui.get("controllers", [])}
    for name, fixed in yaml.get("subscriptions", {}).items():
        groups[name] = [*fixed, *rows.get(name, [])] if fixed else fixed
    settings["subscriptions"] = groups
    return validate(settings)


CONFIG_SCHEMA = vol.Schema(
    {vol.Optional(DOMAIN): vol.Schema({vol.Optional("rclu"): validate})},
    extra=vol.ALLOW_EXTRA,
)
