"""Protocol regressions for reconnect races, report validation and batching."""

import asyncio
import logging
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError
from test_clu_lifecycle import fixture
from test_clu_protocol_lifecycle import socket_factory, tick

from custom_components.homeassistant_grenton.domain.action import GrentonActionAttribute, GrentonActionScript
from custom_components.homeassistant_grenton.domain.api.clu import GrentonCluApiProtocol
from custom_components.homeassistant_grenton.domain.api.clu_messages import (
    GrentonCluApiActionRequest,
    GrentonCluApiClientReportNotification,
    GrentonCluApiPingRequest,
)
from custom_components.homeassistant_grenton.domain.enums import GrentonActionEventType
from custom_components.homeassistant_grenton.entities.widgets.led import GrentonEntityLed
from custom_components.homeassistant_grenton.domain.state_object import GrentonAttributeValueObject, GrentonVariableValueObject
from custom_components.homeassistant_grenton.state import (
    MISSING_STATE,
    GrentonCluStateVariableKey,
)


def test_debug_logging_omits_request_and_reply_payloads(tmp_path, caplog):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        sockets = []
        try:
            with socket_factory(api, sockets, reply=False):
                assert await api.connect()
                request = GrentonCluApiActionRequest('Example("private-write")')
                protocol = api.protocol
                task = asyncio.create_task(protocol.send_request(request))
                await tick()
                assert sockets[0].sent[0][0] == request.raw
                response = f"resp:192.0.2.1:{request.msg_id}:private-reply"
                protocol._process_response(response)
                assert await task == response
        finally:
            await coord.async_shutdown()
            await hass.async_stop()

    with caplog.at_level(logging.DEBUG):
        asyncio.run(run())
    assert "Sent GrentonCluApiActionRequest" in caplog.text
    assert "Received CLU reply" in caplog.text
    assert "private-write" not in caplog.text
    assert "private-reply" not in caplog.text


def test_failed_action_omits_arguments_and_exception_text(tmp_path, caplog):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        action = GrentonActionScript(
            "clu1", "Example", GrentonActionEventType.ON, '"private-argument"'
        )
        try:
            with patch.object(api, "execute_action", return_value=False):
                await coord.execute_action(action, raise_on_error=False)
            with patch.object(
                api, "execute_action", side_effect=ValueError("private-error")
            ):
                await coord.execute_action(action, raise_on_error=False)
                with pytest.raises(
                    HomeAssistantError, match="Could not execute action"
                ) as failure:
                    await coord.execute_action(action)
            assert "private-error" not in str(failure.value)
            assert failure.value.__suppress_context__
        finally:
            await coord.async_shutdown()
            await hass.async_stop()

    asyncio.run(run())
    assert "Action execution failed" in caplog.text
    assert "Error executing action (ValueError)" in caplog.text
    assert "private-argument" not in caplog.text
    assert "private-error" not in caplog.text


def test_led_widgets_sharing_a_target_serialize_writes(tmp_path):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        state = GrentonAttributeValueObject("clu1", "LED1", "0")
        power_on = GrentonActionAttribute("clu1", "LED1", GrentonActionEventType.ON, "1", "0")
        hue, saturation, brightness = [replace(power_on, index=str(i)) for i in range(1, 4)]
        args = (
            "LED", state, power_on, replace(power_on, value="0"),
            hue, replace(state, index="1"), (0, 360),
            saturation, replace(state, index="2"), (0, 100),
            brightness, replace(state, index="3"), (0, 255),
        )
        first = GrentonEntityLed(coord, "first", *args)
        second = GrentonEntityLed(coord, "second", *args)
        sent = []

        async def send(action):
            sent.append((action.index, action.value))
            await asyncio.sleep(0)
            return True

        try:
            with patch.object(api, "execute_action", side_effect=send):
                turn_on = asyncio.create_task(first.async_turn_on(hs_color=(45, 50)))
                await tick()
                await asyncio.gather(turn_on, second.async_turn_off())
            assert sent == [("1", "45.0"), ("2", "50.0"), ("0", "1"), ("0", "0")]
            assert hue.value == saturation.value == "1"
            with (
                patch.object(api, "execute_action", return_value=False) as send,
                pytest.raises(HomeAssistantError, match="did not confirm"),
            ):
                await first.async_turn_on(hs_color=(45, 50))
            send.assert_awaited_once()
        finally:
            await coord.async_shutdown()
            await hass.async_stop()

    asyncio.run(run())


