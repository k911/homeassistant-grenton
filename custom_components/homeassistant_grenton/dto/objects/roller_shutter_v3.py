from __future__ import annotations

from pydantic import BaseModel

from ..action import GrentonActionUnionDto
from ..value import GrentonValueUnionDto


class GrentonObjectRollerShutterV3Dto(BaseModel):
    state: GrentonValueUnionDto
    up: GrentonValueUnionDto | None = None
    down: GrentonValueUnionDto | None = None
    loadCurrent: GrentonValueUnionDto | None = None
    overcurrent: GrentonValueUnionDto | None = None
    voltageType: GrentonValueUnionDto | None = None
    position: GrentonValueUnionDto
    lamelPosition: GrentonValueUnionDto
    lamelMoveTimeout: GrentonValueUnionDto | None = None
    distributedLogicGroup: GrentonValueUnionDto | None = None
    reversePosition: GrentonValueUnionDto | None = None
    blindsUpMaxTime: GrentonValueUnionDto | None = None
    blindsDownMaxTime: GrentonValueUnionDto | None = None
    mechanicalOffset: GrentonValueUnionDto | None = None
    # Legacy shared travel time (attribute 9), fallback when per-direction times are zero.
    maxTime: GrentonValueUnionDto | None = None
    setPositionAction: GrentonActionUnionDto
    setLamelPositionAction: GrentonActionUnionDto
    calibrationAction: GrentonActionUnionDto | None = None
    setBlindsMaxTimeAction: GrentonActionUnionDto | None = None
    setLamelMoveTimeoutAction: GrentonActionUnionDto | None = None
    moveUpAction: GrentonActionUnionDto
    moveDownAction: GrentonActionUnionDto
    startAction: GrentonActionUnionDto
    stopAction: GrentonActionUnionDto | None = None
    holdAction: GrentonActionUnionDto | None = None
    holdUpAction: GrentonActionUnionDto | None = None
    holdDownAction: GrentonActionUnionDto | None = None
    setRollerBlockedAction: GrentonActionUnionDto
    lamelStartAction: GrentonActionUnionDto | None = None
    setMechanicalOffsetAction: GrentonActionUnionDto | None = None
    setBlindsUpMaxTimeAction: GrentonActionUnionDto | None = None
    setBlindsDownMaxTimeAction: GrentonActionUnionDto | None = None
