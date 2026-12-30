import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

import pytest
from grenton_cli._protocol.domain.clu import GrentonClu
from grenton_cli.commands import create_parser
from grenton_cli.commands.discover import _discover
from grenton_cli.object_discovery import (
    MAX_FILE_BYTES,
    discover_clu,
    discover_object,
    discover_variables,
    find_object,
)

SOURCE = b'''mm_330010841 = OBJECT:new(2, 0x13ab90d9, 0x1e, "13ab90d9") -- 330010841 02 02
 DOU6424 = OBJECT:new(4, mm_330010841, 4, "DOU6424")
-- NAME_IO L_F2_LAZIENKA_KINKIET_IO4_O5=DOU6424
 DIN2478 = OBJECT:new(3, mm_330010841, 4, "DIN2478")
-- NAME_IO BATHROOM_BUTTON=DIN2478
 DOU7000 = OBJECT:new(4, mm_330010842, 4, "DOU7000")
'''
INVENTORY = {
    "sn": 221000001,
    "tfbusDevices": [{
        "sn": 330010841, "hwType": 30, "hwVer": 1,
        "fwType": 2, "fwApiVer": 2, "fwVer": "2.0.2", "status": "OK",
    }],
    "zwaveDevices": [],
}
CATALOG = '''<module name="IO_MODULE_DIN_8" typeId="1e">
  <!--hwType=0x1e(30), hwVer=0x1(1), fwType=0x2(2), fwApiVer=0x2(2)-->
  <firmware typeId="02" version="02">
    <object class="4" count="8" name="DOUT" type="out">
      <interface>
        <features><feature index="0" name="Value" unit="bool" type="num" get="true" set="true"/></features>
        <methods>
          <method call="set" index="0" name="SetValue" return="void">
            <param name="Value" type="num" unit="bool"/>
          </method>
          <method call="execute" index="0" name="Switch" return="void">
            <param name="Time" type="num" unit="ms" optional="true"/>
          </method>
        </methods>
      </interface>
    </object>
    <object class="3" count="8" name="DIN" type="in">
      <interface>
        <features><feature index="1" name="Inertion" unit="ms" get="true" set="true"/></features>
        <methods><method call="set" index="1" name="SetInertion" return="void"/></methods>
      </interface>
    </object>
  </firmware>
</module>'''


@pytest.mark.parametrize(
    "flags, has_cache, update_fails, expected, checks_updates",
    [
        ([], True, False, None, False),
        (["--update-catalog"], True, False, None, True),
        (["--catalog"], True, False, "cached", False),
        (["--catalog"], False, False, "downloaded", True),
        (["--catalog"], False, True, None, True),
        (["--catalog", "--update-catalog"], True, False, "downloaded", True),
        (["--catalog", "--update-catalog"], True, True, "cached", True),
        (["--catalog", "manual"], False, False, "manual", False),
        (["--catalog", "manual", "--update-catalog"], True, False, "manual", True),
    ],
)
def test_catalog_selection_for_discovery(tmp_path, caplog, flags, has_cache, update_fails, expected, checks_updates):
    manual = tmp_path / "manual"
    manual.mkdir()
    args = create_parser().parse_args([
        "discover", "device", "--object", "DOU6424",
        *(str(manual) if flag == "manual" else flag for flag in flags),
    ])
    result = {"interface": None, "device": {"model": "DIN"}}
    with (
        patch("grenton_cli.commands.discover.cached_catalog", return_value=tmp_path / "cached" if has_cache else None) as lookup,
        patch("grenton_cli.commands.discover.update_catalog", AsyncMock(
            return_value=tmp_path / "downloaded", side_effect=TimeoutError() if update_fails else None,
        )) as refresh,
        patch("grenton_cli.commands.discover.discover_object", AsyncMock(return_value=result)) as discover,
    ):
        asyncio.run(_discover(args, object(), object()))
    assert discover.await_args.kwargs["catalog"] == (tmp_path / expected if expected else None)
    assert lookup.call_count == (1 if args.catalog == "" else 0)
    if checks_updates:
        refresh.assert_awaited_once_with(args.timeout)
    else:
        refresh.assert_not_awaited()
    if update_fails:
        assert "Could not update the interface catalog" in caplog.text


