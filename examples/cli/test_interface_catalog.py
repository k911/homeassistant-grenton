import asyncio
import io
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

import pytest

from commands import create_parser  # noqa: F401 - initializes the CLI import path
from interface_catalog import cached_catalog, update_catalog

POINTER = "device-interfaces.current"
FIRST = b"device-interfaces-1.0.72-2650.zip\r\n"
SECOND = b"device-interfaces-1.0.73-2651.zip\n"


def archive_bytes(entries):
    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        for path, content in entries.items():
            archive.writestr(path, content)
    return stream.getvalue()


def test_catalog_update_checks_pointer_and_reuses_cached_versions(tmp_path):
    async def run():
        archive = archive_bytes({
            "device-interfaces/module_din.xml": '<module name="DIN"/>',
            "device-interfaces/text-resources/device-interfaces_en.properties": "din=Input",
        })
        newer = archive_bytes({"object_timer.xml": '<object name="Timer"/>'})
        with patch("homeassistant_grenton.domain.api.interface_catalog._fetch", AsyncMock(side_effect=[
            FIRST, archive, FIRST, SECOND, newer, FIRST,
        ])) as fetch:
            first = await update_catalog(5, tmp_path)
            assert (first / "module_din.xml").is_file()
            assert (first / "text-resources" / "device-interfaces_en.properties").is_file()
            assert cached_catalog(tmp_path) == first
            assert await update_catalog(5, tmp_path) == first
            second = await update_catalog(5, tmp_path)
            assert (second / "object_timer.xml").is_file()
            assert cached_catalog(tmp_path) == second
            assert await update_catalog(5, tmp_path) == first
        assert [entry.args[1] for entry in fetch.await_args_list] == [
            POINTER, FIRST.decode().strip(), POINTER, POINTER, SECOND.decode().strip(), POINTER,
        ]

    asyncio.run(run())


@pytest.mark.parametrize("bad_archive", [
    b"Not a ZIP file",
    archive_bytes({"../../module_bad.xml": "<module/>"}),
    archive_bytes({"module_bad.xml": "<module>"}),
    archive_bytes({"readme.txt": "No descriptors"}),
])
def test_invalid_catalog_keeps_last_version_and_cleans_up(tmp_path, bad_archive):
    async def run():
        valid = archive_bytes({"module_din.xml": "<module/>"})
        with patch("homeassistant_grenton.domain.api.interface_catalog._fetch", AsyncMock(side_effect=[
            FIRST, valid, SECOND, bad_archive,
        ])):
            first = await update_catalog(5, tmp_path)
            with pytest.raises(ValueError):
                await update_catalog(5, tmp_path)
        assert cached_catalog(tmp_path) == first
        assert sorted(path.name for path in tmp_path.iterdir()) == sorted((POINTER, first.name))

    asyncio.run(run())


def test_invalid_archive_name_is_never_requested(tmp_path):
    with patch("homeassistant_grenton.domain.api.interface_catalog._fetch", AsyncMock(return_value=b"../../outside.zip")) as fetch:
        with pytest.raises(ValueError, match="Invalid interface catalog filename"):
            asyncio.run(update_catalog(5, tmp_path))
    fetch.assert_awaited_once()
    assert fetch.await_args.args[1] == POINTER
    assert cached_catalog(tmp_path) is None
