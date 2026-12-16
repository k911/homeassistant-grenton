from __future__ import annotations

from typing import Literal

from ..components.roller_shutter import GrentonComponentRollerShutterDto
from .base import GrentonWidgetDto


class GrentonWidgetRollerShutterDto(GrentonWidgetDto):
    type: Literal["ROLLER_SHUTTER"] = "ROLLER_SHUTTER"
    components: list[GrentonComponentRollerShutterDto]