@pytest.mark.parametrize("output", ["text", "json"])
@pytest.mark.parametrize("selector, target", [("--object", "DOU6424"), ("--device", "330010841")])
def test_discover_command_joins_the_two_clu_files_and_native_interface(
    tmp_path, capsys, output, selector, target
):
    (tmp_path / "module_exact.xml").write_text(CATALOG)
    (tmp_path / "module_wrong_revision.xml").write_text(CATALOG.replace("hwVer=0x1", "hwVer=0x2"))
    config = tmp_path / "grenton_cli.config.yaml"
    config.touch()
    clu = SimpleNamespace(serial_number="221000001", name="CLU_Z_WAVE_1")
    encryption = object()
    args = create_parser().parse_args([
        "discover", "device", selector, target, "--config", str(config),
        "--catalog", str(tmp_path), "--output", output, "--timeout", "3",
        "--all-objects",
    ])
    files = [
        (r"a:\OM.LUA", SOURCE), (r"a:\CONFIG.JSON", json.dumps(INVENTORY).encode()),
    ]
    if selector == "--device":
        files.reverse()
    with (
        patch("grenton_cli.commands.discover.load_configuration", return_value=SimpleNamespace(clus=[clu], encryption=encryption)),
        patch("grenton_cli.object_discovery.download_file", AsyncMock(side_effect=[payload for _, payload in files])) as download,
    ):
        args.handler(args)
    assert download.await_args_list == [
        call(clu, encryption, path, timeout=3.0, max_bytes=MAX_FILE_BYTES)
        for path, _ in files
    ]
    stdout = capsys.readouterr().out
    if output == "text":
        assert "Objects on module 330010841 (2)" in stdout
        assert "IO_MODULE_DIN_8  TF-BUS  330010841" in stdout
        assert stdout.count("Methods (") == 2
        assert "execute  0  Switch(Time [num ms optional])" in stdout
        assert "set  1  SetInertion()" in stdout
        assert "  1  Inertion  ms  read/write" in stdout
        return

    result = json.loads(stdout)
    output_interface, input_interface = [obj["interface"] for obj in result["objects"]]
    if selector == "--object":
        assert result["object"]["name"] == "L_F2_LAZIENKA_KINKIET_IO4_O5"
        assert result["object"]["channel"] == 4
        assert output_interface == result["interface"]
    else:
        assert result["object"] is None
        assert result["device"]["model"] == "IO_MODULE_DIN_8"
    assert result["device"]["bus"] == "TF-BUS"
    assert result["device"]["serial"] == "330010841"
    assert [{key: value for key, value in obj.items() if key != "interface"}
            for obj in result["objects"]] == [
        {"id": "DOU6424", "name": "L_F2_LAZIENKA_KINKIET_IO4_O5", "class": 4, "channel": 4},
        {"id": "DIN2478", "name": "BATHROOM_BUTTON", "class": 3, "channel": 4},
    ]
    assert output_interface["model"] == "IO_MODULE_DIN_8"
    assert output_interface["attributes"] == [
        {"index": "0", "name": "Value", "unit": "bool", "type": "num", "get": "true", "set": "true"}
    ]
    assert [(method["call"], method["index"]) for method in output_interface["methods"]] == [
        ("set", "0"), ("execute", "0"),
    ]
    assert output_interface["methods"][1]["parameters"] == [
        {"name": "Time", "type": "num", "unit": "ms", "optional": "true"}
    ]
    assert input_interface["object_type"] == "DIN"
    assert input_interface["attributes"][0]["name"] == "Inertion"
    assert input_interface["methods"][0]["name"] == "SetInertion"


def test_serial_lookup_without_objects_only_reads_inventory():
    clu = SimpleNamespace(serial_number="221000001", name="CLU_Z_WAVE_1")
    encryption = object()
    with patch(
        "grenton_cli.object_discovery.download_file", AsyncMock(return_value=json.dumps(INVENTORY).encode())
    ) as download:
        result = asyncio.run(discover_object(clu, encryption, serial="330010841", timeout=3, catalog=None))
    download.assert_awaited_once_with(
        clu, encryption, r"a:\CONFIG.JSON", timeout=3, max_bytes=MAX_FILE_BYTES,
    )
    assert result["device"]["serial"] == "330010841"
    assert result["object"] is None
    assert "objects" not in result


@pytest.mark.parametrize("selection", [["device", "--device", "330010841"], ["devices"]])
def test_discovery_names_hardware_without_a_compatible_object_interface(tmp_path, selection):
    (tmp_path / "module_revision_1.xml").write_text(CATALOG)
    inventory = {**INVENTORY, "tfbusDevices": [{**INVENTORY["tfbusDevices"][0], "fwApiVer": 3}]}
    clu = SimpleNamespace(serial_number="221000001", name="Custom CLU")
    args = create_parser().parse_args([
        "discover", *selection, "--catalog", str(tmp_path), "--all-objects",
    ])
    with patch("grenton_cli.object_discovery.download_file", AsyncMock(
        side_effect=[json.dumps(inventory).encode(), SOURCE],
    )):
        result, format_result = asyncio.run(_discover(args, clu, object()))

    output = format_result(result)
    assert "IO_MODULE_DIN_8  TF-BUS  330010841" in output
    assert output.count("No unique catalog interface") == 2


