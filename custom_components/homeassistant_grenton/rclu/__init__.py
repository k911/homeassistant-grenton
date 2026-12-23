"""Share one RCLU listener across the controllers of a Grenton entry."""

import logging
from collections import Counter

import probatio as vol
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.service import async_register_admin_service

from ..const import DOMAIN
from ..integration_config import GrentonConfigEntry
from .config import local_ip
from .entities import SERVICE, ListenerButton, ListenerRunning, library_entities
from .listener import Listener

_LOGGER = logging.getLogger(__name__)
SETTINGS = f"{DOMAIN}_rclu_settings"
_SCHEMA = vol.Schema(
    {
        vol.Required("command"): vol.In(["start", "stop", "clear_logs", "log_status"]),
        vol.Optional("duration_minutes", default=0): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=1440)
        ),
    }
)


async def async_attach(hass: HomeAssistant, entry: GrentonConfigEntry) -> None:
    if not (settings := hass.data.get(SETTINGS)):
        return
    runtime = entry.runtime_data
    subscriptions = settings["subscriptions"]
    controllers = runtime.coordinator._apis.values()
    matches = [api for api in controllers if api.clu.name in subscriptions]
    if not matches:
        _LOGGER.debug("No configured RCLU name matches entry %s", entry.entry_id)
        return
    names = Counter(api.clu.name for api in matches)
    addresses = Counter(api.clu.ip for api in controllers)
    if hass.config_entries is not None:
        for other in hass.config_entries.async_entries(
            DOMAIN, include_ignore=False, include_disabled=False
        ):
            if other.entry_id == entry.entry_id:
                continue
            for clu in other.data.get("interface", {}).get("clus", []):
                if clu.get("name") in subscriptions:
                    _LOGGER.error(
                        "RCLU name %s is ambiguous across Grenton entries", clu["name"]
                    )
                    return
    for name in subscriptions:
        if names[name] != 1:
            _LOGGER.error(
                "RCLU requires exactly one controller named %s in this entry", name
            )
            return
    apis = {}
    for api in matches:
        try:
            host = local_ip(api.clu.ip)
        except ValueError, vol.Invalid:
            _LOGGER.error("RCLU requires a local IPv4 address for %s", api.clu.name)
            return
        if addresses[host] != 1:
            _LOGGER.error(
                "RCLU controller %s shares its address with another CLU", api.clu.name
            )
            return
        apis[host] = api
    if hass.services.has_service(DOMAIN, SERVICE):
        _LOGGER.error("An RCLU listener is already configured")
        return
    listener = Listener(hass, apis, settings, entry.entry_id)
    if any(subscriptions.values()) and runtime.interface_catalog:
        listener.catalog = await runtime.interface_catalog.async_load_installed()
    status = listener.status
    runtime.clu_entities.extend(
        [
            status,
            ListenerRunning(listener),
            ListenerButton(listener, "start"),
            ListenerButton(listener, "stop"),
        ]
    )

    for api in controllers:
        runtime.clu_entities.extend(
            library_entities(runtime.coordinator, api.clu, entry.entry_id)
        )

    async def control(call: ServiceCall) -> None:
        match call.data["command"]:
            case "start":
                await listener.start(call.data["duration_minutes"])
            case "stop":
                async with listener.lock:
                    listener.stop()
            case "clear_logs":
                status.lines.clear()
                status.record("Activity cleared")
            case "log_status":
                status.record(
                    f"Status · {status.native_value} · TCP connected {status.stats['tcp_connected']}"
                )

    @callback
    def unload() -> None:
        listener.shutdown()
        hass.services.async_remove(DOMAIN, SERVICE)

    @callback
    def shutdown(_event: Event) -> None:
        listener.shutdown()

    async_register_admin_service(hass, DOMAIN, SERVICE, control, _SCHEMA)
    entry.async_on_unload(unload)
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, shutdown)
    )
    if settings["auto_start"]:
        try:
            await listener.start()
        except HomeAssistantError as err:
            _LOGGER.error("%s", err)
