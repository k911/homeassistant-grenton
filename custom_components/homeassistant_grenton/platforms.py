"""Connect Home Assistant platforms to the entity classes they register."""

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.button import ButtonEntity
from homeassistant.components.camera import Camera
from homeassistant.components.climate import ClimateEntity
from homeassistant.components.cover import CoverEntity
from homeassistant.components.light import LightEntity
from homeassistant.components.number import NumberEntity
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.update import UpdateEntity
from homeassistant.const import Platform
from homeassistant.helpers.entity import Entity

PLATFORM_ENTITY_TYPES: dict[Platform, type[Entity]] = {
    Platform.SWITCH: SwitchEntity,
    Platform.SENSOR: SensorEntity,
    Platform.LIGHT: LightEntity,
    Platform.BINARY_SENSOR: BinarySensorEntity,
    Platform.BUTTON: ButtonEntity,
    Platform.NUMBER: NumberEntity,
    Platform.COVER: CoverEntity,
    Platform.CAMERA: Camera,
    Platform.CLIMATE: ClimateEntity,
    Platform.UPDATE: UpdateEntity,
    Platform.SELECT: SelectEntity,
}
PLATFORMS = tuple(PLATFORM_ENTITY_TYPES)


def entity_domain(entity: Entity) -> Platform | None:
    return next(
        (platform for platform, cls in PLATFORM_ENTITY_TYPES.items() if isinstance(entity, cls)),
        None,
    )
