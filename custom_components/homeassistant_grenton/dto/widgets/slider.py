from __future__ import annotations

from typing import Literal

from ...domain.enums import GrentonUnit
from ..objects.slider import GrentonObjectSliderDto
from .base import GrentonWidgetDto


class GrentonWidgetSliderDto(GrentonWidgetDto):
    type: Literal["SLIDER"] = "SLIDER"
    label: str
    icon: str
    unit: GrentonUnit
    min: float
    max: float
    precision: int
    object: GrentonObjectSliderDto
