from __future__ import annotations

from typing import Literal

from ..objects.roller_shutter_v3 import GrentonObjectRollerShutterV3Dto
from .base import GrentonWidgetDto


class GrentonWidgetRollerShutterV3Dto(GrentonWidgetDto):
    type: Literal["ROLLER_SHUTTER_V3"] = "ROLLER_SHUTTER_V3"
    icon: str
    label: str
    object: GrentonObjectRollerShutterV3Dto
