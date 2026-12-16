"""Configuration for catalog checks and scheduled controller inventory reads."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import time
from typing import Any

from homeassistant.helpers import config_validation as cv

CONF_FIRMWARE_SCHEDULE = "firmware_schedule"
CONF_CATALOG_INTERVAL = "catalog_interval"
CONF_INVENTORY_INTERVAL = "inventory_interval"
CONF_INVENTORY_DAY = "inventory_day"
CONF_INVENTORY_TIME = "inventory_time"
CATALOG_INTERVALS = {"off": 0, "8_hours": 8, "daily": 24}
INVENTORY_INTERVALS = ("off", "daily", "weekly")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


@dataclass(frozen=True)
class FirmwareSchedule:
    catalog_hours: int
    inventory_interval: str
    weekday: int
    refresh_time: time

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> FirmwareSchedule:
        settings = options.get(CONF_FIRMWARE_SCHEDULE, {})
        return cls(
            CATALOG_INTERVALS[settings.get(CONF_CATALOG_INTERVAL, "daily")],
            settings.get(CONF_INVENTORY_INTERVAL, "weekly"),
            WEEKDAYS.index(settings.get(CONF_INVENTORY_DAY, "sunday")),
            cv.time(settings.get(CONF_INVENTORY_TIME, "04:00:00")),
        )
