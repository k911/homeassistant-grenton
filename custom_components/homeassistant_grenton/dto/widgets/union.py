from __future__ import annotations

from typing import Annotated

from pydantic import Field

from .camera import GrentonWidgetCameraDto
from .contact_sensor import GrentonWidgetContactSensorDto
from .contact_sensor_double import GrentonWidgetContactSensorDoubleDto
from .dimmer_v2 import GrentonWidgetDimmerV2Dto
from .led import GrentonWidgetLedDto
from .multisensor import GrentonWidgetMultisensorDto
from .on_off import GrentonWidgetOnOffDto
from .on_off_double import GrentonWidgetOnOffDoubleDto
from .roller_shutter import GrentonWidgetRollerShutterDto
from .roller_shutter_v3 import GrentonWidgetRollerShutterV3Dto
from .scene import GrentonWidgetSceneDto
from .slider import GrentonWidgetSliderDto
from .thermostat_v2 import GrentonWidgetThermostatV2Dto
from .value_double import GrentonWidgetValueDoubleDto
from .value_v2 import GrentonWidgetValueV2Dto

# Discriminated union using the 'type' field for secure deserialization
GrentonWidgetUnionDto = Annotated[
    GrentonWidgetValueV2Dto | GrentonWidgetValueDoubleDto | GrentonWidgetOnOffDto | GrentonWidgetOnOffDoubleDto | GrentonWidgetDimmerV2Dto | GrentonWidgetLedDto | GrentonWidgetContactSensorDto | GrentonWidgetContactSensorDoubleDto | GrentonWidgetSliderDto | GrentonWidgetMultisensorDto | GrentonWidgetRollerShutterDto | GrentonWidgetRollerShutterV3Dto | GrentonWidgetCameraDto | GrentonWidgetSceneDto | GrentonWidgetThermostatV2Dto,
    Field(discriminator="type"),
]