@pytest.mark.parametrize("all_objects", [False, True])
def test_bulk_discovery_reads_each_file_once_and_groups_objects(tmp_path, capsys, all_objects):
    (tmp_path / "module_exact.xml").write_text(CATALOG)
    config = tmp_path / "grenton_cli.config.yaml"
    config.touch()
    clu = SimpleNamespace(serial_number="221000001", name="Custom CLU")
    encryption = object()
    args = create_parser().parse_args([
        "discover", "devices", "--clu", clu.name, "--config", str(config),
        "--catalog", str(tmp_path), "--output", "json",
        *(["--all-objects"] if all_objects else []),
    ])
    inventory = {**INVENTORY, "tfbusDevices": [
        INVENTORY["tfbusDevices"][0], {**INVENTORY["tfbusDevices"][0], "sn": 330010842},
    ], "zwaveDevices": [{"status": "OK"}]}
    files = [(r"a:\CONFIG.JSON", json.dumps(inventory).encode())]
    if all_objects:
        source = SOURCE + b'mm_330010842 = OBJECT:new(2, 0x13ab90da, 0x1e, "13ab90da")\n'
        files.append((r"a:\OM.LUA", source))
    with (
        patch("grenton_cli.commands.discover.load_configuration", return_value=SimpleNamespace(clus=[clu], encryption=encryption)),
        patch("grenton_cli.object_discovery.download_file", AsyncMock(side_effect=[payload for _, payload in files])) as download,
    ):
        args.handler(args)
    assert download.await_args_list == [
        call(clu, encryption, path, timeout=10, max_bytes=MAX_FILE_BYTES) for path, _ in files
    ]
    result = json.loads(capsys.readouterr().out)
    assert result["clu"]["name"] == clu.name
    first, second, zwave = result["devices"]
    assert first["model"] == second["model"] == "IO_MODULE_DIN_8"
    assert zwave["bus"] == "Z-WAVE" and zwave["serial"] is None
    if all_objects:
        assert [obj["id"] for obj in first["objects"]] == ["DOU6424", "DIN2478"]
        assert [obj["id"] for obj in second["objects"]] == ["DOU7000"]
        assert all(obj["interface"]["methods"] for obj in first["objects"] + second["objects"])
        assert zwave["objects"] == [] and zwave["object_error"]
    else:
        assert all("objects" not in device for device in result["devices"])


@pytest.mark.parametrize("output", ["text", "json"])
def test_variable_discovery_reads_only_generated_type_declarations(tmp_path, capsys, output):
    config = tmp_path / "grenton_cli.config.yaml"
    config.touch()
    clu = SimpleNamespace(serial_number="221000001", name="Custom CLU")
    encryption = object()
    args = create_parser().parse_args([
        "discover", "variables", "--clu", clu.name, "--config", str(config), "--output", output,
    ])
    source = b'''_type = {}
Hidden = "secret-default"
_type["Hidden"] = "string"
_type['Enabled'] = 'boolean'; -- registered by Object Manager
_type["Payload"] = "other"
_type["Counter"] = "number"
-- _type["Removed"] = "string"
RuntimeValue = 7
'''
    with (
        patch("grenton_cli.commands.discover.load_configuration", return_value=SimpleNamespace(clus=[clu], encryption=encryption)),
        patch("grenton_cli.object_discovery.download_file", AsyncMock(return_value=source)) as download,
    ):
        args.handler(args)
    download.assert_awaited_once_with(
        clu, encryption, r"a:\OM.LUA", timeout=10, max_bytes=MAX_FILE_BYTES,
    )
    stdout = capsys.readouterr().out
    assert all(value not in stdout for value in ("secret-default", "Removed", "RuntimeValue"))
    if output == "json":
        result = json.loads(stdout)
        assert result["clu"]["name"] == clu.name
        assert result["variables"] == [
            {"name": "Counter", "type": "number"}, {"name": "Enabled", "type": "boolean"},
            {"name": "Hidden", "type": "string"}, {"name": "Payload", "type": "other"},
        ]
    else:
        assert "Variables     4" in stdout
        assert "Counter  number" in stdout


