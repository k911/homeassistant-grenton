from __future__ import annotations

from typing import Literal

from ..components.contact_sensor_double import GrentonComponentContactSensorDoubleDto
from .base import GrentonWidgetDto


class GrentonWidgetContactSensorDoubleDto(GrentonWidgetDto):
    type: Literal["CONTACT_SENSOR_DOUBLE"] = "CONTACT_SENSOR_DOUBLE"
    componentLeft: GrentonComponentContactSensorDoubleDto
    componentRight: GrentonComponentContactSensorDoubleDto