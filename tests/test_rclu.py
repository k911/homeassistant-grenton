"""Loopback tests for the optional RCLU listener and its Object Manager companion."""

import asyncio
import base64
import json
import logging
import os
import socket
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import probatio as vol
import pytest
from homeassistant.components.script.services import SCRIPT_TURN_ONOFF_SCHEMA
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Context, HomeAssistant, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_platform import EntityPlatform
from test_clu_scripts import make_entry, make_hass
from test_clu_state import coordinator, make_clu, register_platforms

from custom_components.homeassistant_grenton import CONFIG_SCHEMA, async_setup
from custom_components.homeassistant_grenton.domain.cipher import GrentonCipher
from custom_components.homeassistant_grenton.domain.clu import GrentonClu
from custom_components.homeassistant_grenton.domain.encryption import GrentonEncryption
from custom_components.homeassistant_grenton.integration_config import RuntimeData
from custom_components.homeassistant_grenton.rclu import (
    SERVICE,
    SETTINGS,
    Listener,
    async_attach,
)
from custom_components.homeassistant_grenton.rclu.entities import VERSION_VARIABLE
from custom_components.homeassistant_grenton.rclu.protocol import (
    EVENT,
    FRAME_SIZE,
    decode,
)
from custom_components.homeassistant_grenton.state import (
    MISSING_STATE,
    GrentonCluStateVariableKey,
)
from custom_components.homeassistant_grenton.telnet_logging import LOG_LOGGER_NAME

HOST = "127.0.0.1"


def expression(body):
    return ('getVar("HA1|' + body).ljust(94, "~") + '")'


def read_expression(alias, field="0"):
    return f"HA_{alias}:get({field}".ljust(95) + ")"


def api_for(host=HOST):
    cipher = GrentonCipher(
        GrentonEncryption(
            *(base64.b64encode(os.urandom(16)).decode() for _ in range(2))
        )
    )
    return SimpleNamespace(
        clu=GrentonClu("test", "221000001", "bench", host, 0), cipher=cipher
    )


def frame(api, sid, message, host=HOST):
    return api.cipher.encrypt(f"req:{host}:{sid:08x}:{message}".encode())


@pytest.mark.parametrize(
    "bad",
    [
        {"enabled": True},
        {"auto_star": True},
        {"listen_ip": "0.0.0.0"},
        {"clu_ips": [HOST]},
        {"enabled": True, "listen_ip": HOST, "subscriptions": {}},
        {"subscriptions": {"": []}},
        {"subscriptions": {" CLU": []}},
        {"subscriptions": {HOST: []}},
        {"udp_port": -1},
        {"tcp_port": 65536},
        {"exposed_entities": {"bad|alias": "sensor.level"}},
        {"exposed_entities": {"level": "level"}},
        {"exposed_entities": {"sensor": {"alias": "sensor.level"}}},
        {"exposed_entities": {"level": {"attribute": "brightness"}}},
        {"exposed_entities": {"level": {"entity_id": "level"}}},
        {"exposed_entities": {"level": {"entity_id": "light.desk", "attribute": "*"}}},
        {
            "exposed_entities": {
                "level": {"entity_id": "light.desk", "attribute": ["brightness"]}
            }
        },
        {
            "exposed_entities": {
                "level": {"entity_id": "light.desk", "attributes": ["brightness"]}
            }
        },
        {"exposed_entities": {"level": {"entity_id": "light.desk", "write": True}}},
        {"actions": {"test": {"script": "switch.example"}}},
        {"actions": {"test": {"script": "script.all"}}},
        {"actions": {"test": {"script": "script.test", "arguments": ["v", "v"]}}},
        {"events": {"DIN123": {"OnClick": ["Value", "Value"]}}},
    ],
)
def test_invalid_config(bad):
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({"grenton": {"rclu": bad}})


