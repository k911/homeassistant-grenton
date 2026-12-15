from abc import ABC
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cached_property
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    TypeVar,
    cast,
    get_args,
    get_origin,
)

import probatio as vol

from ..coordinator import GrentonCoordinator


@dataclass
class StepResult:
    """Result returned by a configuration step builder."""
    schema: vol.Schema
    description: str = ""
    placeholders: dict[str, str] = field(default_factory=dict)
    # Optional override for step_id, allowing schema to choose a specific id
    step_id: str | None = None
    # When true, the flow should immediately complete without showing a form
    complete: bool = False
    # Optional validation after selector validation, without adding validators
    # that Home Assistant cannot serialize into the form's UI schema.
    validator: Callable[[dict[str, Any]], dict[str, Any]] | None = None


@dataclass
class StepDefinition:
    """Configuration step definition with explicit step_id and builder."""
    step_id: str
    builder: Callable[[dict[str, Any], dict[str, Any]], StepResult]


class BaseGrentonEntityConfigurationSchema(ABC):
    """Base configuration schema for Grenton entities."""

    # Override in subclass: property that returns list of StepDefinition
    # Each step has explicit step_id and builder(current_config, accumulated_data) -> StepResult
    @property
    def steps(self) -> list[StepDefinition]:
        return []


C = TypeVar("C", bound=BaseGrentonEntityConfigurationSchema)


class ConfigurableEntity(Generic[C]):
    """Mixin to handle per-entity configuration persisted in config entry options."""

    config_category = "entities"
    reload_after_configuration = False

    # These attributes are provided by the concrete HA entity/base classes.
    coordinator: GrentonCoordinator
    hass: Any
    if TYPE_CHECKING:
        @cached_property
        def unique_id(self) -> str | None: ...

    def __init__(self: ConfigurableEntity[Any], **schema_kwargs: Any) -> None:
        self._configured: bool = False
        self._schema_kwargs: dict[str, Any] = schema_kwargs
        defaults = self.default_config()
        loaded = self._load_config(defaults)
        self._config: dict[str, Any] = loaded

    def default_config(self) -> dict[str, Any]:
        """Defaults to use when no configuration was saved."""
        schema = self._get_schema_instance()
        if schema and hasattr(schema, "defaults"):
            return schema.defaults()  # type: ignore[attr-defined]
        return {}

    async def async_prepare_configuration(self) -> None:
        """Optionally load device settings before showing the first form."""

    @property
    def configuration(self) -> dict[str, Any]:
        """Return the saved values used to initialize the editor."""
        return dict(self._config)

    @property
    def configuration_schema(self) -> BaseGrentonEntityConfigurationSchema | None:
        """Return the schema for the entity's current capabilities."""
        return self._get_schema_instance()

    def configuration_options(self) -> dict[str, Any]:
        """Merge the entity's current configuration into the entry options."""
        return self._merge_config_into_options(self.configuration)

    def build_config_schema(self, current: dict[str, Any]):
        """Return a validation schema for configuration."""
        schema = self._get_schema_instance()
        if schema and hasattr(schema, "build"):
            return schema.build(current)
        raise NotImplementedError

    def _get_schema_instance(self) -> Any | None:
        schema_cls = self._get_schema_cls()
        if schema_cls is None:
            return None
        try:
            return schema_cls(**self._schema_kwargs)  # type: ignore[call-arg]
        except Exception:
            try:
                return schema_cls()  # type: ignore[call-arg]
            except Exception:
                return None

    def _get_schema_cls(self) -> type | None:
        for base in getattr(type(self), "__orig_bases__", []):
            if get_origin(base) is ConfigurableEntity:
                args = get_args(base)
                if args and isinstance(args[0], type):
                    return args[0]
        return None

    def _config_key(self) -> str:
        if (unique_id := self.unique_id) is None:
            raise ValueError("Configurable entities require a unique ID")
        return unique_id

    def _load_config(self, defaults: dict[str, Any]) -> dict[str, Any]:
        options = cast(dict[str, Any], self.coordinator.config_entry.options) if self.coordinator.config_entry else {}
        category = cast(dict[str, Any], options.get(self.config_category, {}))
        existing = cast(dict[str, Any] | None, category.get(self._config_key()))

        if isinstance(existing, dict):
            self._configured = True
            return existing

        self._configured = False
        return defaults

    def _merge_config_into_options(self, config: dict[str, Any]) -> dict[str, Any]:
        options = dict(cast(dict[str, Any], self.coordinator.config_entry.options)) if self.coordinator.config_entry else {}
        category = dict(options.get(self.config_category, {})) if isinstance(options.get(self.config_category, {}), dict) else {}
        category[self._config_key()] = config
        options[self.config_category] = category
        return options

    async def apply_configuration(self, user_input: dict[str, Any]) -> dict[str, Any]:
        """Persist configuration and return merged options for the flow."""
        self._config = user_input
        self._configured = True
        return self._merge_config_into_options(user_input)
