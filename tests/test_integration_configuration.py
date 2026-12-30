"""Native integration configuration and migration of removed device links."""

import asyncio
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from probatio import Invalid, to_field_list
from test_clu_scripts import make_clu, make_entry, make_hass
from test_on_off_configuration import coordinator, widget

from custom_components.homeassistant_grenton import async_setup_entry
from custom_components.homeassistant_grenton.entity_registry import async_cleanup_orphans
from custom_components.homeassistant_grenton.entities.clu.clu import GrentonCluEntity
from custom_components.homeassistant_grenton.entities.clu.clu_variables import GrentonCluVariableSwitch
from custom_components.homeassistant_grenton.mappers.device_mapper import DeviceMapper
from test_scene_configuration import assert_widget_settings_saved, make_widget_flow
from custom_components.homeassistant_grenton.widget_flow import GrentonWidgetsFlow
from custom_components.homeassistant_grenton.discovery.variables import CONF_CLU_VARIABLE_INVENTORY


def fields(result):
    return {
        field["name"]: field
        for field in to_field_list(
            result["data_schema"], custom_serializer=cv.custom_serializer
        )
    }


def test_widget_flow_lists_all_widgets_and_preserves_sibling_configuration():
    async def run():
        coord = coordinator({"entities": {"other_0": {"entity_type": "light"}}})
        first = DeviceMapper.to_domain(widget(double=True), coord)
        other_dto = widget()
        other_dto.id = "other"
        second = DeviceMapper.to_domain(other_dto, coord)
        for device in (first, second):
            for entity in device.entities:
                entity.entity_id = "switch." + entity.unique_id
        variable = GrentonCluVariableSwitch(
            coord, make_clu("clu1"), "status",
            {"label": "Status", "variable_name": "Status", "grenton_type": "BOOLEAN"},
        )
        variable.entity_id = "switch.clu_status"
        coord.config_entry.runtime_data = SimpleNamespace(
            devices=[first, second], clu_entities=[variable],
        )
        with patch.object(
            GrentonWidgetsFlow,
            "config_entry",
            new_callable=PropertyMock,
            return_value=coord.config_entry,
        ):
            global_flow = make_widget_flow(coord.config_entry)
            result = await global_flow.async_step_entity_list()
            # HA cannot infer an initial value for integration-defined selectors.
            # The suggested empty string avoids that inference without choosing
            # a real entity or accepting an unselected form submission.
            assert fields(result)["entity"]["description"]["suggested_value"] == ""
            with pytest.raises(Invalid):
                result["data_schema"]({"entity": ""})
            assert (
                fields(result)["entity"]["selector"]["grenton_entity"]["include_entities"]
                == sorted(
                    entity.entity_id for device in (first, second) for entity in device.entities
                )
            )
            flow = make_widget_flow(coord.config_entry)
            result = await flow.async_step_entity_list({"entity": variable.entity_id})
            assert result["reason"] == "entity_not_found"
            # A valid selection keeps the existing three ON_OFF forms.
            result = await flow.async_step_entity_list({"entity": "switch.office_1"})
            assert result["step_id"] == "configure_on_off_state"
            result = await flow.async_step_configure_on_off_state(
                {"entity_type": "switch", "state": first.entities[1]._config["state"]}
            )
            on_draft = fields(result)["action_on"]["description"]["suggested_value"]
            result = await flow.async_step_configure_on_off_on_action(
                {"action_on": on_draft}
            )
            off_draft = fields(result)["action_off"]["description"]["suggested_value"]
            result = await flow.async_step_configure_on_off_off_action(
                {"action_off": off_draft}
            )
            assert_widget_settings_saved(result)
            assert set(coord.config_entry.options["entities"]) == {"other_0", "office_1"}
            assert coord.config_entry.options["entities"]["other_0"] == {
                "entity_type": "light"
            }

    asyncio.run(run())


