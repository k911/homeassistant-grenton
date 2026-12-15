from __future__ import annotations

from pydantic import BaseModel

from ..action import GrentonActionUnionDto
from ..value import GrentonValueUnionDto


class GrentonObjectContactSensorDto(BaseModel):
    value: GrentonValueUnionDto
    clickAction: GrentonActionUnionDto | None = None