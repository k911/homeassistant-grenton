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
    from .interface_updates import InterfaceCatalogCoordinator
    from .physical_entities import NativeModule
    from .variable_inventory import CluVariableInventory
    from homeassistant.helpers.entity import Entity


class GrentonConfigEntryData(TypedDict):
    """Type definition for config entry data."""

    ip_address: str
    port: int
    pin: str
    interface: dict[str, Any]
    clu_inventory: NotRequired[dict[str, CluProfile]]
    clu_variable_inventory: NotRequired[dict[str, CluVariableInventory]]


@dataclass
class RuntimeData:
    """Runtime data stored in config entry."""

    coordinator: GrentonCoordinator
    devices: list[BaseGrentonDevice]
    clu_entities: list[Entity] = field(default_factory=list)
    firmware_checks: FirmwareChecks | None = None
    physical_entities: list[Entity] = field(default_factory=list)
    native_modules: dict[str, NativeModule] = field(default_factory=dict)
    interface_catalog: InterfaceCatalogCoordinator | None = None


type GrentonConfigEntry = ConfigEntry[RuntimeData]