def test_quoted_text_and_nil_are_distinct_for_a_shared_binding(tmp_path):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        scalar = GrentonVariableValueObject("clu1", "", "sample")
        text = replace(scalar, preserve_text=True)
        coord.register_component_state(scalar)
        coord.register_component_state(text)
        keys = [GrentonCluStateVariableKey("sample")]
        try:
            for token, expected_text, expected_scalar in (
                ('"00123"', "00123", 123), ('"nil"', "nil", None), ("nil", None, None),
            ):
                wire = f"resp:192.0.2.1:00000000:clientReport:1:{{{token}}}"
                report = GrentonCluApiClientReportNotification(wire, keys, api.clu, api.text_value_keys)
                await coord._process_report("clu1", keys, report.values)
                assert coord.get_value_for_component(text) == expected_text
                assert coord.get_value_for_component(scalar) == expected_scalar
        finally:
            await coord.async_shutdown()
            await hass.async_stop()

    asyncio.run(run())


def test_disconnect_detaches_old_sockets_before_waiting_for_callbacks(tmp_path):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        sockets = []
        with socket_factory(api, sockets):
            await api.connect()
            await api.register_component_states([GrentonCluStateVariableKey("a")])
            old_main, listener = api.transport, api.report_protocol
            started, release = asyncio.Event(), asyncio.Event()

            async def report(keys, values):
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    await release.wait()

            api.on_subscription_report = report
            listener._process_response("resp:192.0.2.1:00000000:clientReport:1:{1}")
            await started.wait()
            shutdown = asyncio.create_task(api.disconnect())
            await tick()
            try:
                assert not await api.connect()
            finally:
                release.set()
                await shutdown
            assert await api.connect()
            new_main = api.transport
            assert new_main is not old_main and old_main.closed
            assert not new_main.closed and await api.ping()
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


def test_old_registration_cannot_open_more_sockets_after_reconnect(tmp_path):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        sockets = []
        started, release = asyncio.Event(), asyncio.Event()
        with socket_factory(api, sockets):
            original_create = asyncio.get_running_loop().create_datagram_endpoint

            async def create(factory, **kwargs):
                result = await original_create(factory, **kwargs)
                if len(sockets) == 1:
                    started.set()
                    await release.wait()
                return result

            with patch.object(
                asyncio.get_running_loop(),
                "create_datagram_endpoint",
                side_effect=create,
            ):
                keys = [GrentonCluStateVariableKey(str(i)) for i in range(31)]
                registration = asyncio.create_task(api.register_component_states(keys))
                await started.wait()
                await api.disconnect()
                release.set()
                result = await asyncio.wait_for(registration, 0.5)
                assert result is None or result == [MISSING_STATE] * len(keys)
                assert await api.connect()
                assert len(sockets) == 2
                assert not api._groups
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


def test_poll_discards_a_reply_from_before_disconnect_and_reconnect(tmp_path):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        sockets = []
        with socket_factory(api, sockets):
            await api.connect()
            started, release = asyncio.Event(), asyncio.Event()

            async def read(request):
                started.set()
                await release.wait()
                return f"resp:192.0.2.1:{request.msg_id}:values:{{99}}"

            with patch.object(api.protocol, "send_request", side_effect=read):
                task = asyncio.create_task(
                    api.poll_component_states([GrentonCluStateVariableKey("a")])
                )
                await started.wait()
                await api.disconnect()
                await api.connect()
                release.set()
                assert await task == [MISSING_STATE]
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