def test_variable_discovery_accepts_an_empty_registry():
    clu = SimpleNamespace(serial_number="221000001", name="CLU_Z_WAVE_1")
    with patch("grenton_cli.object_discovery.download_file", AsyncMock(return_value=b"_type = {}\r\n")):
        result = asyncio.run(discover_variables(clu, object(), timeout=3))
    assert result["variables"] == []


@pytest.mark.parametrize("catalog_revision", [None, "00000001", "00000002"])
@pytest.mark.parametrize("output", ["text", "json"])
def test_discover_clu_uses_the_inventory_profile_without_polling_attributes(
    tmp_path, capsys, catalog_revision, output,
):
    config = tmp_path / "grenton_cli.config.yaml"
    config.touch()
    clu = GrentonClu("CLU221000001", "221000001", "Custom CLU", "192.0.2.1", 1234)
    encryption = object()
    inventory = {
        **INVENTORY, "hwType": 19, "hwVer": 1, "fwType": 3, "fwApiVer": 515,
        "mac": "02:00:00:00:00:01",
    }
    argv = ["discover", "clu", "--clu", clu.name, "--config", str(config), "--output", output]
    if catalog_revision is not None:
        (tmp_path / "clu_test.xml").write_text(f'''
<CLU hardwareType="00000013" hardwareVersion="{catalog_revision}"
     firmwareType="00000003" firmwareVersion="00000203" typeName="CLU_ZWAVE_2">
  <interface><features>
    <feature index="35" name="LastMeasurementSendTime" type="num" unit="s" get="true" set="false"/>
    <!-- <feature index="99" name="DisabledFeature"/> -->
  </features></interface>
</CLU>''')
        argv.extend(("--catalog", str(tmp_path)))
    args = create_parser().parse_args(argv)
    user_source = b'''function Example(enabled, count)
--ARG enabled=true

--BEGIN_INIT
--END_INIT
    local function Helper()
    end
end
function Utility()
end
--[=[
function Removed()
--BEGIN_INIT
--END_INIT
end
]=]
function NoArgs()
--BEGIN_INIT
--END_INIT
end
'''
    with (
        patch("grenton_cli.commands.discover.load_configuration", return_value=SimpleNamespace(clus=[clu], encryption=encryption)),
        patch("grenton_cli.object_discovery.download_file", AsyncMock(side_effect=[json.dumps(inventory).encode(), user_source])) as download,
    ):
        args.handler(args)
    assert download.await_args_list == [
        call(clu, encryption, path, timeout=10, max_bytes=MAX_FILE_BYTES)
        for path in (r"a:\CONFIG.JSON", r"a:\USER.LUA")
    ]
    stdout = capsys.readouterr().out
    if output == "text":
        assert "Example(enabled, count)" in stdout
        assert ("Attributes (" in stdout) is (catalog_revision is not None)
        return
    result = json.loads(stdout)
    assert result["clu"]["object"] == "CLU221000001"
    assert result["clu"]["firmware_api"] == 515
    assert result["clu"]["mac"] == "02:00:00:00:00:01"
    assert result["scripts"] == [
        {"name": "Example", "parameters": ["enabled", "count"]},
        {"name": "NoArgs", "parameters": []},
    ]
    if catalog_revision is None:
        assert not {"attribute_source", "descriptor", "attributes"} & result.keys()
    elif catalog_revision == "00000001":
        assert result["attribute_source"] == "catalog"
        assert result["descriptor"] == "clu_test.xml"
        assert result["clu"]["model"] == "CLU_ZWAVE_2"
        assert result["attributes"] == [{
            "index": "35", "name": "LastMeasurementSendTime", "type": "num",
            "unit": "s", "get": "true", "set": "false",
        }]
    else:
        assert result["attribute_source"] == "built-in"
        assert result["descriptor"] is None
        assert {"index": "0", "name": "Uptime"} in result["attributes"]


def test_discover_clu_reports_unavailable_source_alongside_attributes():
    clu = GrentonClu("CLU221000001", "221000001", "CLU_Z_WAVE_1", "192.0.2.1", 1234)
    with patch("grenton_cli.object_discovery.download_file", AsyncMock(side_effect=[
        json.dumps(INVENTORY).encode(), OSError("Transfer timed out"),
    ])):
        result = asyncio.run(discover_clu(clu, object(), timeout=3, catalog=None))
    assert result["attributes"]
    assert result["clu"]["mac"] is None
    assert result["scripts"] == []
    assert result["script_error"] == "Transfer timed out"


