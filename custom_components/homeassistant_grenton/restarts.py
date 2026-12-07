"""Uptime-based restart observations for Home Assistant's logs and sensors."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .domain.device_types import attribute_index
from .state import GrentonCluStateAttributeKey

_LOGGER = logging.getLogger(__name__)
FETCH_ALLOWANCE = 5


@dataclass
class RestartRecord:
    boot_time: datetime | None = None
    detected_at: datetime | None = None
    previous_uptime: int | None = None
    uptime: int | None = None


def _uptime(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        result = int(value)
    except (ValueError, OverflowError):
        return None
    if result < 0 or (isinstance(value, float) and result != value):
        return None
    return result


class CluRestartMonitor:
    """Keep uptime baselines and restart observations in memory."""

    def __init__(self, clus, intervals):
        self.clus = {clu.id: clu for clu in clus}
        self.intervals = intervals
        self.records = {clu.id: RestartRecord() for clu in clus}
        self.last_uptime: dict[str, int] = {}

    def observe(self, clu_id: str, keys, values) -> None:
        clu = self.clus[clu_id]
        index = attribute_index(clu.device_type, "Uptime")
        for key, value in zip(keys, values):
            if (
                isinstance(key, GrentonCluStateAttributeKey)
                and key.object_name == clu.object_name
                and key.name == index
                and (seconds := _uptime(value)) is not None
            ):
                self._observe_uptime(clu_id, seconds)

    def _observe_uptime(self, clu_id: str, seconds: int) -> None:
        previous = self.last_uptime.get(clu_id)
        self.last_uptime[clu_id] = seconds
        now = datetime.now(UTC)
        try:
            boot = now - timedelta(seconds=seconds)
        except OverflowError:
            # Invalid huge values must not poison the last good baseline.
            if previous is None:
                self.last_uptime.pop(clu_id, None)
            else:
                self.last_uptime[clu_id] = previous
            return
        record = self.records[clu_id]
        if previous is None:
            record.boot_time = boot
            if seconds > self.intervals[clu_id] + FETCH_ALLOWANCE:
                return
        elif seconds >= previous:
            return
        record = RestartRecord(
            boot_time=boot,
            detected_at=now,
            previous_uptime=previous,
            uptime=seconds,
        )
        self.records[clu_id] = record
        clu = self.clus[clu_id]
        _LOGGER.warning(
            "[%s] %s detected from uptime: previous=%s, current=%ds; estimated boot=%s",
            clu.name,
            "Recent CLU restart" if previous is None else "CLU restart",
            previous,
            seconds,
            boot.isoformat(),
        )
