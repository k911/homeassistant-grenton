from __future__ import annotations

from pydantic import BaseModel

from ..action import GrentonActionUnionDto
from ..value import GrentonValueUnionDto


class GrentonObjectSliderDto(BaseModel):
    value: GrentonValueUnionDto
    setValueAction: GrentonActionUnionDto
    clickAction: GrentonActionUnionDto | None = None
