"""Reconcile Home Assistant registry rows and apply user polling preferences."""

import logging
from asyncio import Handle
from collections.abc import Collection

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .discovery.physical import MODULE_ID_PREFIX
from .domain.clu import GrentonClu
from .domain.state_object import GrentonStateObject
from .entities.base import GrentonStateEntity
from .entities.clu.clu import GrentonCluEntity, clu_device_info
from .entities.modules.physical_devices import NativeModule
from .entities.widgets.devices.base import BaseGrentonDevice
from .entity_groups import PHYSICAL, grouped_entities
from .integration_config import GrentonConfigEntry
from .platforms import entity_domain

_LOGGER = logging.getLogger(__name__)


@callback
def async_track_entity_reads(
    hass: HomeAssistant,
    entry: GrentonConfigEntry,
    required_sources: Collection[GrentonStateObject],
) -> None:
    """Apply registry settings before the first CLU read and after user changes."""
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    runtime = entry.runtime_data
    consumers = [
        ((domain, unique_id), entity, sources)
        for _, entity in grouped_entities(runtime)
        if isinstance(entity, GrentonStateEntity)
        and (sources := entity.read_sources)
        and (domain := entity_domain(entity)) is not None
        and (unique_id := entity.unique_id) is not None
    ]
    pending: Handle | None = None

    @callback
    def update_reads() -> None:
        nonlocal pending
        pending = None
        registered = {
            (row.domain, row.unique_id): row
            for row in er.async_entries_for_config_entry(registry, entry.entry_id)
            if row.platform == DOMAIN
        }
        enabled = list(required_sources)
        disabled: list[GrentonStateObject] = []
        for key, entity, sources in consumers:
            row = registered.get(key)
            if row is not None:
                is_disabled = row.disabled_by is not None
            else:
                is_disabled = (
                    entry.pref_disable_new_entities or not entity.entity_registry_enabled_default
                )
            if not is_disabled and (info := entity.device_info) and isinstance(info.identifiers, set):
                is_disabled = any(
                    device.disabled_by is not None
                    for identifier in info.identifiers
                    if (device := devices.async_get_device_by_identifier(
                        identifier, entry.entry_id
                    )) is not None
                )
            (disabled if is_disabled else enabled).extend(sources)
        runtime.coordinator.set_enabled_entity_reads(disabled, enabled)

    @callback
    def registry_updated(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        nonlocal pending
        if pending is None and (row := registry.async_get(event.data["entity_id"])) and (
            row.config_entry_id == entry.entry_id and row.platform == DOMAIN
        ):
            pending = hass.loop.call_soon(update_reads)

    @callback
    def changes_enabled_state(data: er.EventEntityRegistryUpdatedData) -> bool:
        return data["action"] == "create" or (
            data["action"] == "update" and "disabled_by" in data["changes"]
        )

    unsubscribe = hass.bus.async_listen(
        er.EVENT_ENTITY_REGISTRY_UPDATED,
        registry_updated,
        event_filter=changes_enabled_state,
    )

    @callback
    def stop_tracking() -> None:
        unsubscribe()
        if pending is not None:
            pending.cancel()

    entry.async_on_unload(stop_tracking)
    update_reads()


@callback
def async_migrate_registry_entries(
    hass: HomeAssistant, entry: GrentonConfigEntry, subentry_ids: dict[str, str]
) -> tuple[str, ...]:
    """Move existing rows before platforms attach entities to their subentries."""
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    device_moves: dict[str, str] = {}
    entity_groups: dict[tuple[str, str], str] = {}
    clu_merges: dict[str, str] = {}
    for group, entity in grouped_entities(entry.runtime_data):
        subentry_id = subentry_ids[group]
        if entity.unique_id is not None and (domain := entity_domain(entity)) is not None:
            entity_groups[domain, entity.unique_id] = subentry_id
        if not (info := entity.device_info) or not isinstance(info.identifiers, set):
            continue
        for identifier in info.identifiers:
            device = devices.async_get_device_by_identifier(identifier, entry.entry_id)
            if isinstance(entity, GrentonCluEntity) and isinstance(info, dr.DeviceInfo) and (
                duplicate := devices.async_get_device_by_identifier(
                    (DOMAIN, f"clu_{entity.clu.id}_variables"), entry.entry_id
                )
            ) is not None:
                if device is None:
                    device = devices.async_get_or_create_from_info(
                        config_entry_id=entry.entry_id,
                        config_subentry_id=subentry_id,
                        device_info=info,
                    )
                if duplicate.id != device.id:
                    clu_merges[duplicate.id] = device.id
            if device and device.config_subentry_id != subentry_id:
                device_moves[device.id] = subentry_id

    # Home Assistant removes entities left behind when their device changes subentry.
    for registered in er.async_entries_for_config_entry(entities, entry.entry_id):
        if registered.device_id and (target_id := clu_merges.get(registered.device_id)):
            disabled_by = registered.disabled_by
            if disabled_by == er.RegistryEntryDisabler.DEVICE:
                # Preserve the disabled variable after its old device is removed.
                disabled_by = er.RegistryEntryDisabler.USER
            entities.async_update_entity(
                registered.entity_id,
                config_subentry_id=subentry_ids[PHYSICAL],
                device_id=target_id,
                disabled_by=disabled_by,
            )
            continue

        target_subentry_id = (
            entity_groups.get((registered.domain, registered.unique_id))
            if registered.platform == DOMAIN else None
        )
        if target_subentry_id is None and registered.device_id is not None:
            target_subentry_id = device_moves.get(registered.device_id)
        if target_subentry_id is not None and target_subentry_id != registered.config_subentry_id:
            entities.async_update_entity(
                registered.entity_id, config_subentry_id=target_subentry_id
            )

    for device_id, subentry_id in device_moves.items():
        devices.async_update_device(device_id, new_config_subentry_id=subentry_id)
    return tuple(clu_merges)


@callback
def async_cleanup_orphans(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    devices: list[BaseGrentonDevice],
    clu_entities: list[Entity],
    physical_entities: list[Entity] | None = None,
) -> None:
    """Remove entity/device registry entries that no longer back a widget or CLU.

    Widget and CLU IDs provide stable registry identities. After a reconfigure
    that drops either, the old rows would otherwise linger as `unavailable`.
    """
    entities = [
        *(entity for device in devices for entity in device.entities),
        *clu_entities,
        *(physical_entities or ()),
    ]
    valid_entity_keys = {(entity_domain(entity), entity.unique_id) for entity in entities}
    valid_entity_uids = {uid for _, uid in valid_entity_keys}
    valid_device_identifiers = {(DOMAIN, device.id) for device in devices}
    for entity in entities:
        if (info := entity.device_info) and isinstance(info.identifiers, set):
            valid_device_identifiers.update(info.identifiers)

    entity_reg = er.async_get(hass)
    for entry in er.async_entries_for_config_entry(entity_reg, config_entry.entry_id):
        if entry.platform != DOMAIN:
            continue
        if entry.unique_id not in valid_entity_uids and physical_entities is not None and (
            entry.unique_id.startswith(MODULE_ID_PREFIX)
            or (entry.unique_id.startswith("clu_") and "_native_" in entry.unique_id)
        ):
            # Keep registry settings if a descriptor is temporarily unavailable.
            continue
        if (entry.domain, entry.unique_id) not in valid_entity_keys:
            _LOGGER.debug("Removing orphaned entity %s (uid=%s)", entry.entity_id, entry.unique_id)
            entity_reg.async_remove(entry.entity_id)

    device_reg = dr.async_get(hass)
    registered_devices = dr.async_entries_for_config_entry(device_reg, config_entry.entry_id)
    valid_device_ids = {
        device.id for device in registered_devices
        if device.identifiers & valid_device_identifiers
    }
    for device in registered_devices:
        if not any(domain == DOMAIN for domain, _ in device.identifiers):
            continue
        if device.via_device_id in valid_device_ids and any(
            domain == DOMAIN and identifier.startswith(MODULE_ID_PREFIX)
            for domain, identifier in device.identifiers
        ):
            continue
        if not any(identifier in valid_device_identifiers for identifier in device.identifiers):
            _LOGGER.debug("Removing orphaned device %s", device.id)
            if getattr(device, "config_entry_id", None) == config_entry.entry_id:
                # Current HA devices belong to one config entry.
                device_reg.async_remove_device(device.id)
            else:
                # Older HA versions can share a device across config entries.
                device_reg.async_update_device(device.id, remove_config_entry_id=config_entry.entry_id)
        elif (device.configuration_url or "").startswith(
            "homeassistant://grenton-configure/"
        ):
            # Clear links saved by earlier versions without changing device identity.
            device_reg.async_update_device(device.id, configuration_url=None)


@callback
def async_register_native_modules(
    hass: HomeAssistant, entry_id: str, subentry_id: str, clus: list[GrentonClu],
    modules: dict[str, NativeModule],
) -> None:
    registry = dr.async_get(hass)
    parents = {module.inventory["clu_id"] for module in modules.values()}
    parent_ids = {}
    for clu in clus:
        if clu.id in parents:
            parent_ids[clu.id] = registry.async_get_or_create_from_info(
                config_entry_id=entry_id, config_subentry_id=subentry_id, device_info=clu_device_info(clu),
            ).id
    for module in modules.values():
        info = module.device_info()
        info.via_device_id = parent_ids[module.inventory["clu_id"]]
        device = registry.async_get_or_create_from_info(
            config_entry_id=entry_id, config_subentry_id=subentry_id, device_info=info,
        )
        if module.enabled and module.present:
            if device.disabled_by == dr.DeviceEntryDisabler.INTEGRATION:
                registry.async_update_device(device.id, disabled_by=None)
        elif device.disabled_by is None:
            registry.async_update_device(device.id, disabled_by=dr.DeviceEntryDisabler.INTEGRATION)


@callback
def async_cleanup_native_registry(
    hass: HomeAssistant, entry_id: str, subentry_id: str, modules: Collection[str],
    duplicate_clus: Collection[str] = (),
) -> None:
    """Remove obsolete rows after a successful platform load."""
    registry = dr.async_get(hass)
    for device_id in duplicate_clus:
        registry.async_remove_device(device_id)
    entities = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entities, entry_id):
        if (entity.platform == DOMAIN and entity.unique_id.startswith(MODULE_ID_PREFIX)
            and entity.unique_id.endswith("_inventory")):
            entities.async_remove(entity.entity_id)
    for device in dr.async_entries_for_config_entry(registry, entry_id):
        if (
            device.config_subentry_id == subentry_id
            and device.model in ("TF-BUS", "Z-WAVE")
            and any(
                domain == DOMAIN and identifier.startswith(MODULE_ID_PREFIX) and identifier not in modules
                for domain, identifier in device.identifiers
            )
        ):
            if not er.async_entries_for_device(entities, device.id, include_disabled_entities=True):
                registry.async_remove_device(device.id)
            elif device.disabled_by is None:
                registry.async_update_device(device.id, disabled_by=dr.DeviceEntryDisabler.INTEGRATION)


@callback
def async_remove_native_modules(
    hass: HomeAssistant, entry_id: str, subentry_id: str, module_ids: Collection[str],
) -> None:
    registry = dr.async_get(hass)
    for identifier in module_ids:
        if identifier.startswith(MODULE_ID_PREFIX) and (
            device := registry.async_get_device_by_identifier((DOMAIN, identifier), entry_id)
        ) is not None and device.config_subentry_id == subentry_id:
            registry.async_remove_device(device.id)