def test_reordered_and_duplicate_keys_reuse_existing_subscription_groups(tmp_path):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        sockets = []
        keys = [GrentonCluStateVariableKey(str(i)) for i in range(31)]
        with socket_factory(api, sockets):
            await api.connect()
            assert await api.register_component_states(keys) == [1] * 31
            endpoints = api._groups.copy()
            assert (
                await api.register_component_states([*reversed(keys), keys[0]])
                == [1] * 32
            )
            assert api._groups == endpoints
            assert len(sockets) == 2
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


@pytest.mark.parametrize(
    "payload", ["clientReport:bad:{}", "clientReport:0:bad", "clientReport:-1:{}"]
)
def test_malformed_empty_reports_do_not_refresh_health_or_reach_consumer(
    tmp_path, payload
):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        protocol = GrentonCluApiProtocol(api)
        protocol.subscription_callback = AsyncMock()
        protocol._process_response(f"resp:192.0.2.1:00000000:{payload}")
        await tick()
        protocol.subscription_callback.assert_not_awaited()
        assert api.health.last_seen is None
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


def test_non_response_with_matching_id_cannot_finish_request(tmp_path):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        with socket_factory(api, [], reply=False):
            await api.connect()
            task = asyncio.create_task(
                api.protocol.send_request(GrentonCluApiPingRequest("12345678"))
            )
            await tick()
            api.protocol._process_response("req:192.0.2.1:12345678:fake")
            await tick()
            assert not task.done() and api.health.last_seen is None
            api.protocol._process_response("resp:192.0.2.1:12345678:pong")
            assert (await task).endswith(":pong")
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


def test_cancelled_disconnect_still_closes_control_and_shared_listener(tmp_path):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        sockets = []
        started, cancelling, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def report(keys, values):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelling.set()
                await release.wait()

        with socket_factory(api, sockets):
            await api.connect()
            await api.register_component_states(
                [GrentonCluStateVariableKey(str(i)) for i in range(31)]
            )
            api.on_subscription_report = report
            api.report_protocol._process_response(
                "resp:192.0.2.1:00000000:clientReport:1:{" + ",".join(["1"] * 30) + "}"
            )
            await started.wait()
            shutdown = asyncio.create_task(api.disconnect())
            await cancelling.wait()
            assert all(socket.closed for socket in sockets)
            shutdown.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await shutdown
            assert not api._groups
            assert (
                api.transport
                is api.protocol
                is api.report_transport
                is api.report_protocol
                is None
            )
            await tick()
            assert all(not socket.protocol._report_tasks for socket in sockets)
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


def test_report_consumer_can_initiate_disconnect_without_deadlocking(tmp_path):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        sockets, finished = [], asyncio.Event()

        async def report(keys, values):
            await api.disconnect()
            finished.set()

        with socket_factory(api, sockets):
            await api.connect()
            await api.register_component_states([GrentonCluStateVariableKey("a")])
            api.on_subscription_report = report
            sockets[1].protocol._process_response(
                "resp:192.0.2.1:00000000:clientReport:1:{1}"
            )
            await asyncio.wait_for(finished.wait(), 0.5)
            assert all(socket.closed for socket in sockets)
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


def test_failed_registration_does_not_abort_healthy_groups_or_create_sockets(tmp_path):
    async def run():
        from custom_components.homeassistant_grenton.domain.api.clu_messages import (
            GrentonCluApiClientRegisterRequest,
        )

        hass, _, coord, api = await fixture(tmp_path)
        keys = [GrentonCluStateVariableKey(str(i)) for i in range(31)]
        sockets = []
        with socket_factory(api, sockets):
            await api.connect()
            send = api.protocol.send_request
            failed = False

            async def send_with_failure(request):
                nonlocal failed
                if (
                    isinstance(request, GrentonCluApiClientRegisterRequest)
                    and not failed
                ):
                    failed = True
                    return None
                return await send(request)

            with patch.object(
                api.protocol, "send_request", side_effect=send_with_failure
            ):
                assert await api.register_component_states(keys) == [
                    MISSING_STATE
                ] * 30 + [1]
            first, healthy = api._groups
            assert not first.confirmed and healthy.confirmed
            assert await api.register_component_states(keys) == [1] * 31
            assert api._groups[1] is healthy
            assert len(sockets) == 2
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


