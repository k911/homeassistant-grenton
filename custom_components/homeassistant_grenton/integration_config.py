"""Configuration types for Grenton integration."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

from homeassistant.config_entries import ConfigEntry

if TYPE_CHECKING:
    from homeassistant.helpers.entity import Entity

    from .coordinator import GrentonCoordinator
    from .discovery.inventory import ControllerInventory
    from .discovery.variables import CluVariableInventory
    from .entities.modules.physical_devices import NativeModule
    from .entities.widgets.devices.base import BaseGrentonDevice
    from .firmware.checks import FirmwareChecks
    from .firmware.inventory import CluProfile
    from .interface_updates import InterfaceCatalogCoordinator
    from .rclu.listener import Listener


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
    rclu_listener: Listener | None = None
    controller_inventory: ControllerInventory | None = None


type GrentonConfigEntry = ConfigEntry[RuntimeData]
