"""Configuration types for Grenton integration."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

from homeassistant.config_entries import ConfigEntry

if TYPE_CHECKING:
    from .coordinator import GrentonCoordinator
    from .domain.devices.base import BaseGrentonDevice
    from .firmware import FirmwareChecks
    from .firmware_inventory import CluProfile
    from homeassistant.helpers.entity import Entity


class GrentonConfigEntryData(TypedDict):
    """Type definition for config entry data."""

    ip_address: str
    port: int
    pin: str
    interface: dict[str, Any]
    clu_inventory: NotRequired[dict[str, CluProfile]]


@dataclass
class RuntimeData:
    """Runtime data stored in config entry."""

    coordinator: GrentonCoordinator
    devices: list[BaseGrentonDevice]
    clu_entities: list[Entity] = field(default_factory=list)
    firmware_checks: FirmwareChecks | None = None


type GrentonConfigEntry = ConfigEntry[RuntimeData]
