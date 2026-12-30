"""Home Assistant options for the Z-Wave RCLU listener and its allowlists."""

import asyncio
import re
from collections import defaultdict
from copy import deepcopy
from typing import Any

import probatio as vol
from homeassistant.config_entries import (
    ConfigFlowContext,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    selector as sel,
)
from homeassistant.helpers.service import async_get_cached_service_description

from ..const import DOMAIN
from ..domain.device_types import CLU_Z_WAVE
from ..flow_cancel import GrentonFormCancel
from ..frontend import async_register_scene_editor
from .config import (
    DEFAULTS,
    SETTINGS,
    SUBSCRIPTION_ROWS,
    UI_SETTINGS,
    editable_options,
    effective,
    zwave_names,
)
from .entities import LibraryVersion
from .inventory import async_event_inventory
from .protocol import read_value
from .subscriptions import EventObject, bindings


def _select(labels: dict[str, str], *, multiple=False, checkboxes=False):
    return sel.SelectSelector(
        sel.SelectSelectorConfig(
            options=[sel.SelectOptionDict(value=k, label=v) for k, v in labels.items()],
            multiple=multiple,
            mode=sel.SelectSelectorMode.LIST if checkboxes else sel.SelectSelectorMode.DROPDOWN,
        )
    )


def _alias(name: str, used: set[str]) -> str:
    base = re.sub(r"[^a-zA-Z0-9_]", "_", name)
    if not base or base[0].isdigit():
        base = "ha_" + base
    candidate = base[:32]
    i = 1
    while candidate in used:
        i += 1
        suffix = f"_{i}"
        candidate = base[: 32 - len(suffix)] + suffix
    used.add(candidate)
    return candidate


def _lines(lines) -> str:
    return "\n\n".join(f"- {line}" for line in lines) or "—"


def _target(row: dict) -> str:
    if "script" in row:
        args = ", ".join(row.get("arguments", []))
        response = " → " + row["response_key"] if "response_key" in row else ""
        return f"{row['script']}({args}){response}"
    attr = row.get("attribute")
    return row["entity_id"] + (f" · {attr}" if attr else "")


@sel.SELECTORS.register("grenton_rclu_events")
class GrentonRcluEventsSelector(sel.Selector):
    """Edit devices and their events as one draft inside Home Assistant's form."""

    selector_type = "grenton_rclu_events"
    CONFIG_SCHEMA = vol.Schema({vol.Required("devices"): [dict]})

    def __call__(self, data: Any) -> list[dict[str, Any]]:
        return SUBSCRIPTION_ROWS(data)


@sel.SELECTORS.register("grenton_rclu_shares")
class GrentonRcluSharesSelector(sel.Selector):
    """List the current aliases and accept an explicit action."""

    selector_type = "grenton_rclu_shares"
    CONFIG_SCHEMA = vol.Schema(
        {
            vol.Required("kind"): vol.In(("entities", "scripts")),
            vol.Required("rows"): [
                {
                    vol.Required("alias"): str,
                    vol.Required("target"): str,
                    vol.Required("locked"): bool,
                }
            ],
        }
    )
    _ACTION_SCHEMA = vol.Any(
        {vol.Required("action"): "add"},
        {vol.Required("action"): vol.In(("edit", "remove")), vol.Required("alias"): str},
    )

    def __call__(self, data: Any) -> dict[str, str]:
        return self._ACTION_SCHEMA(data)


def _by_object(rows: list[dict]) -> dict[str, list[dict]]:
    devices = defaultdict(list)
    for row in rows:
        devices[row["object"]].append(row)
    return devices