def test_frame_sizes():
    messages = [
        expression("R|salon"),
        read_expression("salon"),
        read_expression("a" * 32),
        expression("A|scene|soffice|42|false"),
        expression("E|DIN1234|OnClick|Value|0|HoldDelay|500"),
    ]
    for ip in ("1.1.1.1", "192.168.123.123"):
        api = api_for(ip)
        for msg in messages:
            for ending in ("", "\r\n"):
                data = frame(api, 1, msg + ending, ip)
                assert len(data) == FRAME_SIZE
                assert decode(api, data, ip)


def test_rclu(tmp_path, monkeypatch):
    asyncio.run(exercise(tmp_path, monkeypatch))


async def exercise(tmp_path, monkeypatch):
    hass = HomeAssistant(str(tmp_path))
    api = api_for()
    callbacks = []
    runtime = RuntimeData(
        coordinator=SimpleNamespace(
            _apis={"test": api}, register_component_state=Mock()
        ),
        devices=[],
        clu_entities=[],
    )
    entry = SimpleNamespace(
        entry_id="interface", runtime_data=runtime, async_on_unload=callbacks.append
    )
    settings = CONFIG_SCHEMA(
        {
            "grenton": {
                "rclu": {
                    "enabled": True,
                    "auto_start": False,
                    "subscriptions": {"bench": None},
                    "listen_ip": HOST,
                    "exposed_entities": {
                        "salon": "switch.example",
                        "temp": {"entity_id": "sensor.temperature", "attribute": None},
                        "desk": {"entity_id": "light.desk"},
                        **{
                            f"desk_{field}": {
                                "entity_id": "light.desk",
                                "attribute": field,
                            }
                            for field in (
                                "brightness",
                                "enabled",
                                "min_temp",
                                "missing",
                                "invalid",
                                "label",
                            )
                        },
                    },
                    "actions": {
                        "salon_toggle": {"script": "script.toggle_example"},
                        "scene": {
                            "script": "script.example",
                            "arguments": ["room", "level", "quiet"],
                        },
                        "echo": {
                            "script": "script.test_echo",
                            "arguments": ["value"],
                            "response_key": "result",
                        },
                    },
                }
            }
        }
    )
    cfg = settings["grenton"]["rclu"]
    await async_setup(hass, CONFIG_SCHEMA({"grenton": {"rclu": {"enabled": False}}}))
    await async_attach(hass, entry)
    assert not callbacks and hass.data[SETTINGS] == {"enabled": False}
    await async_setup(hass, settings)
    # Reserve ephemeral loopback ports instead of binding a user's Grenton ports.
    opened = []
    start = Listener.start

    async def tracked_start(self, minutes=0):
        self.settings.setdefault("udp_port", 0)
        if self.settings["tcp_port"] == 2001:
            self.settings["tcp_port"] = 0
        await start(self, minutes)
        opened.append(self)

    monkeypatch.setattr(Listener, "start", tracked_start)
    await async_attach(hass, entry)
    status = runtime.clu_entities[0]
    assert status.native_value == "stopped" and not opened

    async def control(command, **kw):
        await hass.services.async_call(
            "grenton", SERVICE, {"command": command, **kw}, blocking=True
        )

    calls, events = [], []

    @callback
    def script(call):
        calls.append(dict(call.data))

    @callback
    def event_received(event):
        events.append(dict(event.data))

    hass.services.async_register("script", "turn_on", script, SCRIPT_TURN_ONOFF_SCHEMA)

    async def echo(call):
        assert call.return_response
        if call.data["value"] == "slow":
            await asyncio.sleep(5)
        return {"result": call.data["value"]}

    hass.services.async_register(
        "script", "test_echo", echo, supports_response=SupportsResponse.OPTIONAL
    )
    hass.states.async_set("script.test_echo", "off")
    hass.bus.async_listen(EVENT, event_received)
    hass.states.async_set("script.example", "off")
    hass.states.async_set("script.toggle_example", "off")
    hass.states.async_set("switch.example", "off")
    await control("start", duration_minutes=10)
    endpoint = opened[0].endpoint
    assert status.native_value == "listening" and status.stats["expires_at"]
    logger = logging.getLogger(LOG_LOGGER_NAME)
    logger.warning("[other / test] RCLU HA1 R true")
    logger.warning("[bench / test] RCLU HA1 R arbitrary text")
    logger.warning("[bench / test] [DEBUG] RCLU HA1 R false")
    await asyncio.sleep(0)
    assert len(status.lines) == 2 and "CLU read result · false" in status.lines[0]
    with pytest.raises(HomeAssistantError):
        await control("start")

    def request(sid, body):
        return frame(api, sid, expression(body))

    def reply(sid, value):
        return f"resp:{HOST}:{sid:08x}:{value}".encode()

    async def check(sid, body, expected):
        data = await endpoint.receive(request(sid, body), HOST, "UDP")
        assert api.cipher.decrypt(data) == reply(sid, expected)

    try:
        assert await endpoint.receive(request(1, "R|salon"), "127.0.0.2", "UDP") is None
        assert (
            await endpoint.receive(
                frame(api, 1, expression("R|salon"), "127.0.0.2"), HOST, "UDP"
            )
            is None
        )
        assert await endpoint.receive(b"short", HOST, "UDP") is None

        async def read(alias, expected, sid):
            payload = frame(api, sid, read_expression(alias))
            data = await endpoint.receive(payload, HOST, "TCP")
            assert api.cipher.decrypt(data) == reply(sid, expected)

        await check(1, "R|salon", "false")
        await read("salon", "false", 41)
        hass.states.async_set(
            "light.desk",
            "on",
            {
                "brightness": 0,
                "min_temp": -0.25,
                "enabled": False,
                "invalid": [1, 2],
                "label": "desk",
                "secret": 101,
            },
        )
        await check(42, "R|desk", "true")
        await read("desk", "true", 43)
        for sid, (attr, expected) in enumerate(
            [
                ("brightness", "0"),
                ("enabled", "false"),
                ("min_temp", "-0.25"),
                ("missing", "nil"),
                ("invalid", "nil"),
                ("label", "nil"),
            ],
            44,
        ):
            await read(f"desk_{attr}", expected, sid)
        await check(56, "R|desk_brightness", "0")
        hass.states.async_set("light.desk", "unavailable", {"brightness": 42})
        await read("desk_brightness", "nil", 50)
        assert not status.stats["rejected"]
        for invalid in [
            read_expression("desk", "1"),
            read_expression("desk", '"brightness"'),
            read_expression("desk", '"*"'),
            read_expression("desk", "0);other("),
            read_expression("desk").replace(":get", ":set"),
            read_expression("sensor.desk"),
            expression("G|desk|brightness"),
        ]:
            assert await endpoint.receive(frame(api, 51, invalid), HOST, "TCP") is None
        hass.states.async_set("switch.example", "on")
        await check(2, "R|salon", "true")
        hass.states.async_set("switch.example", "unavailable")
        await check(3, "R|salon", "nil")
        hass.states.async_set("sensor.temperature", "23.5")
        await check(5, "R|temp", "23.5")
        await check(6, "A|echo|false", "false")
        await check(7, "A|echo|42", "42")
        await check(8, "A|echo|0", "0")
        assert status.stats["actions"] == 3 and not status.stats["rejected"]
        hass.states.async_set("switch.example", "23.5")
        await check(4, "R|salon", "23.5")
        for sid, invalid in enumerate(
            (
                "R|private",
                "A|turn_on",
                "A|scene|soffice|1",
                "A|scene|office|1|false",
                "E|DIN1234|OnClick|HoldDelay",
                "E|DIN1234|OnHold|Value|0|Value|1",
                "E|BAD.OBJECT|OnClick",
                "A|echo|sinvalid",
                "A|echo|sslow",
            ),
            10,
        ):
            await check(sid, invalid, "nil")
        hass.states.async_set("light.desk", "on", {"secret": 101})
        await read("desk_secret", "nil", 52)
        await check(53, "R|desk|secret", "nil")
        await read("private", "nil", 54)
        await check(57, "A|salon_toggle|sother", "nil")
        assert status.stats["rejected"] == 13 and not calls and not events
        action = request(22, "A|scene|soffice|42|false")
        event = request(23, "E|DIN1234|OnClick|Value|0|HoldDelay|500")
        async with asyncio.timeout(5):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.setblocking(False)
                for _ in range(2):
                    await hass.loop.sock_sendto(
                        sock, action, endpoint.udp[0].get_extra_info("sockname")
                    )
                    ack, _ = await hass.loop.sock_recvfrom(sock, 128)
                    assert api.cipher.decrypt(ack) == reply(22, "true")
            address = endpoint.tcp.sockets[0].getsockname()
            reader, writer = await asyncio.open_connection(*address)
            writer.write(frame(api, 55, read_expression("salon")))
            assert api.cipher.decrypt(await reader.readexactly(32)) == reply(55, "23.5")
            writer.write(action + event[:11])
            assert api.cipher.decrypt(await reader.readexactly(32)) == reply(22, "true")
            writer.write(event[11:] + event)
            for _ in range(2):
                assert api.cipher.decrypt(await reader.readexactly(32)) == reply(
                    23, "true"
                )
            reader2, writer2 = await asyncio.open_connection(*address)
            assert await reader.read() == b""
            writer.close()
            writer2.write(request(24, "R|salon"))
            assert api.cipher.decrypt(await reader2.readexactly(32)) == reply(
                24, "23.5"
            )
            assert status.stats["tcp_connected"]
            assert events == [
                {
                    "clu": "bench",
                    "object": "DIN1234",
                    "event": "OnClick",
                    "attributes": {"Value": 0, "HoldDelay": 500},
                }
            ]
            assert len(calls) == 1
            assert calls[0]["variables"] == {
                "room": "office",
                "level": 42,
                "quiet": False,
            }
            assert calls[0]["entity_id"] == ["script.example"]
            await check(58, "A|salon_toggle", "true")
            await check(58, "A|salon_toggle", "true")
            await hass.async_block_till_done()
            assert len(calls) == 2
            assert calls[1]["entity_id"] == ["script.toggle_example"]
            assert calls[1]["variables"] == {}
            await control("stop")
            assert await reader2.read() == b""
            writer2.close()
        assert status.native_value == "stopped" and not status.stats["tcp_connected"]
        assert opened[0].receipts not in logger.handlers
        assert await endpoint.receive(action, HOST, "UDP") is None
        assert len(status.lines) == 15 and "office" not in repr(status.lines)
        await control("clear_logs")
        await control("log_status")
        assert len(status.lines) == 2
        with socket.socket() as occupied:
            occupied.bind((HOST, 0))
            occupied.listen()
            opened[0].settings["tcp_port"] = occupied.getsockname()[1]
            with pytest.raises(HomeAssistantError):
                await control("start")
            assert status.native_value == "error"
        await control("start")
        assert not status.stats["expires_at"]
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await asyncio.sleep(0)
        assert status.native_value == "stopped"
    finally:
        for remove in reversed(callbacks):
            remove()
    assert not hass.services.has_service("grenton", SERVICE)
    callbacks.clear()
    cfg["auto_start"] = True
    entry.runtime_data = RuntimeData(runtime.coordinator, [])
    await async_attach(hass, entry)
    assert opened[-1].endpoint
    for remove in reversed(callbacks):
        remove()
    assert opened[-1].endpoint is None