def test_setup_discovers_variables_without_attaching_configuration_links(tmp_path):
    async def run():
        hass = HomeAssistant(str(tmp_path))
        interface = {
            "id": "interface1",
            "version": 1,
            "name": "Home",
            "icon": "home",
            "theme": "GRENTON",
            "encryption": {"key": "00" * 16, "iv": "00" * 16},
            "clus": [
                {
                    "id": "clu1",
                    "serialNumber": "serial-clu1",
                    "name": "Main CLU",
                    "ip": "192.0.2.1",
                    "port": 1234,
                    "connectionType": "LOCAL_ONLY",
                }
            ],
            "pages": [],
            "pushNotifications": [],
        }
        entry = make_entry(interface=interface)
        coord = coordinator()
        coord.config_entry = entry
        coord.async_setup = AsyncMock()
        coord.async_shutdown = AsyncMock()
        coord.clus = []
        coord._apis = {}
        device = DeviceMapper.to_domain(widget(double=True), coord)
        def update_entry(current, *, data):
            object.__setattr__(current, "data", MappingProxyType(data))

        hass.config_entries = SimpleNamespace(
            async_forward_entry_setups=AsyncMock(), async_unload_platforms=AsyncMock(),
            async_update_entry=Mock(side_effect=update_entry),
        )
        with (
            patch(
                "custom_components.homeassistant_grenton.runtime.GrentonCoordinator",
                return_value=coord,
            ),
            patch(
                "custom_components.homeassistant_grenton.runtime.DeviceMapper.from_mobile_interface",
                return_value=[device],
            ),
            patch("custom_components.homeassistant_grenton.async_cleanup_orphans"),
            patch("custom_components.homeassistant_grenton.async_prepare_entity_groups", AsyncMock(return_value={"physical_devices": "physical"})),
            patch("custom_components.homeassistant_grenton.async_migrate_registry_entries", return_value=()),
            patch("custom_components.homeassistant_grenton.async_cleanup_native_registry"),
            patch("custom_components.homeassistant_grenton.async_register_native_modules"),
            patch("custom_components.homeassistant_grenton.async_track_entity_reads"),
            patch(
                "custom_components.homeassistant_grenton.discovery.variables.download_file",
                AsyncMock(return_value=b'_type = {}\n_type["Enabled"] = "boolean"\n'),
            ) as download,
        ):
            await async_setup_entry(hass, entry)
        download.assert_awaited_once()
        assert entry.data[CONF_CLU_VARIABLE_INVENTORY]["clu1"]["variables"] == {"Enabled": "boolean"}
        variable = next(entity for entity in entry.runtime_data.clu_entities if isinstance(entity, GrentonCluVariableSwitch))
        assert variable.device_info == entry.runtime_data.clu_entities[0].device_info
        for entity in [*device.entities, *entry.runtime_data.clu_entities]:
            assert "configuration_url" not in entity.device_info

    asyncio.run(run())


@pytest.mark.parametrize(
    "configuration_url",
    [
        "homeassistant://grenton-configure/interface1/office",
        "https://example.com/device",
        None,
    ],
)
def test_reload_clears_legacy_widget_and_clu_links_without_changing_registry_data(
    tmp_path, configuration_url
):
    async def run():
        entry = make_entry()
        other_entry = make_entry("other_integration")
        hass = await make_hass(tmp_path, [entry, other_entry])
        await ar.async_load(hass, load_empty=True)
        area = ar.async_get(hass).async_create("Office")
        coord = coordinator()
        coord.config_entry = entry
        device = DeviceMapper.to_domain(widget(double=True), coord)
        controller = GrentonCluEntity(coord, make_clu("clu1"))
        registry = dr.async_get(hass)
        entities = er.async_get(hass)
        registered = []
        entity_ids = []
        for identifier, group in [
            (device.id, device.entities),
            (controller.unique_id, [controller]),
        ]:
            row = registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={("grenton", identifier)},
                name=identifier,
                configuration_url=configuration_url,
            )
            registry.async_update_device(
                row.id, name_by_user="My device", area_id=area.id
            )
            registered.append(row.id)
            for entity in group:
                entity_ids.append(
                    entities.async_get_or_create(
                        "sensor" if entity is controller else "switch",
                        "grenton",
                        entity.unique_id,
                        config_entry=entry,
                        device_id=row.id,
                    ).entity_id
                )
        unrelated = registry.async_get_or_create(
            config_entry_id=other_entry.entry_id,
            identifiers={("grenton", "other")},
            configuration_url="homeassistant://grenton-configure/other/other",
        )
        async_cleanup_orphans(hass, entry, [device], [controller])
        expected = (
            None
            if (configuration_url or "").startswith(
                "homeassistant://grenton-configure/"
            )
            else configuration_url
        )
        for device_id in registered:
            row = registry.async_get(device_id)
            assert row.configuration_url == expected
            assert row.name_by_user == "My device"
            assert row.area_id == area.id
        assert all(
            entities.async_get(entity_id) is not None for entity_id in entity_ids
        )
        assert (
            registry.async_get(unrelated.id).configuration_url
            == unrelated.configuration_url
        )
        # Reloading again is harmless.
        async_cleanup_orphans(hass, entry, [device], [controller])
        assert all(
            registry.async_get(device_id) is not None for device_id in registered
        )

    asyncio.run(run())
