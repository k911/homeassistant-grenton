import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntries
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from test_clu_scripts import make_entry, make_hass
from test_clu_state import coordinator, make_clu, register_platforms
from test_on_off_configuration import widget
from test_value_v2_configuration import double_widget, widget as value_widget

from custom_components.homeassistant_grenton.entities.clu.clu_state import clu_entities
from custom_components.homeassistant_grenton.entity_groups import PHYSICAL, async_prepare_entity_groups
from custom_components.homeassistant_grenton.entity_registry import (
    async_cleanup_native_registry,
    async_cleanup_orphans,
    async_migrate_registry_entries,
    async_register_native_modules,
    async_track_entity_reads,
)
from custom_components.homeassistant_grenton.integration_config import RuntimeData
from custom_components.homeassistant_grenton.mappers.device_mapper import DeviceMapper
from custom_components.homeassistant_grenton.discovery.physical import module_identifier


@pytest.mark.parametrize("slow", [False, True])
def test_disabled_double_value_reads_follow_entity_and_device_registry(tmp_path, slow):
    async def run():
        entry = make_entry()
        hass = await make_hass(tmp_path, [entry])
        coord = coordinator(hass, entry, [make_clu("clu2", prefix="521" if slow else "221")])
        double = DeviceMapper.to_domain(double_widget(), coord)
        value = value_widget()
        payload = value.model_dump()
        payload["id"] = "garage_copy"
        payload["object"]["value"]["index"] = "4"
        shared = DeviceMapper.to_domain(type(value).model_validate(payload), coord)
        entry.runtime_data = RuntimeData(coord, [double, shared])

        registry = er.async_get(hass)
        devices = dr.async_get(hass)
        owners = [
            devices.async_get_or_create_from_info(config_entry_id=entry.entry_id, device_info=device.device_info)
            for device in (double, shared)
        ]
        left, right, shared_row = [
            registry.async_get_or_create(
                "sensor", "grenton", entity.unique_id, config_entry=entry,
                device_id=owner.id, suggested_object_id=entity.unique_id,
            )
            for device, owner in zip((double, shared), owners)
            for entity in device.entities
        ]
        registry.async_update_entity(left.entity_id, disabled_by=er.RegistryEntryDisabler.USER)
        async_track_entity_reads(hass, entry, ())
        api = coord._apis["clu2"]
        api.connect = AsyncMock(return_value=True)
        api.ping = AsyncMock(return_value=True)
        api.poll_component_states = AsyncMock(side_effect=lambda keys: [22] * len(keys))
        subscriptions_retired = asyncio.Event()

        def register(keys, **_):
            if not keys:
                subscriptions_retired.set()
            return [22] * len(keys)

        api.register_component_states = AsyncMock(side_effect=register)
        read = api.poll_component_states if slow else api.register_component_states

        await coord.async_setup()
        assert [[key.name for key in call.args[0]] for call in read.await_args_list] == [["4"]]
        devices.async_update_device(owners[0].id, disabled_by=dr.DeviceEntryDisabler.USER)
        await hass.async_block_till_done()
        assert registry.async_get(right.entity_id).disabled_by == er.RegistryEntryDisabler.DEVICE
        assert await coord.async_refresh_clu_state("clu2")
        assert [key.name for key in read.await_args.args[0]] == ["4"]

        read.reset_mock()
        registry.async_update_entity(shared_row.entity_id, disabled_by=er.RegistryEntryDisabler.USER)
        await hass.async_block_till_done()
        if not slow:
            await asyncio.wait_for(subscriptions_retired.wait(), timeout=1)
        assert await coord.async_refresh_clu_state("clu2")
        if slow:
            read.assert_not_awaited()
        else:
            assert read.await_count
            assert all(call.args[0] == [] for call in read.await_args_list)

        devices.async_update_device(owners[0].id, disabled_by=None)
        await hass.async_block_till_done()
        assert await coord.async_refresh_clu_state("clu2")
        assert [key.name for key in read.await_args.args[0]] == ["4"]

        await entry._async_process_on_unload(hass)
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