class RcluOptionsFlow(GrentonFormCancel[ConfigFlowContext, ConfigFlowResult], OptionsFlow):
    """Keep edits in this flow until the final submission."""

    _discovery: asyncio.Task[dict[str, EventObject]] | None = None
    _inventory_unavailable = False
    _editing: str | None
    _controller: str
    _base: str
    _target: str
    _objects: dict[str, EventObject]
    _preview: dict[str, str]
    _selected: list[str]
    _old: dict
    _saved: dict
    _reserved: dict
    _section: str

    async def async_step_rclu(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        self._names = zwave_names(self.config_entry)
        self._yaml = self.hass.data.get(SETTINGS, {})
        self._original = self.config_entry.options.get("rclu", {})
        self._ui = editable_options(self._yaml, self._original, self._names)
        self._fixed = self._yaml.get("subscriptions", {})
        if not self._names:
            return self.async_abort(reason="rclu_no_controller")
        return self.async_show_menu(
            step_id="rclu",
            menu_options=["rclu_general", "rclu_events", "rclu_entities", "rclu_scripts"],
        )

    def _save(self, options: dict) -> ConfigFlowResult:
        entry = self.config_entry
        if entry.options.get("rclu", {}) != self._original or zwave_names(entry) != self._names:
            return self.async_abort(reason="rclu_changed")
        clean = editable_options(self._yaml, options, self._names)
        settings = effective(self._yaml, clean)
        if settings["enabled"]:
            names = settings["subscriptions"]
            imported = [c.get("name") for c in entry.data["interface"]["clus"]]
            if any(imported.count(name) != 1 for name in names):
                return self.async_abort(reason="rclu_other_entry")
            for other in self.hass.config_entries.async_entries(
                DOMAIN, include_ignore=False, include_disabled=False
            ):
                if other.entry_id != entry.entry_id and (
                    getattr(getattr(other, "runtime_data", None), "rclu_listener", None)
                    or any(
                        c.get("name") in names
                        for c in other.data.get("interface", {}).get("clus", [])
                    )
                ):
                    return self.async_abort(reason="rclu_other_entry")
        return self.async_create_entry(title="", data={**entry.options, "rclu": clean})

    async def async_step_rclu_general(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        values = {**DEFAULTS, **self._ui, **self._yaml}
        fields: dict[Any, Any] = {}
        locked = []
        for key in UI_SETTINGS:
            value = values.get(key)
            if key in self._yaml:
                display = str(value).lower() if isinstance(value, bool) else value
                locked.append(f"`{key}` · `{display}`")
                continue
            if key in ("enabled", "auto_start"):
                fields[vol.Required(key, default=value)] = sel.BooleanSelector()
            else:
                fields[vol.Optional(key, description={"suggested_value": value})] = (
                    sel.TextSelector()
                )

        controller_ports = {
            clu["name"]: int(clu["port"])
            for clu in self.config_entry.data["interface"]["clus"]
            if clu.get("name") and clu.get("port") is not None
        }
        allowed = self._fixed.keys() | set(self._ui.get("controllers", []))
        udp_override = values.get("udp_port")
        udp_ports = (
            {udp_override}
            if udp_override is not None
            else {port for name, port in controller_ports.items() if name in allowed}
        )
        ports = f"TCP `{values['tcp_port']}`"
        if udp_ports:
            ports += " · UDP " + ", ".join(f"`{port}`" for port in sorted(udp_ports))

        available = {}
        runtime = getattr(self.config_entry, "runtime_data", None)
        listener = getattr(runtime, "rclu_listener", None)
        connected = listener.status.stats["connected_controllers"] if listener else []
        versions = {
            entity.clu.name: entity.native_value
            for entity in getattr(runtime, "clu_entities", [])
            if isinstance(entity, LibraryVersion)
        }
        for name in self._names:
            fixed = name in self._fixed
            label = f"`{name}`" if fixed else name
            if not fixed and udp_override is None and name in controller_ports:
                label += f" · UDP {controller_ports[name]}"
            if version := versions.get(name):
                label += f" · {version}"
            if name in connected:
                label += " · TCP ✓"
            if fixed:
                locked.append(label)
            else:
                available[name] = label
        if available:
            fields[vol.Optional("controllers", default=self._ui.get("controllers", []))] = _select(
                available, multiple=True, checkboxes=True
            )
        errors = {}
        if user_input is not None:
            draft = deepcopy(self._ui)
            for key in UI_SETTINGS:
                if key in self._yaml:
                    continue
                value = user_input.get(key)
                if value in ("", None):
                    draft.pop(key, None)
                else:
                    draft[key] = value
            draft["controllers"] = user_input.get("controllers", [])
            if not set(draft["controllers"]) <= available.keys():
                errors["base"] = "rclu_locked"
            elif any(
                draft.get("subscriptions", {}).get(n)
                for n in set(self._ui.get("controllers", [])) - set(draft["controllers"])
            ):
                errors["base"] = "rclu_clear_first"
            else:
                try:
                    return self._save(draft)
                except vol.Invalid, ValueError:
                    errors["base"] = "rclu_settings"
        return self.async_show_form(
            step_id="rclu_general",
            data_schema=vol.Schema(fields),
            description_placeholders={
                "ports": ports,
                "locked": "\n\n**🔒 YAML**\n\n" + "\n".join(f"- {line}" for line in locked)
                if locked
                else "",
            },
            errors=errors,
            last_step=True,
        )

    async def async_step_rclu_entities(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._exposures("exposed_entities", user_input)

    async def async_step_rclu_scripts(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._exposures("actions", user_input)

    async def _exposures(self, section: str, data: dict | None) -> ConfigFlowResult:
        self._section = section
        self._saved = self._ui.get(section, {})
        self._reserved = self._yaml.get(section, {})
        script = section == "actions"
        self._editing = None
        errors = {}
        if data is not None:
            choice = data.get("share")
            if choice is None:
                errors["base"] = "rclu_select"
            elif choice["action"] == "add":
                return await self.async_step_rclu_target()
            else:
                alias = choice["alias"]
                if alias in self._reserved:
                    errors["base"] = "rclu_locked"
                elif alias not in self._saved:
                    errors["base"] = "rclu_select"
                else:
                    self._editing = alias
                    if choice["action"] == "remove":
                        return self._save_aliases({})
                    return await self.async_step_rclu_target()
        rows = [
            {"alias": alias, "target": _target(row), "locked": locked}
            for shares, locked in ((self._saved, False), (self._reserved, True))
            for alias, row in shares.items()
        ]
        await async_register_scene_editor(self.hass, notify_clients=True)
        return self.async_show_form(
            step_id="rclu_scripts" if script else "rclu_entities",
            data_schema=vol.Schema(
                {
                    vol.Optional("share"): GrentonRcluSharesSelector(
                        {"kind": "scripts" if script else "entities", "rows": rows}
                    )
                }
            ),
            errors=errors,
        )

    def _save_aliases(self, additions: dict) -> ConfigFlowResult:
        updated = dict(self._saved)
        if self._editing:
            del updated[self._editing]
        if additions.keys() & (updated.keys() | self._reserved.keys()):
            raise vol.Invalid("Alias already in use")
        return self._save({**self._ui, self._section: {**updated, **additions}})

    async def async_step_rclu_target(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        self._old = self._saved.get(self._editing, {})
        script = self._section == "actions"
        key = "script" if script else "entity_id"
        errors = {}
        if user_input is not None:
            target = user_input[key]
            if not self.hass.states.get(target) or (
                script and (not target.startswith("script.") or target == "script.all")
            ):
                errors[key] = "rclu_missing"
            else:
                self._target = target
                self._base = target.split(".", 1)[1]
                if script:
                    return await self.async_step_rclu_script()
                return await self.async_step_rclu_fields()
        config = sel.EntitySelectorConfig()
        if script:
            config = sel.EntitySelectorConfig(domain="script", exclude_entities=["script.all"])
        return self.async_show_form(
            step_id="rclu_target",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        key, description={"suggested_value": self._old.get(key)}
                    ): sel.EntitySelector(config)
                }
            ),
            errors=errors,
        )

    def _used(self) -> set[str]:
        return (self._saved.keys() | self._reserved.keys()) - {self._editing}

    async def async_step_rclu_script(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors = {}
        alias = self._editing or _alias(self._base, self._used())
        args = self._old.get("arguments", [])
        if user_input is not None:
            row = {"script": self._target, "arguments": user_input.get("arguments", [])}
            if user_input.get("response_key"):
                row["response_key"] = user_input["response_key"]
            try:
                return self._save_aliases({user_input["alias"]: row})
            except vol.Invalid:
                errors["base"] = "rclu_alias"
        service = async_get_cached_service_description(self.hass, "script", self._base) or {}
        declared = list(service.get("fields", {}))
        return self.async_show_form(
            step_id="rclu_script",
            data_schema=vol.Schema(
                {
                    vol.Required("alias", default=alias): sel.TextSelector(),
                    vol.Optional("arguments", default=args): sel.SelectSelector(
                        sel.SelectSelectorConfig(
                            options=list(dict.fromkeys(declared + args)),
                            custom_value=True,
                            multiple=True,
                            mode=sel.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Optional(
                        "response_key",
                        description={"suggested_value": self._old.get("response_key")},
                    ): sel.TextSelector(),
                }
            ),
            description_placeholders={"target": self._target, "alias": alias},
            errors=errors,
            last_step=True,
        )

    async def async_step_rclu_fields(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        state = self.hass.states.get(self._target)
        if state is None:
            return self.async_abort(reason="rclu_unavailable")
        choices = {
            "@": None,
            **{k: k for k in state.attributes if re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", k)},
        }
        previews = {k: read_value(self.hass, self._target, attr) for k, attr in choices.items()}
        labels = {key: f"{key} · {v}" for key, v in previews.items() if key != "@" and v != "nil"}
        # The main state remains selectable even if it is temporarily unavailable.
        old = self._old.get("attribute")
        errors = {}
        if user_input is not None:
            selected = (["@"] if user_input.get("main_state") else []) + user_input.get(
                "attributes", []
            )
            if (
                not selected
                or len(set(selected)) != len(selected)
                or not set(selected) <= labels.keys() | {"@"}
            ):
                errors["base"] = "rclu_select"
            else:
                self._selected = selected
                self._preview = previews
                return await self.async_step_rclu_aliases()
        fields: dict[Any, Any] = {
            vol.Required("main_state", default=not old): sel.BooleanSelector()
        }
        if labels:
            fields[vol.Optional("attributes", default=[old] if old in labels else [])] = _select(
                labels, multiple=True, checkboxes=True
            )
        return self.async_show_form(
            step_id="rclu_fields",
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={"target": self._target, "preview": previews["@"]},
        )

    async def async_step_rclu_aliases(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        fields = {}
        used = self._used()
        if self._editing:
            used.add(self._editing)
        additions: dict[str, dict] = {}
        hints = []
        errors = {}
        for key in self._selected:
            field = "main_state" if key == "@" else f"attribute_{key}"
            name = self._base if key == "@" else f"{self._base}_{key}"
            if self._editing and (self._old.get("attribute") or "@") == key:
                default = self._editing
            else:
                default = _alias(name, used)
            fields[vol.Required(field, default=default)] = sel.TextSelector()
            hints.append(f'`HA.Get("{default}")` → `{self._preview[key]}`')
            if user_input is not None:
                alias = user_input[field]
                if alias in additions:
                    errors["base"] = "rclu_alias"
                additions[alias] = {"entity_id": self._target}
                if key != "@":
                    additions[alias]["attribute"] = key
        if user_input is not None and not errors:
            try:
                return self._save_aliases(additions)
            except vol.Invalid:
                errors["base"] = "rclu_alias"
        return self.async_show_form(
            step_id="rclu_aliases",
            data_schema=vol.Schema(fields),
            description_placeholders={"preview": _lines(hints)},
            errors=errors,
            last_step=True,
        )

    async def async_step_rclu_events(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        runtime = getattr(self.config_entry, "runtime_data", None)
        if runtime is None:
            return self.async_abort(reason="rclu_unavailable")
        self._runtime = runtime
        granted = self._fixed.keys() | set(self._ui.get("controllers", []))
        controllers = [name for name in self._names if name in granted]
        if not controllers:
            return self.async_abort(reason="rclu_no_event_controller")
        locked = [name for name in controllers if name in self._fixed and not self._fixed[name]]
        choices = {name: name for name in controllers if name not in locked}
        if not choices:
            return self.async_abort(reason="rclu_event_policy_yaml")
        if len(choices) == 1:
            self._controller = next(iter(choices))
            return await self.async_step_rclu_discover()
        errors = {}
        if user_input is not None:
            name = user_input.get("controller", "")
            if name in choices:
                self._controller = name
                return await self.async_step_rclu_discover()
            errors["base"] = "rclu_choose_controller"
        return self.async_show_form(
            step_id="rclu_events",
            data_schema=vol.Schema({vol.Required("controller"): _select(choices)}),
            errors=errors,
            description_placeholders={
                "locked": "\n\n" + _lines(f"🔒 YAML · `{name}`" for name in locked) if locked else "",
            },
        )

    async def async_step_rclu_discover(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._discovery is None:
            apis = [
                api for api in self._runtime.coordinator._apis.values()
                if api.clu.name == self._controller and api.clu.device_type == CLU_Z_WAVE
            ]
            if len(apis) != 1:
                return self.async_abort(reason="rclu_discovery")
            self._event_api = apis[0]
            self._event_inventory = async_event_inventory(self.hass, self.config_entry)
            cached = self._event_inventory.cached(self._event_api)
            if cached is not None:
                self._objects = cached
                return await self.async_step_rclu_objects()
            self._discovery = self.hass.async_create_task(
                self._event_inventory.async_objects(self._event_api), "Grenton event objects"
            )
        elif self._discovery.done():
            return self.async_show_progress_done(next_step_id="rclu_objects")
        return self.async_show_progress(
            step_id="rclu_discover",
            progress_action="rclu_discover",
            progress_task=self._discovery,
        )

    def _object_labels(self) -> dict[str, tuple[str, str]]:
        """Keep the display name short and make associated names searchable."""
        search = {key: [obj.label, key] for key, obj in self._objects.items()}
        names = {key: obj.label for key, obj in self._objects.items()}
        device_names: dict[str, str] = {}
        devices = dr.async_get(self.hass)
        entities = er.async_get(self.hass)
        areas = ar.async_get(self.hass)
        runtime = self._runtime
        sources = [
            *runtime.physical_entities,
            *(entity for device in runtime.devices for entity in device.entities),
        ]
        for entity in sources:
            if not (eid := getattr(entity, "entity_id", None)):
                continue
            entry = entities.async_get(eid)
            device = devices.async_get(entry.device_id) if entry and entry.device_id else None
            area_id = (entry and entry.area_id) or (device and device.area_id)
            area = areas.async_get_area(area_id) if area_id else None
            state = self.hass.states.get(eid)
            for src in getattr(entity, "read_sources", []):
                if src.clu_id != self._event_api.clu.id or src.object_name not in search:
                    continue
                name = device and (device.name_by_user or device.name)
                if name:
                    device_names.setdefault(src.object_name, name)
                search[src.object_name].extend(
                    value for value in (area and area.name, name, state and state.name, eid)
                    if value
                )
        return {
            key: (device_names.get(key, names[key]), " · ".join(dict.fromkeys(parts)))
            for key, parts in search.items()
        }

    async def async_step_rclu_objects(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        subscriptions = self._ui.get("subscriptions", {})
        original = subscriptions.get(self._controller, [])
        locked = _by_object(self._fixed.get(self._controller) or [])
        if self._discovery is not None:
            try:
                self._objects = self._discovery.result()
            except OSError, ValueError, asyncio.CancelledError:
                if not original and not locked:
                    return self.async_abort(reason="rclu_discovery")
                self._objects = {}
                self._inventory_unavailable = True
            self._discovery = None

        saved = _by_object(original)
        draft = original
        errors = {"base": "rclu_inventory_unavailable"} if self._inventory_unavailable else {}
        if user_input is not None and "subscriptions" in user_input:
            draft = user_input["subscriptions"]
            if draft == original:
                return self._save(self._ui)
            additions = {
                key: rows for key, rows in _by_object(draft).items()
                if any(row not in saved.get(key, []) for row in rows)
            }
            if additions and self._event_inventory.cached(self._event_api) is not self._objects:
                return self.async_abort(reason="rclu_changed")
            try:
                for key, rows in additions.items():
                    bindings([*locked.get(key, []), *rows], self._objects)
                return self._save({
                    **self._ui,
                    "subscriptions": {**subscriptions, self._controller: draft},
                })
            except ValueError, vol.Invalid:
                errors["base"] = "rclu_binding"

        labels = self._object_labels()
        devices = []
        for key in sorted(self._objects.keys() | locked.keys() | saved.keys()):
            obj = self._objects.get(key)
            label, search = labels.get(key, (key, key))
            devices.append({
                "id": key,
                "label": label,
                "search": search,
                "type": obj.device_type if obj else None,
                "events": [{"name": name, "slot": slot} for name, slot in obj.events.items()]
                if obj else [],
                "attributes": list(obj.fields) if obj else [],
                "locked": [
                    {"event": row["event"], "attributes": row["attributes"]}
                    for row in locked.get(key, [])
                ],
            })
        await async_register_scene_editor(self.hass, notify_clients=True)
        return self.async_show_form(
            step_id="rclu_objects",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        "subscriptions", default=draft, description={"suggested_value": draft}
                    ): GrentonRcluEventsSelector({"devices": devices}),
                }
            ),
            description_placeholders={"controller": self._controller},
            errors=errors,
            last_step=True,
        )
