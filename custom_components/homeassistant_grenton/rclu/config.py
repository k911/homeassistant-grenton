"""Optional grenton.rclu YAML settings."""

from ipaddress import IPv4Address

import probatio as vol
from homeassistant.helpers import config_validation as cv

from ..const import DOMAIN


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
            vol.Optional("attribute"): vol.Any(
                None, vol.Match(r"^[A-Za-z_][A-Za-z0-9_]*\Z")
            ),
        },
    ),
    lambda value: {"entity_id": value} if isinstance(value, str) else value,
)
_SCRIPT = {
    vol.Required("script"): vol.All(
        cv.entity_id, vol.Match(r"^script\."), vol.NotIn(["script.all"])
    ),
    vol.Optional("arguments", default=list): vol.All(
        [_NAME], vol.Unique(), vol.Length(max=8)
    ),
    vol.Optional("response_key"): _NAME,
}
_SUBSCRIPTION = {
    vol.Required("object"): _NAME,
    vol.Required("event"): _NAME,
    vol.Optional("attributes", default=list): vol.All(
        [_NAME], vol.Unique(), vol.Length(max=8)
    ),
}
_SETTINGS = {
    vol.Optional("enabled", default=False): cv.boolean,
    vol.Optional("auto_start", default=True): cv.boolean,
    vol.Optional("listen_ip"): vol.All(str, local_ip),
    vol.Optional("tcp_port", default=2001): cv.port,
    vol.Optional("udp_port"): cv.port,
    vol.Optional("exposed_entities", default=dict): {_NAME: _EXPOSED_ENTITY},
    vol.Optional("actions", default=dict): {_NAME: _SCRIPT},
    vol.Optional("subscriptions", default=dict): {
        vol.All(str, _controller): vol.Any(None, [_SUBSCRIPTION])
    },
}


def _validate(settings: dict) -> dict:
    if settings["enabled"] and (
        "listen_ip" not in settings or not settings["subscriptions"]
    ):
        raise vol.Invalid(
            "RCLU requires listen_ip and at least one named CLU under subscriptions"
        )
    for rows in settings["subscriptions"].values():
        if rows is None:
            continue
        if len({(row["object"], row["event"]) for row in rows}) != len(rows):
            raise vol.Invalid("Duplicate object event on one CLU")
    return settings


CONFIG_SCHEMA = vol.Schema(
    {
        vol.Optional(DOMAIN): vol.Schema(
            {vol.Optional("rclu"): vol.All(vol.Schema(_SETTINGS), _validate)}
        )
    },
    extra=vol.ALLOW_EXTRA,
)
