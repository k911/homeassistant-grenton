from __future__ import annotations

from typing import Literal

from ...domain.enums import GrentonUnit, GrentonValueType
from ..objects.value import GrentonObjectValueDto
from .base import GrentonWidgetDto


class GrentonWidgetValueV2Dto(GrentonWidgetDto):
    type: Literal["VALUE_V2"] = "VALUE_V2"
    label: str
    icon: str
    unit: GrentonUnit
    valueType: GrentonValueType
    precision: int
    object: GrentonObjectValueDto
