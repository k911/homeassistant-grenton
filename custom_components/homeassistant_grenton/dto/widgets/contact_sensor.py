from __future__ import annotations

from typing import Literal

from ..objects.contact_sensor import GrentonObjectContactSensorDto
from .base import GrentonWidgetDto


class GrentonWidgetContactSensorDto(GrentonWidgetDto):
    type: Literal["CONTACT_SENSOR"] = "CONTACT_SENSOR"
    label: str
    icon: str
    onIndication: str
    offIndication: str
    reverseState: bool
    object: GrentonObjectContactSensorDto