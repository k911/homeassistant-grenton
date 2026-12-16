from __future__ import annotations

from pydantic import BaseModel

from ...domain.enums import GrentonUnit, GrentonValueType
from ..objects.value import GrentonObjectValueDto


class GrentonComponentValueDoubleDto(BaseModel):
    label: str
    icon: str
    unit: GrentonUnit
    valueType: GrentonValueType
    precision: int
    object: GrentonObjectValueDto
