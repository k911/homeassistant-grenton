from __future__ import annotations

from pydantic import BaseModel

from ..action import GrentonActionUnionDto
from ..value import GrentonValueUnionDto


class GrentonObjectDimmerV2Dto(BaseModel):
    value: GrentonValueUnionDto
    setValueAction: GrentonActionUnionDto
    onAction: GrentonActionUnionDto
    offAction: GrentonActionUnionDto