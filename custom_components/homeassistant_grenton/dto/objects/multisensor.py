from __future__ import annotations

from pydantic import BaseModel

from ..value import GrentonValueUnionDto


class GrentonObjectMultisensorDto(BaseModel):
    value: GrentonValueUnionDto
    minValue: GrentonValueUnionDto | None = None
    maxValue: GrentonValueUnionDto | None = None
    threshold: GrentonValueUnionDto | None = None
    sensitivity: GrentonValueUnionDto | None = None