def test_multiple_controllers(tmp_path, monkeypatch):
    asyncio.run(multiple_controllers(tmp_path, monkeypatch))


async def multiple_controllers(tmp_path, monkeypatch):
    hass = HomeAssistant(str(tmp_path))
    other = "127.0.0.2"
    first, second = api_for(), api_for(other)
    second.clu.id, second.clu.name = "test2", "gate"
    callbacks = []
    apis = {"first": first}
    runtime = RuntimeData(
        coordinator=SimpleNamespace(_apis=apis, register_component_state=Mock()),
        devices=[],
        clu_entities=[],
    )
    entry = SimpleNamespace(
        entry_id="multi", runtime_data=runtime, async_on_unload=callbacks.append
    )
    config = CONFIG_SCHEMA(
        {
            "grenton": {
                "rclu": {
                    "enabled": True,
                    "listen_ip": HOST,
                    "subscriptions": {"bench": None, "gate": None},
                    "exposed_entities": {"salon": "switch.salon"},
                }
            }
        }
    )
    await async_setup(hass, config)
    cfg = hass.data[SETTINGS]
    assert "auto_start" not in cfg and "tcp_port" not in cfg
    start = Listener.start

    async def ephemeral(self, minutes=0):
        assert self.settings["auto_start"] is True and self.settings["tcp_port"] == 2001
        self.settings["tcp_port"] = 0
        await start(self, minutes)

    monkeypatch.setattr(Listener, "start", ephemeral)
    await async_attach(hass, entry)
    assert not callbacks
    apis["second"] = second
    events = []

    @callback
    def received(event):
        events.append(dict(event.data))

    hass.bus.async_listen(EVENT, received)
    hass.states.async_set("switch.salon", "on")
    await async_attach(hass, entry)
    status = runtime.clu_entities[0]
    writers = []
    try:
        assert status.native_value == "listening"
        assert status.stats["listen_ip"] == HOST
        assert len(status.stats["udp_ports"]) == 1

        async def connect(host):
            reader, writer = await asyncio.open_connection(
                HOST, status.stats["tcp_port"], local_addr=(host, 0)
            )
            writers.append(writer)
            return reader, writer

        async def send(api, reader, writer, sid, body):
            writer.write(frame(api, sid, expression(body), api.clu.ip))
            assert (
                api.cipher.decrypt(await reader.readexactly(32))
                == f"resp:{HOST}:{sid:08x}:true".encode()
            )

        async with asyncio.timeout(5):
            r1, w1 = await connect(HOST)
            r2, w2 = await connect(other)
            for api, reader, writer in [(first, r1, w1), (second, r2, w2)]:
                await send(api, reader, writer, 1, "E|DIN1234|OnClick")
            assert set(status.stats["connected_controllers"]) == {"bench", "gate"}
            r3, w3 = await connect(HOST)
            assert await r1.read() == b""
            await send(second, r2, w2, 2, "R|salon")
            await send(first, r3, w3, 2, "R|salon")
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.bind((other, 0))
                sock.setblocking(False)
                address = (HOST, status.stats["udp_ports"][0])
                for sid, body in [
                    (1, "E|DIN1234|OnClick"),
                    (3, "E|DIN1234|OnHold|Value|1"),
                ]:
                    await hass.loop.sock_sendto(
                        sock, frame(second, sid, expression(body), other), address
                    )
                    reply, _ = await hass.loop.sock_recvfrom(sock, 128)
                    assert (
                        second.cipher.decrypt(reply)
                        == f"resp:{HOST}:{sid:08x}:true".encode()
                    )
            assert [e["clu"] for e in events] == ["bench", "gate", "gate"]
            assert events[-1]["attributes"] == {"Value": 1}
            assert events[0]["attributes"] == {}
            assert status.stats["events"] == 3 and status.stats["reads"] == 2
            await hass.services.async_call(
                "grenton", SERVICE, {"command": "stop"}, blocking=True
            )
            assert await r2.read() == await r3.read() == b""
            assert (
                not status.stats["connected_controllers"]
                and not status.stats["udp_ports"]
            )
    finally:
        for writer in writers:
            writer.close()
        for remove in reversed(callbacks):
            remove()


