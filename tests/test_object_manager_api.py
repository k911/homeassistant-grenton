"""Object Manager import stays bounded, typed and safe to close on failures."""

import asyncio
import base64
import io
import json
import threading
import traceback
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import pytest
from homeassistant.const import CONF_IP_ADDRESS, CONF_PIN, CONF_PORT

from custom_components.homeassistant_grenton.config_flow import GrentonConfigFlow
from custom_components.homeassistant_grenton.const import DOMAIN
from custom_components.homeassistant_grenton.domain.api.object_manager import (
    INTERFACE_REQUEST_TIMEOUT,
    GrentonObjectManagerApi,
    GrentonObjectManagerAuthError,
    GrentonObjectManagerConnectionError,
    GrentonObjectManagerDataError,
)


def interface_zip(data, *, name="mygrenton/data.json", compression=zipfile.ZIP_STORED):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        archive.writestr(name, data)
    return buffer.getvalue()


def corrupted_compressed_zip():
    raw = bytearray(interface_zip('{"name":"House"}', compression=zipfile.ZIP_DEFLATED))
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        member = archive.getinfo("mygrenton/data.json")
        data_offset = (
            member.header_offset
            + 30
            + len(member.filename.encode())
            + len(member.extra)
        )
    raw[data_offset] = (
        0xFF  # Invalid DEFLATE block, while the ZIP directory stays valid.
    )
    return bytes(raw)


def http_session(status=200, data=b""):
    response = AsyncMock(status=status)
    chunks = AsyncMock()
    chunks.__aiter__.return_value = [data]
    response.content.iter_chunked = Mock(return_value=chunks)
    context = AsyncMock()
    context.__aenter__.return_value = response
    session = Mock(closed=False, close=AsyncMock())
    session.get.return_value = context
    return session, response


def import_interface(widgets=()):
    return {
        "id": "home",
        "version": 1,
        "name": "Home",
        "icon": "home",
        "theme": "GRENTON",
        "encryption": {
            "key": base64.b64encode(b"a" * 16).decode(),
            "iv": base64.b64encode(b"b" * 16).decode(),
        },
        "clus": [],
        "pages": [
            {"name": "Home", "icon": "", "isFullscreenWidget": False, "widgets": list(widgets)}
        ],
        "pushNotifications": [],
    }


@pytest.mark.parametrize("step_id", ["user", "reconfigure"])
@pytest.mark.parametrize(
    ("pin", "expected"),
    [
        ("001234", "001234"),
        (" 00 12\u00a034\n", "001234"),
        (" \t\u00a0", None),
        ("00-1234", None),
        ("00a1234", None),
    ],
)
def test_setup_and_reconfigure_accept_grouped_numeric_pins(step_id, pin, expected):
    async def run():
        interface = import_interface([{"id": "future", "type": "UNSUPPORTED_WIDGET"}])
        entry = SimpleNamespace(
            entry_id="home-entry",
            unique_id="home",
            data={CONF_IP_ADDRESS: "192.0.2.1", CONF_PORT: "9998"},
            options={},
            update_listeners=[],
        )
        entries = SimpleNamespace(
            flow=SimpleNamespace(async_progress_by_handler=Mock(return_value=[])),
            async_entry_for_domain_unique_id=Mock(
                return_value=entry if step_id == "reconfigure" else None
            ),
            async_get_known_entry=Mock(return_value=entry),
            async_update_entry=Mock(return_value=True),
            async_schedule_reload=Mock(),
        )
        flow = GrentonConfigFlow()
        flow.hass = SimpleNamespace(config_entries=entries)
        flow.handler = DOMAIN
        flow.flow_id = "pin-test"
        flow.context = {"source": step_id, "entry_id": entry.entry_id}
        inputs = {CONF_IP_ADDRESS: "192.0.2.1", CONF_PORT: "9998", CONF_PIN: pin}
        session, _ = http_session(data=interface_zip(json.dumps(interface)))
        with patch("aiohttp.ClientSession", return_value=session) as factory:
            result = await getattr(flow, f"async_step_{step_id}")(inputs)
        if expected is None:
            assert result["type"] == "form"
            assert result["errors"] == {"base": "invalid_auth"}
            factory.assert_not_called()
            entries.async_update_entry.assert_not_called()
            return

        session.get.assert_called_once_with(
            f"http://192.0.2.1:9998/api/v1/interface/hash/{expected}"
        )
        if step_id == "user":
            assert result["type"] == "create_entry"
            saved = result["data"]
        else:
            assert result["reason"] == "reconfigure_successful"
            entries.async_schedule_reload.assert_called_once_with(entry.entry_id)
            saved = entries.async_update_entry.call_args.kwargs["data"]
        assert saved == {**inputs, CONF_PIN: expected, "interface": interface}

    asyncio.run(run())


@pytest.mark.parametrize(
    "widget",
    [
        {"id": "existing", "type": "THERMOSTAT_V2"},
        {"id": "existing", "type": "LED", "label": "Light", "icon": "", "components": []},
    ],
)
def test_reconfigure_keeps_existing_entry_when_widget_cannot_be_mapped(widget):
    async def run():
        entry = SimpleNamespace(
            entry_id="test", unique_id="home", options={}, data={"interface": import_interface()}
        )
        entries = SimpleNamespace(
            async_get_known_entry=Mock(return_value=entry),
            async_update_entry=Mock(),
            async_schedule_reload=Mock(),
        )
        flow = GrentonConfigFlow()
        flow.hass = SimpleNamespace(config_entries=entries)
        flow.handler = DOMAIN
        flow.flow_id = "reconfigure-test"
        flow.context = {"source": "reconfigure", "entry_id": entry.entry_id}
        session, _ = http_session(data=interface_zip(json.dumps(import_interface([widget]))))
        with patch("aiohttp.ClientSession", return_value=session):
            result = await flow.async_step_reconfigure(
                {CONF_IP_ADDRESS: "192.0.2.1", CONF_PORT: "9998", CONF_PIN: "1234"}
            )
        assert result["errors"] == {"base": "invalid_data"}
        entries.async_update_entry.assert_not_called()
        entries.async_schedule_reload.assert_not_called()

    asyncio.run(run())


