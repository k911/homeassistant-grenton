from __future__ import annotations

from typing import Literal

from ..components.value_double import GrentonComponentValueDoubleDto
from .base import GrentonWidgetDto


class GrentonWidgetValueDoubleDto(GrentonWidgetDto):
    type: Literal["VALUE_DOUBLE"] = "VALUE_DOUBLE"
    componentLeft: GrentonComponentValueDoubleDto
    componentRight: GrentonComponentValueDoubleDto