def test_changing_large_value_policy_rebuilds_with_the_value_isolated(tmp_path):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        keys = [GrentonCluStateVariableKey("a"), GrentonCluStateVariableKey("schedule")]
        sockets = []
        with socket_factory(api, sockets):
            await api.connect()
            assert await api.register_component_states(keys) == [1, 1]
            api.large_value_keys.add(keys[1])
            assert await api.register_component_states(keys) == [1, 1]
            assert [endpoint.keys for endpoint in api._groups] == [
                [keys[0]],
                [keys[1]],
            ]
            assert not sockets[1].closed
            api.protocol.send_request = AsyncMock(
                return_value="resp:192.0.2.1:abcd:values:{7}"
            )
            assert await api.poll_component_states([keys[0], keys[0]]) == [7, 7]
            api.protocol.send_request.assert_awaited_once()
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


@pytest.mark.parametrize("report_subscription_id", [0, 1, 7])
def test_matched_read_reply_must_echo_subscription_id_independently_of_report_port(
    tmp_path, caplog, report_subscription_id
):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        sockets = []
        key = GrentonCluStateVariableKey("temperature")
        process = GrentonCluApiProtocol._process_response

        def incoming(protocol, wire):
            if ":clientReport:" in wire:
                parts = wire.split(":", 5)
                parts[4] = str(report_subscription_id)
                wire = ":".join(parts)
            process(protocol, wire)

        with (
            socket_factory(api, sockets),
            patch.object(GrentonCluApiProtocol, "_process_response", incoming),
        ):
            await api.connect()
            expected = [1] if report_subscription_id == 1 else [MISSING_STATE]
            assert await api.register_component_states([key]) == expected
            assert await api.register_component_states([key]) == expected
            assert len(sockets) == 2
            requests = [
                raw
                for socket in sockets
                for raw, _ in socket.sent
                if "clientRegister" in raw
            ]
            assert len(requests) == 2
            # The report echoes the third argument, not the destination port.
            assert all(
                ",1,{" in raw and 'clientRegister("127.0.0.1",' in raw
                for raw in requests
            )
            if report_subscription_id == 1:
                assert "Invalid subscription registration reply" not in caplog.text
            else:
                assert "Invalid subscription registration reply for ID 1" in caplog.text
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())


def test_fetch_reply_does_not_bypass_peer_socket_or_message_correlation(
    tmp_path,
):
    async def run():
        hass, _, coord, api = await fixture(tmp_path)
        sockets = []
        with socket_factory(api, sockets, reply=False):
            await api.connect()
            protocol = api.protocol
            read = asyncio.create_task(
                api.poll_component_states([GrentonCluStateVariableKey("a")])
            )
            await tick()
            message_id = next(iter(protocol._pending))
            wire = f"resp:{api.clu.ip}:{message_id}:values:{{42}}".encode()
            peer = (api.clu.ip, api.clu.port)
            protocol.datagram_received(wire, ("192.0.2.99", api.clu.port))
            protocol.datagram_received(wire, (api.clu.ip, api.clu.port + 1))
            protocol.datagram_received(
                f"resp:{api.clu.ip}:unmatched:values:{{99}}".encode(), peer
            )
            protocol.datagram_received(
                f"resp:{api.clu.ip}:00000000:clientReport:7:{{99}}".encode(), peer
            )
            other_socket = GrentonCluApiProtocol(api)
            other_socket.datagram_received(wire, peer)
            await tick()
            assert not read.done() and message_id in protocol._pending
            protocol.datagram_received(wire, peer)
            assert await read == [42]
        await coord.async_shutdown()
        await hass.async_stop()

    asyncio.run(run())