def test_context_closes_session_and_import_parses_outside_event_loop():
    async def run():
        data = {"name": "House", "clus": []}
        session, response = http_session(data=interface_zip(json.dumps(data)))
        api = GrentonObjectManagerApi("http://192.0.2.1:9998/")
        parse = api._parse_interface_zip
        threads = []

        def parser(raw):
            threads.append(threading.get_ident())
            return parse(raw)

        with (
            patch("aiohttp.ClientSession", return_value=session) as factory,
            patch.object(api, "_parse_interface_zip", side_effect=parser),
        ):
            async with api:
                assert await api.fetch_mobile_interface("1234") == data
                assert threads == [threads[0]] and threads[0] != threading.get_ident()
                assert (
                    factory.call_args.kwargs["timeout"].total
                    == INTERFACE_REQUEST_TIMEOUT
                )
                session.get.assert_called_once_with(
                    "http://192.0.2.1:9998/api/v1/interface/hash/1234"
                )
                response.content.iter_chunked.assert_called_once_with(64 * 1024)
            session.close.assert_awaited_once()
            assert api.session is None
            with pytest.raises(RuntimeError, match="context manager"):
                await api.fetch_mobile_interface("1234")

    asyncio.run(run())


@pytest.mark.parametrize(
    "failure", [TimeoutError(), aiohttp.ClientConnectionError("URL includes PIN")]
)
def test_request_failures_become_connection_errors_and_close_session(failure):
    async def run():
        session, _ = http_session()
        session.get.return_value.__aenter__.side_effect = failure
        api = GrentonObjectManagerApi("http://192.0.2.1:9998")
        with (
            patch("aiohttp.ClientSession", return_value=session),
            pytest.raises(GrentonObjectManagerConnectionError) as caught,
        ):
            async with api:
                await api.fetch_mobile_interface("1234")
        assert "PIN" not in str(caught.value)
        assert "PIN" not in ''.join(traceback.format_exception(caught.value))
        assert api.session is None
        session.close.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize(
    "status,error",
    [(401, GrentonObjectManagerAuthError), (500, GrentonObjectManagerConnectionError)],
)
def test_http_failures_keep_error_type_and_do_not_parse_body(status, error):
    async def run():
        session, response = http_session(status=status)
        with patch("aiohttp.ClientSession", return_value=session), pytest.raises(error):
            async with GrentonObjectManagerApi("http://192.0.2.1:9998") as api:
                await api.fetch_mobile_interface("1234")
        response.content.iter_chunked.assert_not_called()
        session.close.assert_awaited_once()

    asyncio.run(run())


def test_cancelled_import_closes_session_and_nested_context_cannot_leak_it():
    async def run():
        session, response = http_session()
        started = asyncio.Event()

        async def chunks():
            started.set()
            await asyncio.Future()
            yield b""  # Make the suspended response an asynchronous iterator.

        response.content.iter_chunked.side_effect = lambda _: chunks()
        api = GrentonObjectManagerApi("http://192.0.2.1:9998")

        async def fetch():
            async with api:
                with pytest.raises(RuntimeError, match="already open"):
                    await api.__aenter__()
                await api.fetch_mobile_interface("1234")

        with patch("aiohttp.ClientSession", return_value=session) as factory:
            task = asyncio.create_task(fetch())
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            factory.assert_called_once()
        session.close.assert_awaited_once()
        assert api.session is None

    asyncio.run(run())


@pytest.mark.parametrize(
    "raw",
    [
        b"not a ZIP",
        interface_zip("{}", name="wrong.json"),
        interface_zip("[]"),
        interface_zip("null"),
        interface_zip("{"),
        interface_zip(b"\xff"),
        corrupted_compressed_zip(),
    ],
)
def test_invalid_archives_and_non_object_json_raise_data_errors(raw):
    api = GrentonObjectManagerApi("http://192.0.2.1:9998")
    with pytest.raises(GrentonObjectManagerDataError):
        api._parse_interface_zip(raw)


def test_download_limit_applies_to_streamed_body_and_closes_session():
    async def run():
        session, response = http_session()
        response.content.iter_chunked.return_value.__aiter__.return_value = [b"1234", b"5678"]
        with (
            patch("aiohttp.ClientSession", return_value=session),
            patch('custom_components.homeassistant_grenton.domain.api.object_manager.MAX_INTERFACE_ZIP_BYTES', 7),
            pytest.raises(GrentonObjectManagerDataError, match="download exceeds"),
        ):
            async with GrentonObjectManagerApi("http://192.0.2.1:9998") as api:
                await api.fetch_mobile_interface("1234")
        session.close.assert_awaited_once()
    asyncio.run(run())


def test_compressed_json_limit_is_checked_before_decompression():
    raw = interface_zip(json.dumps({'name': 'a' * 4096}), compression=zipfile.ZIP_DEFLATED)
    with (
        patch('custom_components.homeassistant_grenton.domain.api.object_manager.MAX_INTERFACE_JSON_BYTES', 100),
        patch.object(zipfile.ZipFile, 'open') as open_member,
        pytest.raises(GrentonObjectManagerDataError, match="JSON exceeds"),
    ):
        GrentonObjectManagerApi("http://192.0.2.1:9998")._parse_interface_zip(raw)
    open_member.assert_not_called()
