"""Home Assistant options for the Z-Wave RCLU listener and its allowlists."""

import asyncio
import re
from copy import deepcopy
from typing import Any

import probatio as vol
from homeassistant.config_entries import ConfigFlowResult, OptionsFlow
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    selector as sel,
)
from homeassistant.helpers.service import async_get_cached_service_description

from ..const import DOMAIN
from ..domain.device_types import CLU_Z_WAVE
from .config import (
    DEFAULTS,
    SETTINGS,
    UI_SETTINGS,
    editable_options,
    effective,
    zwave_names,
)
from .entities import LibraryVersion
from .protocol import read_value
from .subscriptions import EventObject, bindings, event_objects, load_project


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


def _event_label(row: dict) -> str:
    fields = ", ".join(row.get("attributes", []))
    return f"{row['object']} · {row['event']}" + (f" ({fields})" if fields else "")


class RcluOptionsFlow(OptionsFlow):
    """Keep edits in this flow until the final submission."""

    _discovery: asyncio.Task[dict[str, EventObject]] | None = None
    _editing: str | None
    _controller: str
    _base: str
    _target: str
    _ids: list[str]
    _events: list[str]
    _existing: dict[str, list[str]]
    _locked_events: set[str]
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
        locked = [
            f"`{key}` · `{self._yaml[key]}`"
            for key in (*UI_SETTINGS, "tcp_port", "udp_port")
            if key in self._yaml
        ]
        for key in UI_SETTINGS:
            if key in self._yaml:
                continue
            value = values.get(key)
            if key in ("enabled", "auto_start"):
                fields[vol.Required(key, default=value)] = sel.BooleanSelector()
            else:
                fields[vol.Optional(key, description={"suggested_value": value})] = (
                    sel.TextSelector()
                )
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
            label = name
            if version := versions.get(name):
                label += f" · {version}"
            if name in connected:
                label += " · TCP ✓"
            if name in self._fixed:
                locked.append(f"`{label}`")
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
            description_placeholders={"locked": _lines(locked)},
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
        errors = {}
        if data is None and not self._saved and not self._reserved:
            self._editing = None
            return await self.async_step_rclu_target()
        if data is not None:
            self._editing = data.get("existing")
            if self._editing and self._editing not in self._saved:
                errors["base"] = "rclu_locked"
            elif data.get("remove"):
                if self._editing:
                    return self._save_aliases({})
                errors["base"] = "rclu_select"
            else:
                return await self.async_step_rclu_target()
        fields: dict[Any, Any] = {}
        if self._saved:
            fields[vol.Optional("existing")] = _select(
                {k: f"{k} · {_target(v)}" for k, v in self._saved.items()}
            )
            fields[vol.Optional("remove", default=False)] = sel.BooleanSelector()
        return self.async_show_form(
            step_id="rclu_scripts" if script else "rclu_entities",
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={
                "locked": _lines(f"`{k}` · {_target(v)}" for k, v in self._reserved.items()),
                "editable": _lines(f"`{k}` · {_target(v)}" for k, v in self._saved.items()),
            },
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
        listener = runtime.rclu_listener
        statuses = listener.status.stats.get("subscription_status", {}) if listener else {}
        overview, choices, removals = [], {}, {}
        managed = self._ui.get("subscriptions", {})
        for name in self._names:
            fixed = self._fixed.get(name)
            if name not in self._fixed and name not in self._ui.get("controllers", []):
                continue
            locked = name in self._fixed and not fixed
            status = statuses.get(name, "—")
            policy = "null" if fixed is None else "[]"
            overview.append(f"`{name}` · {status}" + (f" · 🔒 YAML `{policy}`" if locked else ""))
            overview.extend(f"🔒 YAML · {_event_label(row)}" for row in fixed or [])
            if not locked:
                choices[name] = name
            for index, row in enumerate(managed.get(name, [])):
                label = _event_label(row)
                overview.append(label)
                removals[f"{name}/{index}"] = f"{name} · {label}"
        fields: dict[Any, Any] = {}
        if choices:
            fields[vol.Optional("controller")] = _select(choices)
        if removals:
            fields[vol.Optional("remove_events")] = _select(removals, multiple=True)
        errors = {}
        if user_input is not None:
            name = user_input.get("controller", "")
            remove = set(user_input.get("remove_events", []))
            if not choices:
                return await self.async_step_rclu_general()
            if remove and not name and remove <= removals.keys():
                updated = {
                    n: [row for i, row in enumerate(rows) if f"{n}/{i}" not in remove]
                    for n, rows in managed.items()
                }
                return self._save({**self._ui, "subscriptions": updated})
            if name in choices and not remove:
                self._controller = name
                return await self.async_step_rclu_discover()
            errors["base"] = "rclu_choose_controller"
        return self.async_show_form(
            step_id="rclu_events",
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={"overview": _lines(overview)},
        )

    async def _discover(self) -> dict[str, EventObject]:
        apis = [
            api
            for api in self._runtime.coordinator._apis.values()
            if api.clu.name == self._controller and api.clu.device_type == CLU_Z_WAVE
        ]
        if len(apis) != 1 or not self._runtime.interface_catalog:
            raise ValueError("Missing or ambiguous CLU")
        self._clu_id = apis[0].clu.id
        catalog = await self._runtime.interface_catalog.async_load_installed()
        if catalog is None:
            raise ValueError("No installed interface catalog")
        source, report = await load_project(apis[0])
        return await self.hass.async_add_executor_job(event_objects, source, report, catalog)

    async def async_step_rclu_discover(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._discovery is None:
            self._discovery = self.hass.async_create_task(self._discover(), "Grenton event objects")
        if not self._discovery.done():
            return self.async_show_progress(
                step_id="rclu_discover",
                progress_action="rclu_discover",
                progress_task=self._discovery,
            )
        return self.async_show_progress_done(next_step_id="rclu_objects")

    def _object_labels(self) -> dict[str, str]:
        """One choice per object, searchable by its associated HA entities and areas."""
        labels = {key: list(dict.fromkeys([obj.label, key])) for key, obj in self._objects.items()}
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
                if src.clu_id == self._clu_id and src.object_name in labels:
                    labels[src.object_name].extend(
                        v
                        for v in (
                            area and area.name,
                            device and (device.name_by_user or device.name),
                            state and state.name,
                            eid,
                        )
                        if v
                    )
        return {key: " · ".join(dict.fromkeys(parts)) for key, parts in labels.items()}

    async def async_step_rclu_objects(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._discovery is not None
        try:
            self._objects: dict[str, EventObject] = self._discovery.result()
        except OSError, ValueError, asyncio.CancelledError:
            return self.async_abort(reason="rclu_discovery")
        if not self._objects:
            return self.async_abort(reason="rclu_discovery")
        errors = {}
        if user_input is not None:
            selected = list(dict.fromkeys(user_input["objects"]))
            if not selected or not set(selected) <= self._objects.keys():
                errors["base"] = "rclu_select"
            else:
                self._ids = selected
                self._object = self._objects[selected[0]]
                self._rows = self._ui.get("subscriptions", {}).get(self._controller, [])
                self._locked_rows = self._fixed.get(self._controller) or []

                def signature(key):
                    obj = self._objects[key]
                    saved = {r["event"]: r["attributes"] for r in self._rows if r["object"] == key}
                    locked = {r["event"] for r in self._locked_rows if r["object"] == key}
                    return obj.events, obj.fields, saved, locked

                first = signature(selected[0])
                if any(signature(key) != first for key in selected[1:]):
                    errors["base"] = "rclu_incompatible"
                else:
                    self._existing = first[2]
                    self._locked_events = first[3]
                    return await self.async_step_rclu_event_types()
        return self.async_show_form(
            step_id="rclu_objects",
            data_schema=vol.Schema(
                {
                    vol.Required("objects"): _select(self._object_labels(), multiple=True),
                }
            ),
            description_placeholders={"controller": self._controller},
            errors=errors,
        )

    async def async_step_rclu_event_types(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        locked_slots = {self._object.events.get(k) for k in self._locked_events}
        available = {
            name: name for name, slot in self._object.events.items() if slot not in locked_slots
        }
        errors = {}
        if not available:
            return self.async_abort(reason="rclu_locked_events")
        if user_input is not None:
            selected = user_input.get("events", [])
            if not selected or not set(selected) <= available.keys():
                errors["base"] = "rclu_select"
            elif len({self._object.events[k] for k in selected}) != len(selected):
                errors["base"] = "rclu_duplicate_slot"
            else:
                self._events = selected
                return await self.async_step_rclu_event_fields()
        return self.async_show_form(
            step_id="rclu_event_types",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "events", default=[k for k in self._existing if k in available]
                    ): _select(available, multiple=True, checkboxes=True),
                }
            ),
            description_placeholders={
                "objects": ", ".join(self._ids),
                "locked": _lines(
                    _event_label(r) for r in self._locked_rows if r["object"] in self._ids
                ),
            },
            errors=errors,
        )

    async def async_step_rclu_event_fields(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        fields = {k: k for k in self._object.fields}
        errors = {}
        if user_input is not None:
            rows = [r for r in self._rows if r["object"] not in self._ids]
            rows.extend(
                {"object": key, "event": event, "attributes": user_input.get(event, [])}
                for key in self._ids
                for event in self._events
            )
            try:
                bindings([*self._locked_rows, *rows], self._objects)
                updated = {**self._ui.get("subscriptions", {}), self._controller: rows}
                return self._save({**self._ui, "subscriptions": updated})
            except ValueError, vol.Invalid:
                errors["base"] = "rclu_binding"
        return self.async_show_form(
            step_id="rclu_event_fields",
            data_schema=vol.Schema(
                {
                    vol.Optional(k, default=self._existing.get(k, [])): _select(
                        fields, multiple=True
                    )
                    for k in self._events
                    if fields
                }
            ),
            description_placeholders={
                "objects": ", ".join(self._ids),
                "events": ", ".join(self._events),
            },
            errors=errors,
            last_step=True,
        )
