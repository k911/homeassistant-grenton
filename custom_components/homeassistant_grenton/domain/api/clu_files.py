"""Read diagnostic and firmware inventory exports through the CLU management API."""

import asyncio
import json
import secrets
from collections.abc import Callable
from typing import Any

from ..cipher import GrentonCipher
from ..clu import GrentonClu
from ..device_types import CLU_GATE_HTTP, clu_device_type
from ..encryption import GrentonEncryption
from .tftp import read_tftp

INVENTORY_REFRESH = "inventory_refresh"


class ManagementProtocol(asyncio.DatagramProtocol):
    """Receive only the selected CLU's management responses as raw bytes."""

    def __init__(self, cipher: GrentonCipher, peer: tuple[str, int]):
        self.cipher = cipher
        self.peer = peer
        self.transport: asyncio.BaseTransport | None = None
        self.responses: asyncio.Queue[bytes | Exception] = asyncio.Queue(maxsize=64)

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if addr != self.peer:
            return
        decrypted = self.cipher.decrypt(data)
        if decrypted is not None and not self.responses.full():
            self.responses.put_nowait(decrypted)

    def error_received(self, exc: Exception) -> None:
        if not self.responses.full():
            self.responses.put_nowait(exc)

    def connection_lost(self, exc: Exception | None) -> None:
        self.error_received(exc or ConnectionError("CLU management socket closed"))


async def _prepare_download(
    clu: GrentonClu, encryption: GrentonEncryption, *, timeout: float, kind: str | None = None,
    allow_cached_firmware: bool = False,
) -> str | None:
    """Activate TFTP and return a refresh timeout if the caller permits fallback."""
    if not 0 < timeout <= 300:
        raise ValueError("Select a timeout in (0, 300]")
    cipher = GrentonCipher(encryption)
    peer = (clu.ip, clu.port)
    protocol = ManagementProtocol(cipher, peer)
    transport: asyncio.DatagramTransport | None = None
    refresh_error = None

    async def request(payload: bytes, accepts: Callable[[bytes], bool]) -> bytes:
        assert transport is not None
        # Every operation has its own deadline; unrelated messages cannot extend it.
        encrypted = cipher.encrypt(payload)
        if encrypted is None:
            raise ValueError("Could not encrypt the CLU management request")
        transport.sendto(encrypted)
        try:
            async with asyncio.timeout(timeout):
                while True:
                    response = await protocol.responses.get()
                    if isinstance(response, Exception):
                        raise response
                    if accepts(response):
                        return response
        except TimeoutError as error:
            operation = payload.split(b":", 1)[0].decode("ascii")
            raise TimeoutError(
                f"CLU {operation} timed out after {timeout:g}s"
            ) from error

    try:
        async with asyncio.timeout(timeout):
            transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: protocol, remote_addr=peer,
            )
        if kind == "diagnostics":
            message_id = secrets.token_hex(4).encode("ascii")
            prefix = b"resp_diagnostic_refresh:" + message_id + b":"
            response = await request(
                b"req_diagnostic_refresh:" + clu.ip.encode("ascii") + b":" + message_id,
                lambda response: response.startswith(prefix),
            )
            if response != prefix + b"SUCCESS":
                raise ValueError("CLU diagnostic refresh was unsuccessful")
        elif kind == "firmware":
            prefix = b"resp_refresh_config:" + clu.ip.encode("ascii") + b":00000000:"
            # Captured response has binary f8 ff after this header. Do not decode
            # it as UTF-8 or assign unproven success/error semantics to those bytes.
            try:
                await request(b"req_refresh_config", lambda response: response.startswith(prefix))
            except TimeoutError as error:
                if not allow_cached_firmware:
                    raise
                refresh_error = str(error)
        await request(b"req_start_ftp", lambda response: response == b"resp:OK")
    finally:
        owned = transport if transport is not None else protocol.transport
        if owned is not None:
            owned.close()
    return refresh_error


async def download_file(
    clu: GrentonClu, encryption: GrentonEncryption, path: str, *,
    timeout: float = 10, max_bytes: int = 4 * 1024 * 1024,
) -> bytes:
    """Read an existing file as bytes; no export refresh or source upload."""
    try:
        encoded = path.encode("ascii")
    except UnicodeEncodeError as error:
        raise ValueError("CLU TFTP paths must be ASCII") from error
    if not encoded or b"\0" in encoded:
        raise ValueError("Invalid CLU TFTP path")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError("Maximum download size must be a positive integer")
    await _prepare_download(clu, encryption, timeout=timeout)
    return await read_tftp(clu.ip, path, timeout=min(timeout, 3), max_bytes=max_bytes)


async def fetch_report(
    clu: GrentonClu, encryption: GrentonEncryption, kind: str, *,
    timeout: float = 10, allow_cached_firmware: bool = False,
) -> dict[str, Any]:
    """Refresh an export and download its JSON without changing firmware/source."""
    if kind not in ("diagnostics", "firmware"):
        raise ValueError("Select diagnostics or firmware")
    gate_http = clu_device_type(str(clu.serial_number)) == CLU_GATE_HTTP
    refresh_error = await _prepare_download(
        clu, encryption, timeout=timeout, kind=kind,
        allow_cached_firmware=gate_http and allow_cached_firmware,
    )
    path = "m:\\DIAGNOSTIC_PACK.JSON" if kind == "diagnostics" else "a:\\CONFIG.JSON"
    payload = await read_tftp(clu.ip, path, timeout=min(timeout, 3))
    try:
        result = json.loads(payload)
    except (ValueError, UnicodeDecodeError) as error:
        raise ValueError("CLU export is not valid JSON") from error
    if not isinstance(result, dict):
        raise ValueError("CLU export must be a JSON object")  # noqa: TRY004 - invalid wire data
    arrays = (
        ("tfbusDiagnostic", "zwaveDiagnostic")
        if kind == "diagnostics" else ("tfbusDevices", "zwaveDevices")
    )
    if str(result.get("sn")) != str(clu.serial_number):
        raise ValueError("CLU export serial does not match the selected controller")
    if not isinstance(result.get("fwVer"), str) or any(
        not isinstance(result.get(key), list)
        or any(not isinstance(device, dict) for device in result[key])
        for key in arrays
        if not gate_http or key in result
    ):
        raise ValueError("CLU export is missing firmware or device inventory fields")
    if refresh_error is not None:
        result[INVENTORY_REFRESH] = {
            "status": "unconfirmed",
            "source": "existing_config_json",
            "error": refresh_error,
        }
    return result
