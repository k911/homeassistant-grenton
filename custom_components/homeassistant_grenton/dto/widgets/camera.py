from __future__ import annotations

from typing import Literal

from ..components.camera import GrentonComponentCameraStreamDto
from .base import GrentonWidgetDto


class GrentonWidgetCameraDto(GrentonWidgetDto):
    type: Literal["CAMERA"] = "CAMERA"
    components: list[GrentonComponentCameraStreamDto]