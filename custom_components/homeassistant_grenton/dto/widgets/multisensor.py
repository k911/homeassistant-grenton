from __future__ import annotations

from typing import Literal

from ..objects.multisensor import GrentonObjectMultisensorDto
from .base import GrentonWidgetDto


class GrentonWidgetMultisensorDto(GrentonWidgetDto):
    type: Literal["MULTISENSOR"] = "MULTISENSOR"
    label: str
    icon: str
    labelVisible: bool
    objectAirCo2: GrentonObjectMultisensorDto
    objectSound: GrentonObjectMultisensorDto
    objectAirVoc: GrentonObjectMultisensorDto
    objectLight: GrentonObjectMultisensorDto
    objectPressure: GrentonObjectMultisensorDto
    objectHumidity: GrentonObjectMultisensorDto
    objectTemperature: GrentonObjectMultisensorDto
