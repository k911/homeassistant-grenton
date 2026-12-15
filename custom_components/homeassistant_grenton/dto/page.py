from __future__ import annotations

import logging
from typing import Any

from pydantic import (
    BaseModel,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    field_validator,
)

from .widgets.union import GrentonWidgetUnionDto

_LOGGER = logging.getLogger(__name__)

class GrentonPageDto(BaseModel):
    name: str
    icon: str
    isFullscreenWidget: bool
    widgets: list[GrentonWidgetUnionDto]
    
    @field_validator("widgets", mode="before")
    @classmethod
    def skip_unsupported_widgets(cls, v: Any, info: ValidationInfo) -> Any:
        if not isinstance(v, list):
            return v
        widget_adapter: TypeAdapter[GrentonWidgetUnionDto] = TypeAdapter(GrentonWidgetUnionDto)
        result: list[GrentonWidgetUnionDto] = []

        for item in v:
            try:
                widget: GrentonWidgetUnionDto = widget_adapter.validate_python(item)
                result.append(widget)
            except ValidationError as error:
                kind = item.get("type") if isinstance(item, dict) else None
                if isinstance(kind, str) and kind and error.errors(
                    include_input=False, include_context=False, include_url=False
                )[0]["type"] == "union_tag_invalid":
                    continue
                if info.context is not None:
                    if info.context.get("validate_widgets"):
                        raise
                    info.context["has_invalid_widgets"] = True
                _LOGGER.debug("Skipping malformed Grenton widget")

        return result
