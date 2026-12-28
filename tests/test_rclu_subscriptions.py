"""HA-managed RCLU subscriptions, including reconnects and interrupted startup."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import probatio as vol
import pytest
from homeassistant.core import HomeAssistant

from custom_components.homeassistant_grenton.rclu import subscriptions as sub
from custom_components.homeassistant_grenton.rclu.config import CONFIG_SCHEMA

HOST = "127.0.0.1"
TOKEN = "v1_0000111122223333"
ROW = {"object": "Blind", "event": "OnStop", "attributes": ["Position"]}
SOURCE = b'mm_123 = OBJECT:new(2, 123, 30, "abcd")\nBlind = OBJECT:new(24, mm_123, 0, "Blind")\n'
REPORT = {
    "sn": "45",
    "tfbusDevices": [{"sn": 123, "hwType": 30, "hwVer": 1, "fwType": 2, "fwApiVer": 2}],
}
XML = """<module typeId="1e"><!-- hwVer=0x1 -->
<firmware typeId="02" version="02"><object class="24" count="1"><interface>
<events><event address="4" name="OnStop"/></events>
<features><feature get="true" index="7" name="Position"/>
<feature get="false" index="1" name="Hidden"/></features>
</interface></object></firmware></module>"""


def settings(rows, name="Bench"):
    return CONFIG_SCHEMA({"grenton": {"rclu": {"subscriptions": {name: rows}}}})[
        "grenton"
    ]["rclu"]


def test_subscription_config():
    assert settings([ROW])["subscriptions"]["Bench"] == [ROW]
    assert settings([])["subscriptions"]["Bench"] == []
    with pytest.raises(vol.Invalid):
        settings([ROW], "127.0.0.2")
    for rows in (
        [ROW, ROW],
        [{**ROW, "event": "a()"}],
        [{**ROW, "attributes": ["x", "x"]}],
        [{**ROW, "attributes": ["x"] * 9}],
    ):
        with pytest.raises(vol.Invalid):
            settings(rows)


def test_catalog(tmp_path):
    path = tmp_path / "module_new.xml"
    path.write_text(XML)
    assert sub.resolve([ROW], SOURCE, REPORT, tmp_path) == [
        '"Blind","OnStop",4,"Position",7'
    ]
    for row in (
        {**ROW, "event": "OnClick"},
        {**ROW, "attributes": ["Hidden"]},
        {**ROW, "object": "Missing"},
    ):
        with pytest.raises(ValueError):
            sub.resolve([row], SOURCE, REPORT, tmp_path)
    with pytest.raises(ValueError):
        sub.resolve([ROW], SOURCE + SOURCE, REPORT, tmp_path)
    path.write_text(
        XML.replace("</events>", '<event name="OnStop" address="2"/></events>')
    )
    with pytest.raises(ValueError):
        sub.resolve([ROW], SOURCE, REPORT, tmp_path)


def test_sync(tmp_path, monkeypatch):
    (tmp_path / "module_new.xml").write_text(XML)
    inventory = AsyncMock(return_value=REPORT)
    monkeypatch.setattr(sub, "read_controller_inventory", inventory)
    monkeypatch.setattr(sub, "async_read_clu_project", AsyncMock(return_value=SOURCE))
    asyncio.run(exercise(tmp_path, inventory))


async def exercise(tmp_path, inventory):
    hass = HomeAssistant(str(tmp_path))
    calls = []
    replies = []

    async def send(request):
        calls.append(request.payload)
        result = replies.pop(0)
        if result is None:
            return None
        return f"resp:{HOST}:{request.msg_id}:{result}"

    api = SimpleNamespace(
        clu=SimpleNamespace(ip=HOST, serial_number="45", name="bench"),
        encryption=None,
        protocol=SimpleNamespace(send_request=send),
    )

    async def run(*values):
        calls.clear()
        assert not replies
        replies.extend(values)
        return await sub.sync(hass, api, [ROW], tmp_path, TOKEN)

    version = "0.1.0"
    assert sub.LIBRARY_VERSION == version
    for value in ("nil", "error", "0.1.0-extra"):
        assert await run(value) != "confirmed"
        assert calls == ['getVar("HAIntegrationLibVersion")']
    inventory.assert_not_awaited()
    with pytest.raises(OSError):
        await run(version, "nil", "nil")
    assert all(c.startswith("getVar") for c in calls)
    stage = [version, "nil", version, "nil"]
    with pytest.raises(OSError):
        await run(*stage, "true", "false")
    assert not any('"commit"' in c for c in calls)
    with pytest.raises(OSError):
        await run(*stage, "true", "true", None)
    assert await run(version, TOKEN) == "confirmed"
    assert len(calls) == 2
    # A reboot clears the volatile token while the library version stays identical.
    assert await run(*stage, "true", "true", "true", TOKEN) == "confirmed"
    assert calls[4:7] == [
        f'HAEventSync("begin","{TOKEN}")',
        f'HAEventSync("bind","{TOKEN}","Blind","OnStop",4,"Position",7)',
        f'HAEventSync("commit","{TOKEN}")',
    ]
    with pytest.raises(OSError):
        await run(*stage, "true", "true", "true", "nil")
    assert await run(version, TOKEN) == "confirmed"
    assert not any(c.startswith("HAEventSync") for c in calls)
    await hass.async_stop()


def test_listener_restart_monitor(tmp_path, monkeypatch):
    from custom_components.homeassistant_grenton.rclu.listener import Endpoint

    async def monitor():
        hass = HomeAssistant(str(tmp_path))
        log = []
        calls = []
        checked = asyncio.Event()

        async def sample(hass, api, rows, catalog, token):
            calls.append(token)
            checked.set()
            return "waiting" if len(calls) == 1 else "confirmed"

        monkeypatch.setattr(
            "custom_components.homeassistant_grenton.rclu.subscriptions.sync", sample
        )

        listener = SimpleNamespace(
            hass=hass,
            settings=settings([ROW]),
            catalog=tmp_path,
            apis={HOST: SimpleNamespace(clu=SimpleNamespace(name="Bench", port=1234))},
            status=SimpleNamespace(stats={}, record=log.append),
        )
        endpoint = Endpoint(listener)
        endpoint.start_subscriptions()
        (task,) = endpoint.registrations.values()
        await asyncio.wait_for(checked.wait(), 1)
        checked.clear()
        endpoint.writers[HOST] = SimpleNamespace(close=lambda: None)
        endpoint._connection(HOST, "connected")
        await asyncio.wait_for(checked.wait(), 1)
        assert len(calls) == 2 and calls[0] == calls[1]
        assert log[-1].endswith("confirmed")
        endpoint.close()
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()
        await hass.async_stop()

    asyncio.run(monitor())