@pytest.mark.parametrize("catalog_enabled", [False, True])
@pytest.mark.parametrize("namespace", ["OBJECT", "GATE"])
def test_virtual_object_discovery_uses_the_version_advertised_by_the_clu(
    tmp_path, capsys, catalog_enabled, namespace
):
    config = tmp_path / "grenton_cli.config.yaml"
    config.touch()
    clu = GrentonClu("CLU221000001", "221000001", "Custom CLU", "192.0.2.1", 1234)
    encryption = object()
    argv = ["discover", "virtual-objects", "--clu", clu.name, "--config", str(config), "--output", "json"]
    source = b'''THE1234 = OBJECT:new(18, "THE1234")
-- NAME_PERIPHERY Upstairs thermostat=THE1234
STO99999 = OBJECT:new(44, "STO99999")
DOU6424 = OBJECT:new(4, mm_330010841, 4, "DOU6424")
-- NAME_IO Kitchen light=DOU6424
--[[
THE5678 = OBJECT:new(18, "THE5678")
-- NAME_PERIPHERY Disabled thermostat=THE5678
]]
'''
    if namespace == "GATE":
        source = source.replace(b"THE1234 = OBJECT:new", b"THE1234 = GATE:new")
    files = [(r"a:\OM.LUA", source)]
    if catalog_enabled:
        (tmp_path / "clu_test.xml").write_text('''
<CLU hardwareType="13" hardwareVersion="01" firmwareType="03" firmwareVersion="203">
  <objects><object name="Thermostat" version="2" maxInstances="64"/></objects>
</CLU>''')
        for version in (1, 2):
            class_name = ' className="GATE"' if namespace == "GATE" else ""
            (tmp_path / f"object_thermostat_v{version}.xml").write_text(f'''
<object name="Thermostat" class="18" version="{version}"{class_name}>
  <features><feature index="{version}" name="Temperature"/></features>
  <methods><method index="1" name="SetTarget" call="execute"/></methods>
</object>''')
        inventory = {**INVENTORY, "hwType": 19, "hwVer": 1, "fwType": 3, "fwApiVer": 515}
        files.append((r"a:\CONFIG.JSON", json.dumps(inventory).encode()))
        argv.extend(("--catalog", str(tmp_path)))
    args = create_parser().parse_args(argv)
    with (
        patch("grenton_cli.commands.discover.load_configuration", return_value=SimpleNamespace(clus=[clu], encryption=encryption)),
        patch("grenton_cli.object_discovery.download_file", AsyncMock(side_effect=[payload for _, payload in files])) as download,
    ):
        args.handler(args)
    assert download.await_args_list == [
        call(clu, encryption, path, timeout=10, max_bytes=MAX_FILE_BYTES) for path, _ in files
    ]
    [obj] = json.loads(capsys.readouterr().out)["virtual_objects"]
    assert (obj["id"], obj["name"], obj["class"], obj["namespace"]) == (
        "THE1234", "Upstairs thermostat", 18, namespace,
    )
    if catalog_enabled:
        assert obj["interface"]["version"] == "2"
        assert obj["interface"]["attributes"] == [{"index": "2", "name": "Temperature"}]
        assert obj["interface"]["methods"][0]["name"] == "SetTarget"
    else:
        assert "interface" not in obj


def test_lookup_accepts_project_name_and_rejects_conflicting_declarations():
    obj, related = find_object(SOURCE, "L_F2_LAZIENKA_KINKIET_IO4_O5")
    assert obj["id"] == "DOU6424"
    assert related == []
    with pytest.raises(ValueError, match="More than one physical object"):
        find_object(SOURCE + SOURCE.replace(b"DOU6424", b"DOU9000"), "L_F2_LAZIENKA_KINKIET_IO4_O5")
    with pytest.raises(ValueError, match="No physical object"):
        find_object(SOURCE.replace(b" DOU6424 =", b"-- DOU6424 ="), "DOU6424")


@pytest.mark.parametrize("inventory, error", [
    ({**INVENTORY, "sn": 9999}, "does not match the selected CLU serial"),
    ({**INVENTORY, "tfbusDevices": []}, "no unique match"),
    ({**INVENTORY, "tfbusDevices": [{"sn": 330010841, "hwType": 99}]}, "Hardware type"),
])
def test_discover_rejects_mismatched_inventory(inventory, error):
    clu = SimpleNamespace(serial_number="221000001", name="CLU_Z_WAVE_1")
    with (
        patch("grenton_cli.object_discovery.download_file", AsyncMock(side_effect=[SOURCE, json.dumps(inventory).encode()])),
        pytest.raises(ValueError, match=error),
    ):
        asyncio.run(discover_object(clu, object(), "DOU6424", timeout=3, catalog=None))
