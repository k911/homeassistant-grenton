from __future__ import annotations

from typing import Literal

from ..components.button_monostable import GrentonComponentButtonMonostableDto
from .base import GrentonWidgetDto


class GrentonWidgetSceneDto(GrentonWidgetDto):
    type: Literal["SCENE"] = "SCENE"
    components: list[GrentonComponentButtonMonostableDto]