@pytest.mark.parametrize("current_disabled", [False, True])
def test_read_tracking_uses_current_domain_for_reconfigured_widget(tmp_path, current_disabled):
    async def run():
        entry = make_entry()
        hass = await make_hass(tmp_path, [entry])
        coord = coordinator(hass, entry, [make_clu("clu1")])
        dto = widget()
        dto.components[0].label = "Office Light"
        device = DeviceMapper.to_domain(dto, coord)
        entity = device.entities[0]
        entry.runtime_data = RuntimeData(coord, [device])

        registry = er.async_get(hass)
        disabled = er.RegistryEntryDisabler.USER
        registry.async_get_or_create(
            "light", "grenton", entity.unique_id, config_entry=entry,
            disabled_by=disabled if current_disabled else None,
        )
        stale = registry.async_get_or_create(
            "switch", "grenton", entity.unique_id, config_entry=entry,
            disabled_by=None if current_disabled else disabled,
        )
        unrelated = registry.async_get_or_create(
            "light", "other_integration", entity.unique_id, config_entry=entry,
            disabled_by=None if current_disabled else disabled,
        )
        with patch.object(coord, "set_enabled_entity_reads") as set_reads:
            async_track_entity_reads(hass, entry, ())
            args = (entity.read_sources, []) if current_disabled else ([], entity.read_sources)
            set_reads.assert_called_once_with(*args)
            async_cleanup_orphans(hass, entry, [device], [])
            assert registry.async_get(stale.entity_id) is None
            assert registry.async_get(unrelated.entity_id) is not None

        await entry._async_process_on_unload(hass)
        await hass.async_stop()

    asyncio.run(run())


