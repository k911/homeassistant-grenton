from __future__ import annotations

from typing import Literal

from ...domain.enums import GrentonComponentIndication
from ..action import GrentonActionUnionDto
from ..value import GrentonValueUnionDto
from .base import GrentonComponentDto


class GrentonComponentRollerShutterDto(GrentonComponentDto):
    type: Literal["BUTTON_BISTABLE"] = "BUTTON_BISTABLE"
    image: str
    state: GrentonValueUnionDto
    indication: GrentonComponentIndication
    actions: list[GrentonActionUnionDto]