def test_virtual_device_and_library_reads(tmp_path):
    asyncio.run(virtual_device(tmp_path))


async def virtual_device(tmp_path):
    entry = make_entry()
    hass = await make_hass(tmp_path, [entry])
    clus = [make_clu("clu1"), make_clu("clu2", "Second CLU", "521")]
    clus[0].ip, clus[1].ip = HOST, "127.0.0.2"
    coord = coordinator(hass, entry, clus)
    entry.runtime_data = RuntimeData(coord, [])
    settings = CONFIG_SCHEMA(
        {
            "grenton": {
                "rclu": {
                    "enabled": True,
                    "auto_start": False,
                    "listen_ip": HOST,
                    "subscriptions": {c.name: None for c in clus},
                }
            }
        }
    )
    await async_setup(hass, settings)
    await async_attach(hass, entry)
    entry.runtime_data.rclu_listener.settings.update(udp_port=0, tcp_port=0)
    entities = entry.runtime_data.clu_entities
    status, running, start, stop, version, installed, missing, absent = entities
    assert not running.is_on and not version.available and not installed.available
    assert version.unique_id == f"{entry.entry_id}_rclu_listener_clu1_version"
    assert installed.state_object is version.state_object
    assert absent.state_object is missing.state_object
    key = GrentonCluStateVariableKey(VERSION_VARIABLE)
    for clu, result in zip(clus, ["0.1.0", None], strict=True):
        api = coord._apis[clu.id]
        api.poll_component_states = AsyncMock(return_value=[result])
        assert await coord.async_refresh_clu_state(clu.id)
        api.poll_component_states.assert_awaited_once_with([key])
        assert key in api.text_value_keys
    assert (
        version.native_value == "0.1.0"
        and version.extra_state_attributes["initialized"]
    )
    assert (
        missing.native_value == "not_initialized"
        and missing.extra_state_attributes["initialized"] is False
    )
    assert installed.is_on is True and absent.is_on is False
    virtual = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers=status.device_info["identifiers"],
        name="HA_RCLU",
    )
    existing = er.async_get(hass).async_get_or_create(
        "sensor",
        "grenton",
        version.unique_id,
        config_entry=entry,
        device_id=virtual.id,
        suggested_object_id="my_existing_rclu_version",
    )
    platforms = await register_platforms(hass, entry)
    buttons = EntityPlatform(
        hass=hass,
        logger=logging.getLogger(__name__),
        domain="button",
        platform_name="grenton",
        platform=None,
        scan_interval=timedelta(seconds=30),
        entity_namespace=None,
    )
    buttons.config_entry = entry
    translations = json.loads(
        (
            Path(__file__).parents[1]
            / "custom_components/homeassistant_grenton/translations/en.json"
        ).read_text()
    )["entity"]["button"]
    names = {
        f"component.grenton.entity.button.{key}.name": v["name"]
        for key, v in translations.items()
    }
    buttons.platform_data.platform_translations = names
    buttons.platform_data.object_id_platform_translations = names
    buttons.platform_data.default_language_platform_translations = names
    await buttons.async_add_entities([start, stop])
    platforms.append(buttons)
    try:
        assert len(buttons.entities) == 2
        device_ids = {
            er.async_get(hass).async_get(e.entity_id).device_id
            for e in (status, running, start, stop)
        }
        assert len(device_ids) == 1
        device = dr.async_get(hass).async_get(device_ids.pop())
        assert device.name == "HA_RCLU" and device.model == "Virtual CLU"
        assert status.entity_id == "sensor.ha_rclu_listener_status"
        assert hass.states.get(status.entity_id).state == "stopped"
        assert hass.states.get(version.entity_id).state == "0.1.0"
        assert version.entity_id == existing.entity_id
        assert hass.states.get(missing.entity_id).state == "not_initialized"
        registry = er.async_get(hass)
        for clu, sensor, binary in (
            (clus[0], version, installed),
            (clus[1], missing, absent),
        ):
            physical = dr.async_get(hass).async_get_device_by_identifier(
                ("grenton", f"clu_{clu.id}"), entry.entry_id
            )
            assert physical and physical.name == clu.name
            assert registry.async_get(sensor.entity_id).device_id == physical.id
            assert registry.async_get(binary.entity_id).device_id == physical.id
            assert (
                sensor.device_info["identifiers"] != status.device_info["identifiers"]
            )
        assert hass.states.get(installed.entity_id).state == "on"
        assert hass.states.get(absent.entity_id).state == "off"
        hass.auth = SimpleNamespace(
            async_get_user=AsyncMock(return_value=SimpleNamespace(is_admin=False))
        )
        start.async_set_context(Context(user_id="guest"))
        with pytest.raises(Unauthorized):
            await start.async_press()
        assert not running.is_on
        start.async_set_context(Context())
        await start.async_press()
        await hass.async_block_till_done()
        assert hass.states.get(running.entity_id).state == "on"
        assert hass.states.get(status.entity_id).state == "listening"
        await stop.async_press()
        await hass.async_block_till_done()
        assert hass.states.get(running.entity_id).state == "off"
        api = coord._apis["clu1"]
        api.poll_component_states.return_value = [None]
        await coord.async_refresh_clu_state("clu1")
        assert version.native_value == "not_initialized" and installed.is_on is False
        api.poll_component_states.return_value = ["invalid"]
        await coord.async_refresh_clu_state("clu1")
        assert version.native_value is None and installed.is_on is None
        api.poll_component_states.return_value = [MISSING_STATE]
        coord._slow_success["clu1"].clear()
        await coord.async_refresh_clu_state("clu1")
        assert (
            not version.available
            and version.extra_state_attributes["initialized"] is None
        )
        assert not installed.available and installed.is_on is None
        assert missing.available and absent.available
    finally:
        for platform in platforms:
            await platform.async_reset()
        await entry._async_process_on_unload(hass)
        assert not hass.services.has_service("grenton", SERVICE)
        await coord.async_shutdown()
        await hass.async_stop()