@pytest.mark.parametrize("language, widgets_title, physical_title", [
    ("en", "Widgets and virtual objects", "Physical devices"),
    ("pl", "Widżety i wirtualne obiekty", "Urządzenia fizyczne"),
])
def test_group_setup_preserves_legacy_registry_and_cleans_unselected_placeholders(
    tmp_path, language, widgets_title, physical_title
):
    async def run():
        entry = make_entry()
        hass = await make_hass(tmp_path, [])
        hass.config.language = language
        await ar.async_load(hass, load_empty=True)
        hass.config_entries = ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        with patch.object(hass.config_entries, "async_setup", new_callable=AsyncMock):
            await hass.config_entries.async_add(entry)
        hass.config_entries.async_update_entry(entry, options={"clu_variables": {
            "clu1": {"enabled": {
                "variable_name": "Enabled", "label": "Enabled", "grenton_type": "BOOLEAN",
            }},
        }})
        clu = make_clu("clu1")
        coord = coordinator(hass, entry, [clu])
        device = DeviceMapper.to_domain(widget(), coord)
        built_ins = clu_entities(coord, clu)
        controller, variable = built_ins[0], built_ins[-1]
        entry.runtime_data = RuntimeData(coord, [device], built_ins)

        devices = dr.async_get(hass)
        entities = er.async_get(hass)
        old_clu = devices.async_get_or_create_from_info(
            config_entry_id=entry.entry_id, device_info=controller.device_info,
        )
        mac = (dr.CONNECTION_NETWORK_MAC, "00:11:22:33:44:55")
        area = ar.async_get(hass).async_create("Utility room")
        devices.async_update_device(
            old_clu.id, area_id=area.id, model=clu.device_type, new_connections={mac}
        )
        legacy_variables = devices.async_get_or_create_from_info(
            config_entry_id=entry.entry_id,
            device_info=dr.DeviceInfo(identifiers={("grenton", f"clu_{clu.id}_variables")}, name=clu.name),
        )
        devices.async_update_device(legacy_variables.id, disabled_by=dr.DeviceEntryDisabler.USER)
        old_widget = devices.async_get_or_create_from_info(
            config_entry_id=entry.entry_id, device_info=device.device_info,
        )
        old_rows = [
            entities.async_get_or_create(
                domain, "grenton", entity.unique_id, config_entry=entry,
                device_id=owner.id, suggested_object_id=name,
            )
            for domain, entity, owner, name in (
                ("sensor", controller, old_clu, "custom_controller"),
                ("switch", variable, legacy_variables, "custom_enabled"),
                ("switch", device.entities[0], old_widget, "custom_widget"),
            )
        ]
        entities.async_update_entity(old_rows[1].entity_id, name="My variable")

        integration = SimpleNamespace(
            file_path=Path(__file__).parents[1] / "custom_components/homeassistant_grenton",
            has_translations=True,
            name="Grenton",
        )
        with patch(
            "homeassistant.helpers.translation.async_get_integrations",
            AsyncMock(return_value={"grenton": integration}),
        ) as load_labels:
            subentry_ids = await async_prepare_entity_groups(hass, entry)
            assert await async_prepare_entity_groups(hass, entry) == subentry_ids
            load_labels.assert_awaited_once()
        physical_id = subentry_ids[PHYSICAL]
        duplicate_clus = async_migrate_registry_entries(hass, entry, subentry_ids)
        async_cleanup_native_registry(hass, entry.entry_id, physical_id, {}, duplicate_clus)
        assert len(entry.subentries) == 2
        groups = {sub.subentry_type: sub for sub in entry.subentries.values()}
        assert {key: sub.title for key, sub in groups.items()} == {
            "widgets": widgets_title, "physical_devices": physical_title,
        }

        platforms = await register_platforms(hass, entry)
        await hass.async_block_till_done()
        rows = [entities.async_get(old.entity_id) for old in old_rows]
        assert [row.id for row in rows] == [old.id for old in old_rows]
        assert rows[0].device_id == old_clu.id and rows[0].config_subentry_id == physical_id
        assert rows[1].device_id == old_clu.id and rows[1].config_subentry_id == physical_id
        assert rows[1].name == "My variable" and rows[1].disabled_by == er.RegistryEntryDisabler.USER
        assert rows[2].device_id == old_widget.id and rows[2].config_subentry_id == groups["widgets"].subentry_id
        assert devices.async_get(old_clu.id).area_id == area.id
        assert devices.async_get(old_clu.id).connections == {mac}
        assert devices.async_get(old_clu.id).disabled_by is None
        assert devices.async_get(legacy_variables.id) is None
        assert devices.async_get(old_widget.id).model == "ON_OFF"

        legacy = [
            devices.async_get_or_create_from_info(
                config_entry_id=entry.entry_id, config_subentry_id=physical_id,
                device_info=dr.DeviceInfo(
                    identifiers={("grenton", module_identifier(clu.id, "TF-BUS", serial))},
                    via_device_id=old_clu.id, model="TF-BUS", name=f"TF-BUS {serial}",
                    serial_number=serial,
                ),
            )
            for serial in ("261000002", "261000003", "261000004")
        ]
        devices.async_update_device(legacy[1].id, area_id=area.id)
        devices.async_update_device(legacy[2].id, model_id="ANALOG_DIN")
        disabled = entities.async_get_or_create(
            "sensor", "grenton", f'{module_identifier(clu.id, "TF-BUS", "261000003")}_3_0_0',
            config_entry=entry, config_subentry_id=physical_id, device_id=legacy[1].id,
            disabled_by=er.RegistryEntryDisabler.USER,
        )
        inventory_rows = [
            entities.async_get_or_create(
                "sensor", "grenton", f"{module_identifier(clu.id, 'TF-BUS', stale.serial_number)}_inventory",
                config_entry=entry, config_subentry_id=physical_id, device_id=stale.id,
            )
            for stale in legacy[1:]
        ]
        async_register_native_modules(hass, entry.entry_id, physical_id, [clu], {})
        async_register_native_modules(hass, entry.entry_id, physical_id, [clu], {})
        async_cleanup_native_registry(hass, entry.entry_id, physical_id, {})
        async_cleanup_orphans(hass, entry, [device], built_ins, [])
        hardware = [dev for dev in dr.async_entries_for_config_entry(devices, entry.entry_id)
                    if dev.config_subentry_id == physical_id]
        assert sorted(dev.model for dev in hardware) == ["CLU", "TF-BUS"]
        assert devices.async_get(legacy[0].id) is None
        assert devices.async_get(legacy[2].id) is None
        assert all(entities.async_get(row.entity_id) is None for row in inventory_rows)
        assert entities.async_get(disabled.entity_id).disabled_by == er.RegistryEntryDisabler.USER
        preserved = devices.async_get(legacy[1].id)
        assert preserved.via_device_id == old_clu.id and preserved.area_id == area.id
        assert preserved.disabled_by == dr.DeviceEntryDisabler.INTEGRATION
        for platform in reversed(platforms):
            await platform.async_reset()
        await hass.async_stop()

    asyncio.run(run())
