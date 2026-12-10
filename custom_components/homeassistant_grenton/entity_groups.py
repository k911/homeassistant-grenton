from asyncio import Handle
from collections.abc import Collection, Iterator
from types import MappingProxyType

from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.translation import async_get_translations

from .const import DOMAIN
from .domain.entities.base import GrentonStateEntity
from .domain.entities.clu_variables import CluVariableConfiguration
from .domain.state_object import GrentonStateObject
from .integration_config import GrentonConfigEntry, RuntimeData

WIDGETS = "widgets"
PHYSICAL = "physical_devices"
GROUP_TITLES = {WIDGETS: "Widgets and virtual objects", PHYSICAL: "Physical devices"}


def _grouped_entities(runtime: RuntimeData) -> Iterator[tuple[str, Entity]]:
    for device in runtime.devices:
        for entity in device.entities:
            yield WIDGETS, entity
    for entity in runtime.clu_entities:
        group = WIDGETS if isinstance(entity, CluVariableConfiguration) else PHYSICAL
        yield group, entity
    for entity in runtime.physical_entities:
        yield PHYSICAL, entity


@callback
def async_track_entity_reads(
    hass: HomeAssistant,
    entry: GrentonConfigEntry,
    required_sources: Collection[GrentonStateObject],
) -> None:
    """Apply registry settings before the first CLU read and after user changes."""
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    consumers = [
        (entity, sources)
        for _, entity in _grouped_entities(entry.runtime_data)
        if isinstance(entity, GrentonStateEntity) and (sources := entity.read_sources)
    ]
    pending: Handle | None = None

    @callback
    def update_reads() -> None:
        nonlocal pending
        pending = None
        by_uid = {
            row.unique_id: row
            for row in er.async_entries_for_config_entry(registry, entry.entry_id)
        }
        enabled = list(required_sources)
        disabled: list[GrentonStateObject] = []
        for entity, sources in consumers:
            row = by_uid.get(entity.unique_id or "")
            if row is not None:
                is_disabled = row.disabled_by is not None
            else:
                is_disabled = (
                    entry.pref_disable_new_entities or not entity.entity_registry_enabled_default
                )
            if not is_disabled and (info := entity.device_info):
                is_disabled = any(
                    device.disabled_by is not None
                    for identifier in info.identifiers
                    if (device := devices.async_get_device_by_identifier(
                        identifier, entry.entry_id
                    )) is not None
                )
            (disabled if is_disabled else enabled).extend(sources)
        entry.runtime_data.coordinator.set_enabled_entity_reads(disabled, enabled)

    @callback
    def registry_updated(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        nonlocal pending
        if pending is None and (row := registry.async_get(event.data["entity_id"])) and (
            row.config_entry_id == entry.entry_id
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
def async_add_platform_entities(
    entry: GrentonConfigEntry,
    add_entities: AddConfigEntryEntitiesCallback,
    entity_type: type[Entity],
) -> None:
    subentry_ids = {
        subentry.subentry_type: subentry.subentry_id
        for subentry in entry.subentries.values()
    }
    groups: dict[str | None, list[Entity]] = {}
    for group, entity in _grouped_entities(entry.runtime_data):
        if isinstance(entity, entity_type):
            groups.setdefault(subentry_ids.get(group), []).append(entity)
    for subentry_id, entities in groups.items():
        if subentry_id is None:
            add_entities(entities)
        else:
            add_entities(entities, config_subentry_id=subentry_id)


async def async_prepare_entity_groups(
    hass: HomeAssistant, entry: GrentonConfigEntry
) -> str:
    subentry_ids = {
        subentry.subentry_type: subentry.subentry_id
        for subentry in entry.subentries.values()
    }
    if GROUP_TITLES.keys() - subentry_ids.keys():
        translations = await async_get_translations(
            hass, hass.config.language, "config_subentries", {DOMAIN}
        )
        for group, default_title in GROUP_TITLES.items():
            if group in subentry_ids:
                continue
            subentry = ConfigSubentry(
                data=MappingProxyType({}),
                subentry_type=group,
                title=translations.get(
                    f"component.{DOMAIN}.config_subentries.{group}.title", default_title
                ),
                unique_id=group,
            )
            hass.config_entries.async_add_subentry(entry, subentry)
            subentry_ids[group] = subentry.subentry_id

    _move_registry_entries(hass, entry, subentry_ids)
    return subentry_ids[PHYSICAL]


@callback
def _move_registry_entries(
    hass: HomeAssistant, entry: GrentonConfigEntry, subentry_ids: dict[str, str]
) -> None:
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    device_moves: dict[str, str] = {}
    entity_groups: dict[str, tuple[str, Entity]] = {}
    for group, entity in _grouped_entities(entry.runtime_data):
        subentry_id = subentry_ids[group]
        if entity.unique_id is not None:
            entity_groups[entity.unique_id] = (subentry_id, entity)
        if not (info := entity.device_info):
            continue
        for identifier in info.identifiers:
            device = devices.async_get_device_by_identifier(identifier, entry.entry_id)
            if device and device.config_subentry_id != subentry_id:
                device_moves[device.id] = subentry_id

    # Home Assistant removes entities left behind when their device changes subentry.
    for registered in er.async_entries_for_config_entry(entities, entry.entry_id):
        planned = entity_groups.get(registered.unique_id)
        if planned is None:
            if registered.device_id is not None and registered.device_id in device_moves:
                entities.async_update_entity(
                    registered.entity_id,
                    config_subentry_id=device_moves[registered.device_id],
                )
            continue

        subentry_id, entity = planned
        if subentry_id == registered.config_subentry_id:
            continue
        if isinstance(entity, CluVariableConfiguration):
            info = entity.device_info
            assert isinstance(info, dr.DeviceInfo)
            identifier = next(iter(info.identifiers))
            target = devices.async_get_device_by_identifier(identifier, entry.entry_id)
            if target is None:
                source = (
                    devices.async_get(registered.device_id) if registered.device_id else None
                )
                target = devices.async_get_or_create_from_info(
                    config_entry_id=entry.entry_id,
                    config_subentry_id=subentry_id,
                    device_info=info,
                )
                if source and (source.area_id is not None or source.disabled_by is not None):
                    devices.async_update_device(
                        target.id, area_id=source.area_id, disabled_by=source.disabled_by
                    )
            entities.async_update_entity(
                registered.entity_id,
                config_subentry_id=subentry_id,
                device_id=target.id,
            )
        else:
            entities.async_update_entity(
                registered.entity_id, config_subentry_id=subentry_id
            )

    for device_id, subentry_id in device_moves.items():
        devices.async_update_device(device_id, new_config_subentry_id=subentry_id)
