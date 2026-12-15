from __future__ import annotations

from typing import Literal

from ..components.led import GrentonComponentLedUnionDto
from .base import GrentonWidgetDto


class GrentonWidgetLedDto(GrentonWidgetDto):
    type: Literal["LED"] = "LED"
    components: list[GrentonComponentLedUnionDto]