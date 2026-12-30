"""Uptime-based restart observations for Home Assistant's logs and sensors."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Literal, TypedDict

from .const import DOMAIN
from .domain.device_types import attribute_index
from .state import GrentonCluStateAttributeKey

_LOGGER = logging.getLogger(__name__)
FETCH_ALLOWANCE = 5


def clu_restart_signal(entry_id: str) -> str:
    return f"{DOMAIN}_clu_restart_{entry_id}"


@dataclass
class RestartRecord:
    boot_time: datetime | None = None
    detected_at: datetime | None = None
    previous_uptime: int | None = None
    uptime: int | None = None


class RestartDiagnostics(TypedDict):
    boot_time: str | None
    detected_at: str | None
    previous_uptime_seconds: int | None
    uptime_at_detection_seconds: int | None
    evidence: Literal["uptime_drop", "recent_boot_after_startup"] | None


class UptimeDiagnostics(TypedDict):
    seconds: int | None
    observed_at: str | None
    status: Literal["fresh", "stale", "unavailable"]
    restart: RestartDiagnostics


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

    def __init__(
        self, clus, intervals, on_restart: Callable[[str], None] | None = None
    ):
        self.clus = {clu.id: clu for clu in clus}
        self.intervals = intervals
        self._on_restart = on_restart
        self.records = {clu.id: RestartRecord() for clu in clus}
        self.last_uptime: dict[str, int] = {}
        self._last_observed: dict[str, tuple[float, datetime]] = {}

    def diagnostics(self, clu_id: str) -> UptimeDiagnostics:
        """Return the last observed uptime and any restart derived from it."""
        status: Literal["fresh", "stale", "unavailable"] = "unavailable"
        observed_at = None
        if (sample := self._last_observed.get(clu_id)) is not None:
            stamp, observed = sample
            observed_at = observed.isoformat()
            status = "fresh" if monotonic() - stamp < 2 * self.intervals[clu_id] else "stale"

        record = self.records.get(clu_id, RestartRecord())
        evidence: Literal["uptime_drop", "recent_boot_after_startup"] | None = None
        if record.detected_at is not None:
            evidence = "uptime_drop" if record.previous_uptime is not None else "recent_boot_after_startup"

        return {
            "seconds": self.last_uptime.get(clu_id),
            "observed_at": observed_at,
            "status": status,
            "restart": {
                "boot_time": record.boot_time.isoformat() if record.boot_time else None,
                "detected_at": record.detected_at.isoformat() if record.detected_at else None,
                "previous_uptime_seconds": record.previous_uptime,
                "uptime_at_detection_seconds": record.uptime,
                "evidence": evidence,
            },
        }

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
        now = datetime.now(UTC)
        try:
            boot = now - timedelta(seconds=seconds)
        except OverflowError:
            return
        self.last_uptime[clu_id] = seconds
        self._last_observed[clu_id] = monotonic(), now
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
        if previous is not None and self._on_restart is not None:
            self._on_restart(clu_id)