def test_named_subscription_scope(tmp_path):
    asyncio.run(named_subscription_scope(tmp_path))


async def named_subscription_scope(tmp_path):
    entry = make_entry()
    other = make_entry("other", {"clus": [{"name": "Office CLU"}]})
    hass = await make_hass(tmp_path, [entry, other])
    first, gate = api_for(), api_for("127.0.0.2")
    first.clu.name = "Office CLU"
    gate.clu.id, gate.clu.name = "second", "gate"
    coordinator_stub = SimpleNamespace(
        _apis={"first": first, "second": gate}, register_component_state=Mock()
    )
    entry.runtime_data = RuntimeData(coordinator_stub, [])
    rows = [{"object": "DIN1", "event": "OnClick"}]
    config = CONFIG_SCHEMA(
        {
            "grenton": {
                "rclu": {
                    "enabled": True,
                    "listen_ip": HOST,
                    "auto_start": False,
                    "subscriptions": {"Office CLU": rows},
                }
            }
        }
    )
    await async_setup(hass, config)
    await async_attach(hass, entry)
    assert not entry.runtime_data.clu_entities
    other.data["interface"]["clus"][0]["name"] = "elsewhere"
    for name, address in [
        ("Office CLU", "127.0.0.2"),
        ("gate", HOST),
    ]:
        gate.clu.name, gate.clu.ip = name, address
        await async_attach(hass, entry)
        assert not entry.runtime_data.clu_entities

    gate.clu.ip = "127.0.0.2"
    for address in ("224.1.1.1", "invalid", "0.0.0.0"):
        first.clu.ip = address
        await async_attach(hass, entry)
        assert not entry.runtime_data.clu_entities

    for address in (HOST, "127.0.0.3"):
        first.clu.ip = address
        entry.runtime_data = RuntimeData(coordinator_stub, [])
        await async_attach(hass, entry)
        listener = entry.runtime_data.clu_entities[1].listener
        assert listener.apis == {address: first}
        assert [e.clu.name for e in entry.runtime_data.clu_entities[4:]] == [
            "Office CLU",
            "Office CLU",
            "gate",
            "gate",
        ]
        assert listener.status.stats["controllers"] == ["Office CLU"]
        assert list(hass.data[SETTINGS]["subscriptions"]) == ["Office CLU"]
        await entry._async_process_on_unload(hass)
    await hass.async_stop()
