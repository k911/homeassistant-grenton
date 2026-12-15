from __future__ import annotations

from pydantic import BaseModel

from ..domain.enums import GrentonTheme
from .clu import GrentonCluDto
from .encryption import GrentonEncryptionDto
from .page import GrentonPageDto
from .push_notification import GrentonPushNotificationDto


class GrentonMobileInterfaceDto(BaseModel):
    id: str
    version: int
    name: str
    icon: str
    theme: GrentonTheme
    encryption: GrentonEncryptionDto
    clus: list[GrentonCluDto]
    pages: list[GrentonPageDto]
    pushNotifications: list[GrentonPushNotificationDto]
