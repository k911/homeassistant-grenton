from __future__ import annotations

from typing import Literal

from ..action import GrentonActionUnionDto
from .base import GrentonComponentDto


class GrentonComponentButtonMonostableDto(GrentonComponentDto):
    type: Literal["BUTTON_MONOSTABLE"] = "BUTTON_MONOSTABLE"
    actions: list[GrentonActionUnionDto]
