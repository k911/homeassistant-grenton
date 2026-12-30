// These selectors are mounted by HA's ha-selector inside its normal forms.
// They only register Grenton elements; no stock frontend elements are modified.
const STYLE = `
  :host { display: block; color: var(--primary-text-color); }
  * { box-sizing: border-box; }
  .fields, .arguments { display: grid; gap: 16px; }
  label { display: grid; gap: 6px; min-width: 0; font-size: 14px; }
  input, select, textarea, button {
    font: inherit; color: var(--primary-text-color, #202124);
    background: var(--card-background-color, white);
    border: 1px solid var(--divider-color, #aaa); border-radius: 6px;
  }
  input, select, textarea { width: 100%; min-height: 42px; padding: 10px; }
  input[type=checkbox] { width: 24px; height: 24px; min-height: 24px; }
  textarea { min-height: 72px; resize: vertical; }
  button { padding: 8px 12px; cursor: pointer; }
  button:hover { background: var(--secondary-background-color, #f5f5f5); }
  button:disabled { opacity: .5; cursor: default; }
  :is(input, select, textarea, button):focus-visible {
    outline: 2px solid var(--primary-color, #03a9f4); outline-offset: 2px;
  }
  .argument { border: 1px solid var(--divider-color, #ddd); border-radius: 8px; padding: 12px; }
  .heading { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 12px; }
  .heading strong { font-size: 14px; }
  .buttons { display: flex; gap: 6px; }
  .inputs { display: grid; grid-template-columns: minmax(100px, 1fr) minmax(140px, 2fr); gap: 12px; }
  .schedule-periods { display: grid; gap: 8px; margin: 12px 0 8px; }
  .schedule-period-row { display: grid; align-items: center;
    grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr) 42px; gap: 8px; }
  .schedule-period-headings { align-items: end; font-size: 14px; }
  .schedule-time { border: 0; padding: 0; margin: 0; min-width: 0;
    display: grid; align-items: center;
    grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr); gap: 4px; }
  .schedule-period-row input, .schedule-period-row select {
    height: 42px; min-width: 0; padding: 8px; }
  .schedule-time select { padding-inline: 4px; }
  .schedule-period-remove { width: 42px; height: 42px; padding: 0; font-size: 22px; }
  .hint { font-size: 13px; color: var(--secondary-text-color, #666); margin: 0; }
  .shutter-timer { display: block; min-height: 56px; font-size: 32px;
    font-variant-numeric: tabular-nums; line-height: 56px; white-space: nowrap; }
  .shutter-cancel { justify-self: start; min-height: 44px; padding-inline: 0;
    border: 0; background: transparent; color: var(--secondary-text-color, #666); }
  .shutter-cancel:hover { background: transparent; text-decoration: underline; }
  .shutter-measured { display: grid; gap: 6px; margin: 0; font-size: 14px; }
  .shutter-measured > div { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 4px 16px; }
  .shutter-measured dd { margin: 0; font-variant-numeric: tabular-nums; }
  .shutter-sync { display: flex; align-items: center; gap: 8px; }
  .add { justify-self: start; color: var(--primary-color, #03a9f4); }
  .flow-cancel { justify-self: start; min-height: 44px; }
  .arguments { margin-top: 16px; }
  @media (max-width: 400px) { .inputs { grid-template-columns: 1fr; } }
`;

const copy = (value) => value === undefined ? undefined : structuredClone(value);
const argumentRows = (rows) => rows?.map((row) => {
  if (!row?.argument) return row;
  const type = row.argument.active_choice;
  return { type, value: type === "nil" ? null : row.argument[type] };
});
const TYPES = ["string", "number", "float", "boolean", "nil", "lua"];
const CALL_TYPES = ["SCRIPT", "METHOD", "ATTRIBUTE", "VARIABLE"];

function composedAncestor(element, tag) {
  for (let node = element; node; node = node.parentElement ?? node.getRootNode?.()?.host) {
    if (node.localName === tag) return node;
  }
  return null;
}

class GrentonEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._disabled = false;
    // HA can set properties before the extra module has finished loading.
    // Replay those own properties through the setters when upgrading the tag.
    for (const name of ["hass", "selector", "value", "localizeValue", "disabled"]) {
      if (Object.prototype.hasOwnProperty.call(this, name)) {
        const value = this[name];
        delete this[name];
        this[name] = value;
      }
    }
  }

  set hass(value) {
    const previousLanguage = this._hass?.language;
    this._hass = value;
    if (previousLanguage !== value?.language) this._scheduleRender();
  }
  get hass() { return this._hass; }
  set selector(value) {
    if (JSON.stringify(value) === JSON.stringify(this._selector)) return;
    this._selector = value;
    this._scheduleRender();
  }
  get selector() { return this._selector; }
  set value(value) {
    value = this._prepareValue(value);
    if (JSON.stringify(value) === JSON.stringify(this._value)) return;
    this._value = copy(value);
    this._scheduleRender();
  }
  get value() { return copy(this._value); }
  _prepareValue(value) { return value; }
  set localizeValue(value) {
    if (value === this._localizeValue) return;
    this._localizeValue = value;
    this._scheduleRender();
  }
  set disabled(value) {
    if (value === this._disabled) return;
    this._disabled = value;
    this._scheduleRender();
  }
  get disabled() { return this._disabled; }

  connectedCallback() { this._scheduleRender(); }

  _scheduleRender() {
    if (this._renderPending) return;
    this._renderPending = true;
    queueMicrotask(() => {
      this._renderPending = false;
      if (this.isConnected) this._render();
    });
  }

  _text(key, fallback) {
    return this._localizeValue?.(key) || fallback;
  }

  _label(name, fallback) {
    return this._text(`scene_editor.fields.${name}.name`, fallback);
  }

  _emit() {
    this.dispatchEvent(new CustomEvent("value-changed", {
      detail: { value: this.value }, bubbles: true, composed: true,
    }));
  }

  _container() {
    this.shadowRoot.replaceChildren();
    const style = document.createElement("style");
    style.textContent = STYLE;
    const content = document.createElement("div");
    content.className = "fields";
    this.shadowRoot.append(style, content);
    return content;
  }

  _input(name, value, onChange, type = "text", required = true) {
    const control = document.createElement(type === "lua" ? "textarea" : "input");
    control.dataset.field = name;
    if (type !== "lua") control.type = type;
    if (type === "number") control.step = "any";
    if (type === "checkbox") control.checked = value === true;
    else control.value = value ?? "";
    control.required = required && type !== "checkbox";
    control.disabled = this.disabled;
    control.addEventListener("input", () => {
      const next = type === "checkbox" ? control.checked
        : type === "number" && control.value !== "" && !control.validity.badInput
          ? control.valueAsNumber : control.value;
      onChange(next);
      this._emit();
    });
    return control;
  }

  _select(name, options, value, onChange) {
    const control = document.createElement("select");
    control.dataset.field = name;
    control.required = true;
    control.disabled = this.disabled;
    // Keep an unselected field empty until the user makes a real selection.
    if (!options.some((option) => option.value === value)) {
      const empty = document.createElement("option");
      empty.value = "";
      empty.textContent = "—";
      control.append(empty);
    }
    for (const item of options) {
      const option = document.createElement("option");
      option.value = item.value;
      option.textContent = item.label;
      control.append(option);
    }
    control.value = value ?? "";
    control.addEventListener("change", () => {
      onChange(control.value);
      this._emit();
      if (!control.isConnected) {
        this.shadowRoot.querySelector(`select[data-field="${name}"]`)?.focus();
      }
    });
    return control;
  }

  _field(labelText, control) {
    const label = document.createElement("label");
    const caption = document.createElement("span");
    caption.textContent = labelText;
    label.append(caption, control);
    return label;
  }

  _button(text, action, disabled = false, title = text) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    button.title = title;
    button.setAttribute("aria-label", title);
    button.disabled = disabled || this.disabled;
    button.addEventListener("click", action);
    return button;
  }

  _renderArguments(parent, rows, onRowsChange) {
    const argumentsContainer = document.createElement("div");
    argumentsContainer.className = "arguments";
    const changeRows = (next) => {
      onRowsChange(next);
      this._emit();
      this._render();
    };
    const hint = document.createElement("p");
    hint.className = "hint";
    hint.textContent = this._text("scene_editor.fields.arguments.description",
      "Omit trailing arguments to use the script or method defaults.");
    argumentsContainer.append(hint);
    rows.forEach((argument, index) => {
      const row = document.createElement("div");
      row.className = "argument";
      row.dataset.argument = index;
      const heading = document.createElement("div");
      heading.className = "heading";
      const title = document.createElement("strong");
      title.textContent = `${this._label("argument", "Argument")} ${index + 1}`;
      const buttons = document.createElement("div");
      buttons.className = "buttons";
      const move = (offset) => {
        const next = copy(rows);
        [next[index], next[index + offset]] = [next[index + offset], next[index]];
        changeRows(next);
      };
      buttons.append(
        this._button("↑", () => move(-1), index === 0, this._label("move_up", "Move up")),
        this._button("↓", () => move(1), index === rows.length - 1, this._label("move_down", "Move down")),
        this._button(this._label("remove", "Remove"), () => changeRows(rows.filter((_, i) => i !== index))),
      );
      heading.append(title, buttons);
      const inputs = document.createElement("div");
      inputs.className = "inputs";
      const type = this._select(`argument_${index}_type`, TYPES.map((value) => ({
        value, label: this._text(`scene_argument_types.choices.${value}`, value),
      })), argument.type, (value) => {
        argument.type = value;
        argument.value = value === "nil" ? null : value === "boolean" ? false
          : value === "number" || value === "float" ? 0 : "";
        onRowsChange(rows);
        this._render();
      });
      const input = this._input(`argument_${index}_value`,
        argument.type === "nil" ? "nil" : argument.value,
        (value) => { argument.value = value; onRowsChange(rows); },
        argument.type === "boolean" ? "checkbox"
          : argument.type === "number" || argument.type === "float" ? "number"
          : argument.type === "lua" ? "lua" : "text", argument.type !== "string");
      if (argument.type === "nil") input.disabled = true;
      inputs.append(
        this._field(this._label("argument_type", "Type"), type),
        this._field(this._label("argument_value", "Value"), input),
      );
      row.append(heading, inputs);
      argumentsContainer.append(row);
    });
    const add = this._button(this._label("add_argument", "Add argument"), () => {
      changeRows([...rows, { type: "string", value: "" }]);
      const inputs = this.shadowRoot.querySelectorAll(".argument input:not([disabled])");
      inputs[inputs.length - 1]?.focus();
    });
    add.className = "add";
    argumentsContainer.append(add);
    parent.append(argumentsContainer);
  }

  reportValidity() {
    for (const control of this.shadowRoot.querySelectorAll("input, select, textarea")) {
      if (!control.reportValidity()) return false;
    }
    return true;
  }

  focus() {
    (this.shadowRoot.querySelector(":invalid") ||
      this.shadowRoot.querySelector("select, input, textarea, button"))?.focus();
  }
}

class GrentonSceneEditor extends GrentonEditor {
  _prepareValue(value) {
    return value ? { ...value, arguments: argumentRows(value.arguments) } : value;
  }
  _render() {
    const parent = this._container();
    const draft = this._value ?? {};
    const type = draft.call_type ?? "";
    const settings = this.selector?.grenton_scene ?? {};
    const state = settings.mode === "state";
    const callTypes = state ? ["ATTRIBUTE", "VARIABLE"] : CALL_TYPES;
    const control = (name, label, value = draft[name]) => this._field(
      this._label(name, label),
      this._input(name, value, (next) => { this._value = { ...this._value, [name]: next }; }),
    );
    parent.append(this._field(this._label(state ? "state_call_type" : "call_type",
      state ? "State source type" : "Action call type"), this._select(
      "call_type", callTypes.map((value) => ({
        value, label: this._text(`scene_call_types.options.${value}`, value),
      })), type, (value) => {
        this._value = { ...this._value, call_type: value };
        this._render();
      },
    )));
    parent.append(this._field(this._label("clu_id", "CLU"), this._select(
      "clu_id", settings.clus ?? [], draft.clu_id,
      (value) => { this._value = { ...this._value, clu_id: value }; },
    )));
    if (!callTypes.includes(type)) return;
    const renderValue = () => {
      if (!state && settings.editable_value) {
        parent.append(this._field(this._label("set_value", "Value to set"),
          this._input("value", draft.value,
            (value) => { this._value = { ...this._value, value }; }, "text", false)));
      }
    };
    if (type === "VARIABLE") {
      parent.append(control("variable_name", "Variable name", draft.variable_name));
      renderValue();
      return;
    }
    parent.append(this._field(this._label(type === "SCRIPT" ? "script_name" : "object_name",
      type === "SCRIPT" ? "Script name" : "Object name"),
      this._input("object_name", draft.object_name,
        (value) => { this._value = { ...this._value, object_name: value }; })));
    if (type !== "SCRIPT") {
      parent.append(this._field(this._label(type === "METHOD" ? "method_index" : "attribute_index",
        type === "METHOD" ? "Method index" : "Attribute index"),
        this._input("index", draft.index, (value) => { this._value = { ...this._value, index: value }; })));
    }
    if (type === "SCRIPT" || type === "METHOD") {
      this._renderArguments(parent, draft.arguments ?? [],
        (rows) => { this._value = { ...this._value, arguments: rows }; });
    }
    if (type === "ATTRIBUTE") renderValue();
  }
}

class GrentonArgumentsEditor extends GrentonEditor {
  _prepareValue(value) { return argumentRows(value); }
  _render() {
    const parent = this._container();
    const label = document.createElement("strong");
    label.textContent = this.label || this._label("arguments", "Arguments");
    parent.append(label);
    this._renderArguments(parent, this._value ?? [],
      (rows) => { this._value = rows; });
  }
}

class GrentonFlowCancel extends GrentonEditor {
  disconnectedCallback() {
    this._cancelButton?.remove();
    this._cancelButton = undefined;
    if (this._hiddenField) {
      this._hiddenField.style.display = this._fieldDisplay;
      this._hiddenField = undefined;
    }
  }

  _render() {
    const flow = composedAncestor(this, "dialog-data-entry-flow");
    if (typeof flow?.closeDialog !== "function") return;
    const footer = flow.shadowRoot?.querySelector('ha-dialog-footer[slot="footer"]');
    const label = this._text("flow_actions.cancel", this.hass?.localize?.("ui.common.cancel") || "Cancel");
    if (!this._cancelButton) {
      // The form selector marks our flow. Use HA's secondary footer slot when present.
      const parent = footer ?? this._container();
      const button = document.createElement(footer ? "ha-button" : "button");
      button.type = "button";
      if (footer) {
        button.slot = "secondaryAction";
        button.setAttribute("appearance", "plain");
        this._hiddenField = composedAncestor(this, "ha-form-selector") ?? composedAncestor(this, "ha-selector");
        if (this._hiddenField) {
          this._fieldDisplay = this._hiddenField.style.display;
          this._hiddenField.style.display = "none";
        }
      } else {
        button.className = "flow-cancel";
      }
      button.addEventListener("click", () => {
        if (!this.disabled) flow.closeDialog();
      });
      button.addEventListener("keydown", event => {
        if (event.key === "Enter") event.stopPropagation();
      });
      this._cancelButton = button;
      parent.append(button);
    }
    this._cancelButton.textContent = label;
    this._cancelButton.disabled = this.disabled;
  }
}

if (!customElements.get("ha-selector-grenton_flow_cancel")) {
  customElements.define("ha-selector-grenton_flow_cancel", GrentonFlowCancel);
}

class GrentonEntityPicker extends GrentonEditor {
  set hass(value) {
    super.hass = value;
    if (this._picker) this._picker.hass = value;
  }
  get hass() { return super.hass; }

  _render() {
    const parent = this._container();
    const entities = this.selector?.grenton_entity?.include_entities || [];
    const domains = [...new Set(entities.map((id) => id.split(".")[0]))].sort();
    if (!domains.includes(this._domainFilter)) this._domainFilter = "all";
    const options = [
      { value: "all", label: this._text("entity_picker.types.all", "All entities") },
      ...domains.map((domain) => ({
        value: domain,
        label: this._text(`entity_picker.types.${domain}`, domain),
      })),
    ];
    const filter = this._select("entity_type", options, this._domainFilter, (domain) => {
      this._domainFilter = domain;
      // A hidden selection must not be submitted accidentally.
      if (this._value && domain !== "all" && !this._value.startsWith(`${domain}.`)) {
        this._value = undefined;
      }
      this._render();
    });
    parent.append(this._field(this._text("entity_picker.fields.entity_type", "Entity type"), filter));

    const visible = entities.filter((id) => this._domainFilter === "all" || id.startsWith(`${this._domainFilter}.`));
    const picker = document.createElement("ha-selector");
    this._picker = picker;
    picker.dataset.field = "entity";
    picker.hass = this.hass;
    picker.label = this._text("entity_picker.fields.entity", "Entity");
    picker.selector = { entity: { include_entities: visible, multiple: false } };
    picker.value = this._value;
    picker.disabled = this.disabled;
    picker.required = true;
    picker.addEventListener("value-changed", (event) => {
      event.stopPropagation();
      if (this.disabled) return;
      const value = event.detail.value || undefined;
      if (value !== undefined && !visible.includes(value)) return;
      this._value = value;
      this._emit();
    });
    parent.append(picker);
  }
}

if (!customElements.get("ha-selector-grenton_entity")) {
  customElements.define("ha-selector-grenton_entity", GrentonEntityPicker);
}

const RCLU_DEVICE_TYPES = {
  ANALOGIN: "Analog IN",
  ANALOGOUT: "Analog OUT",
  ANALOG_IN: "Analog IN",
  ANALOG_OUT: "Analog OUT",
  BUTTON: "Button",
  DIMM: "Dimmer",
  DIN: "Digital IN",
  DOU: "Digital OUT",
  DOUT: "Digital OUT",
  LEDRGB: "RGB LED",
  LEDRGBMODULE: "RGB LED",
  LEDRGBW: "RGBW LED",
  LED_CCT: "Tunable White LED",
  LED_CHANNEL: "LED Channel",
  LED_RGBW_DIN: "RGBW LED (DIN)",
  LED_RGBW_FM: "RGBW LED (FM)",
  ONEW_SENSOR: "One Wire Sensor",
  ONE_WIRE: "One Wire Sensor",
  ONE_WIRE_HUB: "One Wire Hub",
  PANEL: "Control Panel",
  PANEL_BUTTON: "Panel Button",
  PANEL_PAGE: "Panel Page",
  PANELSENSLIGHT: "Panel Light Sensor",
  PANELSENSTEMP: "Panel Temperature Sensor",
  POWERSUPPLYVOLTAGE: "Power Supply Voltage",
  POWER_SUPPLY_VOLTAGE: "Power Supply Voltage",
  ROLLER_SH: "Roller Shutter",
  ROLLER_SHUTTER: "Roller Shutter",
  ZWAVE_ANALOG_SENSOR: "Z-Wave Analog Sensor",
  ZWAVE_DIMMER: "Z-Wave Dimmer",
  ZWAVE_DOUT: "Z-Wave Digital OUT",
  ZWAVE_THERMOSTAT: "Z-Wave Thermostat",
};

const RCLU_TYPE_GROUPS = [
  { label: "LED", types: ["LEDRGB", "LEDRGBMODULE", "LEDRGBW", "LED_CCT", "LED_CHANNEL", "LED_RGBW_DIN", "LED_RGBW_FM"] },
  { label: "One Wire", types: ["ONEW_SENSOR", "ONE_WIRE"] },
];

function rcluTypeName(type) {
  if (!type) return "";
  return RCLU_DEVICE_TYPES[type.toUpperCase()] ?? type
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .replace(/([A-Z])([A-Z][a-z])/g, "$1 $2")
    .split(/[_\s-]+/)
    .filter(Boolean)
    .map(word => /^[A-Z0-9]{1,4}$/.test(word) ? word : word[0].toUpperCase() + word.slice(1).toLowerCase())
    .join(" ");
}

function rcluTypeGroup(type) {
  const code = type?.toUpperCase();
  return RCLU_TYPE_GROUPS.find(group => group.types.includes(code))?.label ?? rcluTypeName(type);
}

const RCLU_STYLE = `
  .rclu-devices, .rclu-events { display: grid; list-style: none; padding: 0; margin: 0; }
  .rclu-devices { gap: 10px; }
  .rclu-device { min-width: 0; background: var(--card-background-color, white);
    border: 1px solid var(--divider-color, #aaa); border-radius: 12px; }
  .rclu-header { display: flex; align-items: center; gap: 2px; padding-inline-end: 6px; }
  .rclu-heading { flex: 1; min-width: 0; display: grid; grid-template-columns: 24px minmax(0, 1fr);
    align-items: center; gap: 8px; min-height: 56px; padding: 8px 10px;
    background: transparent; border: 0; border-radius: 11px; text-align: start; }
  .rclu-heading.rclu-share { grid-template-columns: minmax(0, 1fr); padding-inline-start: 14px; }
  .rclu-heading:focus-visible { outline-offset: -2px; }
  .rclu-caret { grid-column: 1; justify-self: center; width: 7px; height: 7px;
    border: solid var(--secondary-text-color, #555); border-width: 0 2px 2px 0;
    transform: translateY(-2px) rotate(45deg); }
  .rclu-heading[aria-expanded="true"] .rclu-caret { transform: translateY(2px) rotate(225deg); }
  .rclu-heading:not(.rclu-share) .rclu-record { grid-column: 2; }
  .rclu-record { min-width: 0; display: grid; gap: 2px; overflow-wrap: anywhere; }
  .rclu-name { font-weight: 500; }
  .rclu-secondary { color: var(--secondary-text-color, #555); font-size: .85em; }
  .rclu-events { border-top: 1px solid var(--divider-color, #aaa); }
  .rclu-events[hidden] { display: none; }
  .rclu-event { display: grid; grid-template-columns: minmax(0, 1fr) 44px; align-items: center;
    min-height: 44px; gap: 8px; padding-block: 4px; padding-inline: 42px 6px; }
  .rclu-event + .rclu-event { border-top: 1px solid var(--divider-color, #aaa); }
  .rclu-event > .rclu-lock { justify-self: center; }
  .rclu-icon-button { flex: none; min-width: 44px; min-height: 44px; padding: 0; display: grid;
    place-items: center; border: 0; background: transparent; color: var(--secondary-text-color, #555); }
  .rclu-icon-button ha-icon { --mdc-icon-size: 20px; }
  .rclu-icon-button[aria-pressed="true"], .rclu-open[aria-pressed="true"] {
    outline: 2px solid var(--primary-color, #03a9f4); outline-offset: -3px;
  }
  .rclu-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
  .rclu-open { justify-self: start; min-height: 44px; }
  .rclu-lock { margin-inline-start: 4px; }
  .rclu-sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .rclu-popup { width: min(540px, calc(100% - 32px)); max-height: calc(100dvh - 32px);
    padding: 20px; color: var(--primary-text-color, #202124);
    background: var(--card-background-color, white); border: 1px solid var(--divider-color, #aaa);
    border-radius: 12px; }
  .rclu-popup::backdrop { background: rgb(0 0 0 / 45%); }
  .rclu-popup h2 { font-size: 20px; margin: 0 0 16px; overflow-wrap: anywhere; }
  .rclu-popup [hidden] { display: none; }
  .rclu-popup-body { display: grid; gap: 12px; }
  .rclu-actions { justify-content: space-between; margin-top: 16px; }
  .rclu-actions button { min-height: 44px; }
  .rclu-check { display: flex; align-items: center; gap: 10px; min-height: 44px;
    overflow-wrap: anywhere; cursor: pointer; }
  .rclu-check input { flex: 0 0 auto; margin: 0; cursor: pointer; }
  .rclu-check:has(input:disabled), .rclu-check input:disabled { cursor: default; }
  .rclu-options { max-height: 38dvh; overflow-y: auto; padding: 0 4px; }
  .rclu-options .rclu-check { padding: 8px 6px; min-height: 52px; }
  .rclu-options .rclu-check + .rclu-check { border-top: 1px solid var(--divider-color, #aaa); }
  .rclu-attributes { margin-inline-start: 32px; }
`;

class GrentonRcluEditor extends GrentonEditor {
  _label(key, fallback) {
    return this._text(`rclu_editor.${key}`, fallback);
  }

  _container() {
    const parent = super._container();
    const style = document.createElement("style");
    style.textContent = RCLU_STYLE;
    parent.append(style);
    return parent;
  }

  _lock() {
    const lock = document.createElement("span");
    lock.className = "rclu-lock";
    const icon = document.createElement("span");
    icon.textContent = "🔒";
    icon.setAttribute("aria-hidden", "true");
    const name = document.createElement("span");
    name.className = "rclu-sr";
    name.textContent = this._label("yaml_locked", "Managed in YAML");
    lock.title = name.textContent;
    lock.append(icon, name);
    return lock;
  }

  _action(text, key, handler, title = text) {
    const button = this._button(text, handler, false, title);
    button.dataset.rcluAction = key;
    button.className = "rclu-open";
    return button;
  }

  _iconAction(icon, key, handler, title) {
    const button = this._action("", key, handler, title);
    button.className = "rclu-icon-button";
    const image = document.createElement("ha-icon");
    image.setAttribute("icon", `mdi:${icon}`);
    image.setAttribute("aria-hidden", "true");
    button.append(image);
    return button;
  }

  _record(title, details, locked = false) {
    const content = document.createElement("span");
    content.className = "rclu-record";
    const name = document.createElement("span");
    name.className = "rclu-name";
    name.textContent = title;
    if (locked) name.append(this._lock());
    content.append(name);
    if (details) {
      const subtitle = document.createElement("span");
      subtitle.className = "rclu-secondary";
      subtitle.textContent = details;
      content.append(subtitle);
    }
    return content;
  }

  _refresh(focusKey, fallbackKey) {
    this._render();
    const actions = Array.from(this.shadowRoot.querySelectorAll("button[data-rclu-action]"));
    const action = actions.find((button) => button.dataset.rcluAction === focusKey)
      ?? actions.find((button) => button.dataset.rcluAction === fallbackKey);
    action?.focus();
  }
}

class GrentonRcluEvents extends GrentonRcluEditor {
  _prepareValue(value) { return value ?? []; }

  _devices() {
    return [...(this.selector?.grenton_rclu_events?.devices ?? [])]
      .sort((a, b) => a.label.localeCompare(b.label) || a.id.localeCompare(b.id));
  }

  _rows() { return this._value ?? []; }

  _pendingDevices() { return this._pending ??= new Set(); }

  _collapsedDevices() { return this._collapsed ??= new Set(); }

  _publish(rows) {
    if (JSON.stringify(this._rows()) === JSON.stringify(rows)) return;
    this._value = rows;
    this._emit();
  }

  _editableEvents(device) {
    const locked = new Set(device.locked.map(({ event }) => event));
    const slots = new Set(device.events.filter(({ name }) => locked.has(name)).map(({ slot }) => slot));
    return device.events.filter(({ name, slot }) => !locked.has(name) && !slots.has(slot));
  }

  _deviceRecord(device, locked = false) {
    const details = [device.label === device.id ? "" : device.id, rcluTypeName(device.type)]
      .filter(Boolean).join(" · ");
    return this._record(device.label, details, locked);
  }

  _deviceRow(device, rows) {
    const item = document.createElement("li");
    item.className = "rclu-device";
    item.dataset.device = device.id;
    const header = document.createElement("div");
    header.className = "rclu-header";
    const events = document.createElement("ul");
    events.className = "rclu-events";
    events.id = `rclu-events-${device.id}`;
    const appendEvent = (row, locked) => {
      const eventRow = document.createElement("li");
      eventRow.className = "rclu-event";
      eventRow.dataset.subscription = row.event;
      eventRow.append(this._record(row.event, row.attributes.join(", ")));
      eventRow.append(locked ? this._lock() : this._iconAction(
        "close", `remove-event:${device.id}:${row.event}`, () => {
          this._publish(this._rows().filter(({ object, event }) => object !== device.id || event !== row.event));
          this._refresh(`toggle:${device.id}`, "devices");
        }, `${this._label("remove_event", "Remove event")} · ${row.event} · ${device.label}`,
      ));
      events.append(eventRow);
    };
    device.locked.forEach((row) => appendEvent(row, true));
    rows.forEach((row) => appendEvent(row, false));

    const hasEvents = events.childElementCount > 0;
    const heading = document.createElement(hasEvents ? "button" : "div");
    heading.className = "rclu-heading";
    if (hasEvents) {
      heading.type = "button";
      heading.disabled = this.disabled;
      heading.dataset.rcluAction = `toggle:${device.id}`;
      heading.setAttribute("aria-controls", events.id);
      const caret = document.createElement("span");
      caret.className = "rclu-caret";
      caret.setAttribute("aria-hidden", "true");
      heading.append(caret);
      const update = () => {
        events.hidden = this._collapsedDevices().has(device.id);
        heading.setAttribute("aria-expanded", String(!events.hidden));
      };
      heading.addEventListener("click", () => {
        if (events.hidden) this._collapsedDevices().delete(device.id);
        else this._collapsedDevices().add(device.id);
        update();
      });
      update();
    }
    heading.append(this._deviceRecord(device, device.locked.length > 0));
    header.append(heading);
    if (this._editableEvents(device).length) {
      const action = device.locked.length
        ? this._label("add_events", "Add events") : this._label("configure_events", "Configure events");
      header.append(this._iconAction("cog-outline", `device:${device.id}`, () => this._openEvents(device),
        `${action} · ${device.label}`));
    }
    if (!device.locked.length) {
      header.append(this._iconAction("close", `remove-device:${device.id}`, () => {
        this._pendingDevices().delete(device.id);
        this._publish(this._rows().filter(({ object }) => object !== device.id));
        this._refresh("devices");
      }, `${this._label("remove_device", "Remove device subscriptions")} · ${device.label}`));
    }
    item.append(header);
    if (hasEvents) item.append(events);
    return item;
  }

  _render() {
    const parent = this._container();
    parent.addEventListener("keydown", (event) => {
      // Enter activates the focused control while the surrounding HA form also listens for it.
      if (event.key === "Enter") event.stopPropagation();
    });
    const devices = this._devices();
    const rowsByDevice = new Map();
    for (const row of this._rows()) {
      if (!rowsByDevice.has(row.object)) rowsByDevice.set(row.object, []);
      rowsByDevice.get(row.object).push(row);
    }
    const list = document.createElement("ul");
    list.className = "rclu-devices";
    for (const device of devices) {
      const rows = rowsByDevice.get(device.id) ?? [];
      if (device.locked.length || rows.length || this._pendingDevices().has(device.id)) {
        list.append(this._deviceRow(device, rows));
      }
    }
    if (list.childElementCount) parent.append(list);
    const canPick = devices.some((device) => this._editableEvents(device).length || rowsByDevice.has(device.id));
    if (!list.childElementCount || !canPick) {
      const message = document.createElement("p");
      message.className = "hint";
      message.textContent = canPick ? this._label("empty", "No devices with event subscriptions")
        : this._label("no_available_devices", "No devices are available");
      parent.append(message);
    }
    if (canPick) parent.append(this._action(this._label("add_devices", "Add devices"), "devices", () => this._openDevices()));
  }

  _popup(title, body, focusKey, apply) {
    const opener = this.shadowRoot.activeElement;
    const dialog = document.createElement("dialog");
    dialog.className = "rclu-popup";
    dialog.setAttribute("aria-labelledby", "rclu-popup-title");
    const heading = document.createElement("h2");
    heading.id = "rclu-popup-title";
    heading.textContent = title;
    const actions = document.createElement("div");
    actions.className = "rclu-actions";
    let applied = false;
    actions.append(
      this._button(this._label("cancel", "Cancel"), () => dialog.close()),
      this._button(this._label("apply", "Apply"), () => {
        apply();
        applied = true;
        dialog.close();
        this._refresh(focusKey, "devices");
      }),
    );
    dialog.addEventListener("close", () => {
      dialog.remove();
      if (!applied) opener?.focus();
    });
    dialog.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === "Escape") event.stopPropagation();
    });
    body.className = "rclu-popup-body";
    dialog.append(heading, body, actions);
    this.shadowRoot.append(dialog);
    dialog.showModal();
  }

  _check(label, checked, onChange) {
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = checked;
    input.addEventListener("change", () => onChange(input.checked));
    const row = document.createElement("label");
    row.className = "rclu-check";
    const caption = typeof label === "string" ? document.createElement("span") : label;
    if (typeof label === "string") caption.textContent = label;
    row.append(input, caption);
    return { row, input };
  }

  _openDevices() {
    const existing = new Set(this._rows().map(({ object }) => object));
    const checked = new Set([...existing, ...this._pendingDevices()]);
    const devices = this._devices().filter((device) => this._editableEvents(device).length || existing.has(device.id));
    const body = document.createElement("div");
    const type = document.createElement("select");
    const typeGroups = new Map(devices.map(({ type }) => [type, rcluTypeGroup(type)]));
    const types = [...new Set(typeGroups.values())].filter(Boolean).sort((a, b) => a.localeCompare(b, "en"));
    const addType = (value, label) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      type.append(option);
    };
    addType("", this._label("all_types", "All types"));
    for (const name of types) addType(name, name);
    if (types.length) body.append(this._field(this._label("device_type", "Device type"), type));
    const search = document.createElement("input");
    search.type = "search";
    search.autofocus = true;
    body.append(this._field(this._label("search_devices", "Search by name or ID"), search));
    if (existing.size) {
      const hint = document.createElement("p");
      hint.className = "hint";
      hint.textContent = this._label("uncheck_device", "Uncheck a device to clear its UI subscriptions.");
      body.append(hint);
    }
    const list = document.createElement("div");
    list.className = "rclu-options";
    const status = document.createElement("p");
    status.className = "hint";
    status.setAttribute("role", "status");
    status.textContent = this._label("no_matching_devices", "No devices match");
    const updateResults = () => {
      list.replaceChildren();
      const terms = search.value.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
      for (const device of devices) {
        const group = typeGroups.get(device.type);
        if (type.value && type.value !== group) continue;
        const searchable = [
          device.label, device.id, device.search, group, rcluTypeName(device.type), device.type,
        ].join(" ").toLocaleLowerCase();
        if (!terms.every((term) => searchable.includes(term))) continue;
        const { row } = this._check(this._deviceRecord(device), checked.has(device.id), (value) => {
          if (value) checked.add(device.id);
          else checked.delete(device.id);
        });
        row.dataset.device = device.id;
        list.append(row);
      }
      status.hidden = Boolean(list.childElementCount);
    };
    type.addEventListener("change", updateResults);
    search.addEventListener("input", updateResults);
    body.append(list, status);
    updateResults();
    this._popup(this._label("add_devices", "Add devices"), body, "devices", () => {
      this._pending = new Set([...checked].filter((id) => !existing.has(id)));
      const visible = new Set(devices.map(({ id }) => id));
      this._publish(this._rows().filter(({ object }) => !visible.has(object) || checked.has(object)));
    });
  }

  _openEvents(device) {
    const editable = this._editableEvents(device);
    const names = new Set(editable.map(({ name }) => name));
    const attributes = new Map(this._rows().filter(({ object }) => object === device.id)
      .map(({ event, attributes }) => [event, attributes]));
    const previous = new Set(attributes.keys());
    const checked = new Set([...attributes.keys()].filter((name) => names.has(name)));
    const body = document.createElement("div");
    const controls = [];
    const updateControls = () => {
      const occupied = new Set(editable.filter(({ name }) => checked.has(name)).map(({ slot }) => slot));
      for (const { event, input, fields } of controls) {
        input.disabled = !input.checked && occupied.has(event.slot);
        if (fields) fields.hidden = !input.checked;
      }
    };
    for (const event of editable) {
      const { row, input } = this._check(event.name, checked.has(event.name), (value) => {
        if (value) checked.add(event.name);
        else checked.delete(event.name);
        updateControls();
      });
      row.dataset.event = event.name;
      body.append(row);
      let fields;
      if (device.attributes.length) {
        fields = document.createElement("ha-selector");
        fields.className = "rclu-attributes";
        fields.hass = this.hass;
        fields.label = `${event.name} · ${this._label("attributes", "Attributes")}`;
        fields.selector = { select: { options: device.attributes, mode: "dropdown", multiple: true } };
        fields.value = [...(attributes.get(event.name) ?? [])];
        fields.addEventListener("value-changed", (change) => {
          change.stopPropagation();
          attributes.set(event.name, change.detail.value ?? []);
        });
        body.append(fields);
      }
      controls.push({ event, input, fields });
    }
    updateControls();
    const title = `${this._label("configure_events", "Configure events")} · ${device.label}`;
    this._popup(title, body, `device:${device.id}`, () => {
      const rows = [];
      for (const row of this._rows()) {
        if (row.object !== device.id || !names.has(row.event)) rows.push(row);
        else if (checked.has(row.event)) rows.push({ ...row, attributes: attributes.get(row.event) });
      }
      for (const event of checked) {
        if (!previous.has(event)) rows.push({ object: device.id, event, attributes: attributes.get(event) ?? [] });
      }
      if (checked.size) this._pendingDevices().delete(device.id);
      this._publish(rows);
    });
  }
}

class GrentonRcluShares extends GrentonRcluEditor {
  async _choose(action, focusKey) {
    if (this.disabled || this._submitting) return;
    const step = action.action === "remove" ? null : composedAncestor(this, "step-flow-form");
    const openTarget = typeof step?.submit === "function";
    this._submitting = openTarget;
    try {
      if (this._value?.action !== action.action || this._value?.alias !== action.alias) {
        this._value = action;
        this._emit();
        this._refresh(focusKey, "add");
      }
      // The form receives value-changed synchronously before its normal submit.
      if (openTarget) await step.submit();
    } finally {
      this._submitting = false;
    }
  }

  _markAction(button, action, alias) {
    const selected = this._value?.action === action && this._value?.alias === alias;
    button.setAttribute("aria-pressed", String(selected));
    button.addEventListener("keydown", (event) => {
      // Let the button activate before the form's Enter shortcut can submit.
      if (event.key === "Enter") event.stopPropagation();
    });
    return button;
  }

  _render() {
    const parent = this._container();
    const { kind, rows = [] } = this.selector?.grenton_rclu_shares ?? {};
    const script = kind === "scripts";
    const list = document.createElement("ul");
    list.className = "rclu-devices";
    for (const { alias, target, locked } of rows) {
      const item = document.createElement("li");
      item.className = "rclu-device";
      const header = document.createElement("div");
      header.className = "rclu-header";
      const title = document.createElement("div");
      title.className = "rclu-heading rclu-share";
      title.append(this._record(alias, target, locked));
      header.append(title);
      if (!locked) {
        const actions = [
          ["edit", "cog-outline", this._label("edit_share", "Edit alias")],
          ["remove", "close", this._label("remove_share", "Remove alias")],
        ];
        for (const [action, icon, name] of actions) {
          const key = `${action}:${alias}`;
          const button = this._iconAction(icon, key, () => this._choose({ action, alias }, key), `${name} · ${alias}`);
          header.append(this._markAction(button, action, alias));
        }
      }
      item.append(header);
      list.append(item);
    }
    if (rows.length) parent.append(list);
    else {
      const empty = document.createElement("p");
      empty.className = "hint";
      empty.textContent = script
        ? this._label("empty_scripts", "No exposed scripts.")
        : this._label("empty_entities", "No exposed entities.");
      parent.append(empty);
    }
    const label = script ? this._label("add_script", "Add script") : this._label("add_entity", "Add entity");
    const add = this._action(label, "add", () => this._choose({ action: "add" }, "add"));
    parent.append(this._markAction(add, "add"));
    const choice = this._value?.action;
    if (choice && (choice === "remove" || typeof composedAncestor(this, "step-flow-form")?.submit !== "function")) {
      const hint = document.createElement("p");
      hint.className = "hint";
      hint.textContent = choice === "remove"
        ? this._label("remove_share_confirm", "Select Continue to remove this alias.")
        : this._label("continue_share", "Select Continue.");
      parent.append(hint);
    }
  }
}

if (!customElements.get("ha-selector-grenton_rclu_events")) {
  customElements.define("ha-selector-grenton_rclu_events", GrentonRcluEvents);
}

if (!customElements.get("ha-selector-grenton_rclu_shares")) {
  customElements.define("ha-selector-grenton_rclu_shares", GrentonRcluShares);
}

if (!customElements.get("ha-selector-grenton_scene")) {
  customElements.define("ha-selector-grenton_scene", GrentonSceneEditor);
}
if (!customElements.get("ha-selector-grenton_arguments")) {
  customElements.define("ha-selector-grenton_arguments", GrentonArgumentsEditor);
}

const WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];

class GrentonThermostatEditor extends GrentonEditor {
  _label(name, fallback) {
    return this._text(`thermostat_editor.fields.${name}.name`, fallback);
  }

  _change(action) {
    action();
    this._emit();
    this._render();
  }

  _render() {
    const parent = this._container();
    const settings = this.selector?.grenton_thermostat ?? {};
    this._value ??= { cooling_enabled: false, edit_schedule: false, sections: [] };
    const draft = this._value;
    draft.schedule_polling_enabled ??= true;
    this._periodTemperatureInputs = [];
    const cooling = this._input("cooling_enabled", draft.cooling_enabled,
      (value) => { draft.cooling_enabled = value; this._render(); }, "checkbox", false);
    cooling.disabled ||= !settings.cooling_available;
    parent.append(this._field(this._label("cooling_enabled", "Enable cooling"), cooling));
    if (draft.cooling_enabled && settings.cooling_available) {
      parent.append(this._field(this._label("control_direction", "Control direction (preserves manual/schedule mode)"),
        this._select("control_direction", [
          { value: "unchanged", label: this._label("unchanged", "Keep current direction") },
          { value: "heating", label: this._label("heating", "Heating") },
          { value: "cooling", label: this._label("cooling", "Cooling") },
        ], draft.control_direction ?? "unchanged", (value) => { draft.control_direction = value; })));
      if (settings.direction) {
        const current = document.createElement("p");
        current.className = "hint";
        current.textContent = `${this._label("current_direction", "Current direction")}: ${this._label(settings.direction, settings.direction)}`;
        parent.append(current);
      }
    }
    const limits = this._input("edit_limits", draft.edit_limits ?? false,
      (value) => { draft.edit_limits = value; this._render(); }, "checkbox", false);
    limits.disabled ||= !settings.limits_available;
    parent.append(this._field(this._label("edit_limits", "Edit temperature limits"), limits));
    if (draft.edit_limits && settings.limits_available) {
      for (const name of ["minimum", "maximum"]) {
        draft[name] ??= settings[name];
        const input = this._input(name, draft[name],
          (value) => {
            draft[name] = value;
            for (const period of this._periodTemperatureInputs) {
              period[name === "minimum" ? "min" : "max"] = String(value);
            }
          }, "number");
        input.step = "0.5";
        input.min = "0";
        parent.append(this._field(this._label(name, name === "minimum" ? "Minimum temperature (°C)" : "Maximum temperature (°C)"), input));
      }
      const note = document.createElement("p");
      note.className = "hint";
      note.textContent = this._label("limits_hint", "Scheduled temperatures are preserved when the range changes. All targets must fit the new limits; edit the schedule below if needed.");
      parent.append(note);
    }
    const sync = this._input("schedule_polling_enabled", draft.schedule_polling_enabled,
      (value) => { draft.schedule_polling_enabled = value; }, "checkbox", false);
    parent.append(this._field(this._label("schedule_polling_enabled", "Periodically refresh schedule"), sync));
    const syncHint = document.createElement("p");
    syncHint.className = "hint";
    syncHint.textContent = this._label("schedule_polling_hint", "When off, automatic schedule reads stop even in Schedule (Auto) mode. Opening this editor loads fresh data; saving verifies the changes. The CLU continues running its saved schedule.");
    parent.append(syncHint);
    const edit = this._input("edit_schedule", draft.edit_schedule,
      (value) => { draft.edit_schedule = value; this._render(); }, "checkbox", false);
    edit.disabled ||= !settings.schedule_available;
    parent.append(this._field(this._label("edit_schedule", "Edit weekly schedule"), edit));
    const hint = document.createElement("p");
    hint.className = "hint";
    hint.textContent = settings.schedule_available
      ? this._label("schedule_hint", "Assign each day to one section. Each period lasts until the next start time; the last ends at midnight. Temperatures are in °C. Auto preserves the current heating/cooling direction.")
      : this._label("schedule_unavailable", "Wait for the current schedule and temperature limits from the CLU, then reopen configuration.");
    parent.append(hint);
    if (!settings.cooling_available) {
      const unavailable = document.createElement("p");
      unavailable.className = "hint";
      unavailable.textContent = this._label("cooling_unavailable", "Cooling requires readable and writable thermostat direction bindings.");
      parent.append(unavailable);
    }
    if (!draft.edit_schedule || !settings.schedule_available) return;
    const sections = draft.sections ??= [];
    const bounds = draft.edit_limits && settings.limits_available
      ? { ...settings, minimum: draft.minimum, maximum: draft.maximum } : settings;
    sections.forEach((section, index) => this._renderSection(parent, section, index, bounds));
    parent.append(this._button(this._label("add_section", "Add section"), () => this._change(() => {
      const assigned = new Set(sections.flatMap((section) => section.days));
      sections.push({ days: WEEKDAYS.filter((day) => !assigned.has(day)), periods: [{
        time: "00:00", temperature: sections[0]?.periods[0]?.temperature ?? Math.max(0, settings.minimum ?? 0),
      }] });
    }), sections.length >= 7));
  }

  _periodTime(name, period, fixed, onChange) {
    const group = document.createElement("fieldset");
    group.className = "schedule-time";
    group.setAttribute("aria-label", this._label("start_time", "Start time"));
    const [initialHour, initialMinute] = period.time.split(":");
    const update = () => {
      const rawHour = hour.value;
      // Keep the input itself untouched while typing. Emit invalid drafts too,
      // so Save cannot silently submit the previous valid time.
      const valid = /^(?:[01]?\d|2[0-3])$/.test(rawHour);
      period.time = `${valid ? rawHour.padStart(2, "0") : rawHour}:${minute.value}`;
      onChange();
    };
    const hour = this._input(`${name}_hour`, initialHour, update);
    hour.setAttribute("aria-label", this._label("hour", "Hour"));
    hour.inputMode = "numeric";
    hour.maxLength = 2;
    hour.pattern = "(?:[01]?[0-9]|2[0-3])";
    hour.disabled ||= fixed;
    hour.addEventListener("focus", () => hour.select());
    hour.addEventListener("blur", () => {
      if (/^(?:[01]?\d|2[0-3])$/.test(hour.value)) {
        hour.value = hour.value.padStart(2, "0");
      }
    });
    const minute = this._select(`${name}_minute`,
      ["00", "15", "30", "45"].map((value) => ({ value, label: value })),
      initialMinute, update);
    minute.disabled ||= fixed;
    minute.setAttribute("aria-label", this._label("minute", "Minute"));
    const separator = document.createElement("span");
    separator.textContent = ":";
    separator.setAttribute("aria-hidden", "true");
    group.append(hour, separator, minute);
    return group;
  }

  _renderSection(parent, section, index, settings) {
    const container = document.createElement("div");
    container.className = "argument";
    container.dataset.section = index;
    const heading = document.createElement("div");
    heading.className = "heading";
    const title = document.createElement("strong");
    title.textContent = `${this._label("section", "Section")} ${index + 1}`;
    heading.append(title, this._button(this._label("remove_section", "Remove section"), () => this._change(() => {
      this._value.sections.splice(index, 1);
    }), this._value.sections.length === 1));
    container.append(heading);
    const presets = { weekdays: WEEKDAYS.slice(0, 5), weekend: WEEKDAYS.slice(5), all: WEEKDAYS };
    const preset = Object.keys(presets).find((key) =>
      presets[key].length === section.days.length && presets[key].every((day) => section.days.includes(day))) ?? "custom";
    container.append(this._field(this._label("days", "Days"), this._select(`section_${index}_days`, [
      { value: "weekdays", label: this._label("weekdays", "Monday–Friday") },
      { value: "weekend", label: this._label("weekend", "Saturday–Sunday") },
      { value: "all", label: this._label("all", "Every day") },
      { value: "custom", label: this._label("custom", "Selected days") },
    ], preset, (value) => {
      if (presets[value]) section.days = [...presets[value]];
      this._render();
    })));
    const days = document.createElement("div");
    days.className = "inputs";
    WEEKDAYS.forEach((day) => {
      days.append(this._field(this._label(day, day), this._input(`section_${index}_${day}`, section.days.includes(day),
        (checked) => {
          section.days = checked ? [...section.days, day] : section.days.filter((item) => item !== day);
          this._render();
        }, "checkbox", false)));
    });
    container.append(days);
    const used = this._value.sections.flatMap((item) => item.days);
    if (section.days.length === 0 || section.days.some((day) => used.filter((item) => item === day).length > 1)) {
      const warning = document.createElement("p");
      warning.className = "hint";
      warning.textContent = this._label("day_conflict", "Select at least one day per section, with no day shared between sections.");
      container.append(warning);
    }
    const periods = section.periods;
    const nextSlot = () => {
      const slots = periods.map((period) => {
        const match = /^([01]\d|2[0-3]):(00|15|30|45)$/.exec(period.time);
        return match ? Number(match[1]) * 4 + Number(match[2]) / 15 : NaN;
      });
      return slots.every(Number.isFinite) ? Math.max(...slots) + 1 : 96;
    };
    let addPeriod;
    const updateAddPeriod = () => {
      addPeriod.disabled = this.disabled || periods.length >= 96 || nextSlot() >= 96;
    };
    const rows = document.createElement("div");
    rows.className = "schedule-periods";
    const headings = document.createElement("div");
    headings.className = "schedule-period-row schedule-period-headings";
    for (const [name, fallback] of [["start_time", "Start time"], ["temperature", "Temperature (°C)"]]) {
      const title = document.createElement("span");
      title.textContent = this._label(name, fallback);
      headings.append(title);
    }
    rows.append(headings);
    periods.forEach((period, periodIndex) => {
      const row = document.createElement("div");
      row.className = "schedule-period-row";
      const time = this._periodTime(`section_${index}_period_${periodIndex}_time`,
        period, periodIndex === 0, updateAddPeriod);
      const temperature = this._input(`section_${index}_period_${periodIndex}_temperature`, period.temperature,
        (value) => { period.temperature = value; }, "number");
      this._periodTemperatureInputs.push(temperature);
      temperature.step = "0.5";
      temperature.min = String(Math.max(0, settings.minimum ?? 0));
      temperature.max = String(settings.maximum);
      temperature.setAttribute("aria-label", this._label("temperature", "Temperature (°C)"));
      const remove = this._button("×", () => this._change(() => {
        periods.splice(periodIndex, 1);
      }), periodIndex === 0, this._label("remove_period", "Remove period"));
      remove.className = "schedule-period-remove";
      row.append(time, temperature, remove);
      rows.append(row);
    });
    container.append(rows);
    addPeriod = this._button(this._label("add_period", "Add period"), () => this._change(() => {
      const slot = nextSlot();
      periods.sort((a, b) => a.time.localeCompare(b.time));
      const time = `${String(Math.floor(slot / 4)).padStart(2, "0")}:${String(slot % 4 * 15).padStart(2, "0")}`;
      periods.push({ time, temperature: periods.at(-1).temperature });
    }));
    updateAddPeriod();
    container.append(addPeriod);
    parent.append(container);
  }
}

if (!customElements.get("ha-selector-grenton_thermostat")) {
  customElements.define("ha-selector-grenton_thermostat", GrentonThermostatEditor);
}

class GrentonShutterMeasurement extends GrentonEditor {
  disconnectedCallback() {
    clearInterval(this._timer);
    this._timer = undefined;
  }

  _render() {
    const settings = this.selector?.grenton_shutter_measurement;
    if (!settings) return;
    const signature = JSON.stringify(settings);
    if (this._clockSignature !== signature) {
      this._clockSignature = signature;
      this._clockStarted = performance.now();
      this._initialElapsed = settings.elapsed_ms;
    }
    clearInterval(this._timer);
    const parent = this._container();
    const counter = document.createElement("output");
    counter.className = "shutter-timer";
    counter.setAttribute("role", "timer");
    counter.setAttribute("aria-live", "off");
    counter.setAttribute("aria-label", this._text("shutter_measurement.elapsed", "Elapsed time"));
    let segmentCounter;
    const segmentLabel = settings.segment === "tilt"
      ? this._text("shutter_measurement.slat_elapsed", "Slat movement")
      : this._text(`shutter_measurement.travel_elapsed_${settings.direction}`, "Shutter travel");
    if (settings.segment != null) {
      segmentCounter = document.createElement("output");
      segmentCounter.className = "shutter-timer";
      segmentCounter.setAttribute("role", "timer");
      segmentCounter.setAttribute("aria-live", "off");
      segmentCounter.setAttribute("aria-label", segmentLabel);
    }
    const update = () => {
      const elapsed = this._initialElapsed + performance.now() - this._clockStarted;
      const seconds = Math.floor(elapsed / 1000);
      counter.textContent = `${settings.direction === "up" ? "↑" : "↓"} ${seconds} s`;
      if (segmentCounter) {
        const icon = settings.segment === "tilt" ? "↻" : (settings.direction === "up" ? "↑" : "↓");
        segmentCounter.textContent = `${icon} ${Math.floor(Math.max(0, elapsed - settings.segment_started_ms) / 1000)} s`;
      }
    };
    update();
    if (this.isConnected) this._timer = setInterval(update, 250);
    parent.append(counter);
    if (segmentCounter) {
      const label = document.createElement("span");
      label.textContent = segmentLabel;
      parent.append(label, segmentCounter);
    }
    const cancel = this._button(this._text("shutter_measurement.cancel", "Cancel"), () => {
      if (this.disabled || this._cancelling) return;
      this._cancelling = true;
      this._render();
      // Route cancellation through the widget's subentry flow for measurement cleanup.
      const stepPromise = this.hass.callApi("POST",
        `config/config_entries/subentries/flow/${encodeURIComponent(settings.flow_id)}`,
        { measurement: "cancel" });
      this.dispatchEvent(new CustomEvent("flow-update", {
        detail: { stepPromise }, bubbles: true, composed: true,
      }));
    }, this._cancelling);
    cancel.className = "shutter-cancel";
    cancel.addEventListener("keydown", (event) => {
      if (event.key === "Enter") event.stopPropagation();
    });
    parent.append(cancel);
  }
}

if (!customElements.get("ha-selector-grenton_shutter_measurement")) {
  customElements.define("ha-selector-grenton_shutter_measurement", GrentonShutterMeasurement);
}

class GrentonShutterTimings extends GrentonEditor {
  _prepareValue(value) {
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
  }

  _render() {
    const parent = this._container();
    const settings = this.selector?.grenton_shutter_timings || {};
    const format = new Intl.NumberFormat(this.hass?.language || "en", { maximumFractionDigits: 3 });
    const travelLabel = settings.direction === "up" ? "measured_travel_up"
      : settings.direction === "down" ? "measured_travel_down" : "measured_travel";
    const reference = (titleKey, fallbackTitle, rows, dataset, showMissing = false) => {
      const title = document.createElement("strong");
      title.textContent = this._text(`shutter_timings.${titleKey}`, fallbackTitle);
      const list = document.createElement("dl");
      list.className = "shutter-measured";
      for (const [key, label, fallback] of rows) {
        if (settings[key] == null && !showMissing) continue;
        const row = document.createElement("div"), term = document.createElement("dt"), value = document.createElement("dd");
        term.textContent = this._text(`shutter_timings.${label}`, fallback);
        value.dataset[dataset] = key;
        value.textContent = settings[key] == null ? "—" : `${format.format(settings[key] / 1000)} s (${settings[key]} ms)`;
        row.append(term, value);
        list.append(row);
      }
      parent.append(title, list);
    };
    if (settings.measured_ms != null) {
      reference("measured", "Measured times", [
        ["measured_ms", "measured_total", "Total"],
        ["measured_lamel_ms", "measured_lamel", "Slat movement"],
        ["measured_travel_ms", travelLabel, "Shutter travel"],
      ], "measured");
    }
    reference("configured", "Current settings", [
      ["configured_up_ms", "configured_up", "Opening travel time"],
      ["configured_down_ms", "configured_down", "Closing travel time"],
      ["configured_lamel_ms", "configured_lamel", "Slat movement time"],
    ], "configured", true);
    const controls = {};
    const value = this._value || {};
    const keepTotal = this._input("keep_total", value.keep_total !== false, (checked) => {
      this._value = { ...this._value, keep_total: checked };
      controls.total_ms.readOnly = !checked;
      if (!checked && Number.isFinite(this._value.travel_ms) && Number.isFinite(this._value.lamel_move_timeout)) {
        this._value.total_ms = this._value.travel_ms + this._value.lamel_move_timeout;
        controls.total_ms.value = this._value.total_ms;
      }
    }, "checkbox", false);
    const syncField = document.createElement("label"), syncLabel = document.createElement("span");
    syncField.className = "shutter-sync";
    syncLabel.textContent = this._text("shutter_timings.keep_total", "Keep total time unchanged");
    syncField.append(keepTotal, syncLabel);
    parent.append(syncField);
    const hint = document.createElement("p");
    hint.className = "hint";
    hint.textContent = this._text("shutter_timings.hint", "Keep the total fixed to link travel and slat times, or uncheck to edit them independently. Slat time is shared by opening and closing.");
    parent.append(hint);
    for (const [key, fallback] of [
      ["total_ms", "Total movement time (ms)"],
      ["travel_ms", "Shutter travel time (ms)"],
      ["lamel_move_timeout", "Slat movement time (ms)"],
    ]) {
      const input = this._input(key, value[key], (next) => {
        this._value = { ...this._value, [key]: next };
        const total = this._value.total_ms;
        const counterpart = key === "travel_ms" ? this._value.travel_ms : this._value.lamel_move_timeout;
        if (this._value.keep_total === false) {
          if (Number.isFinite(this._value.travel_ms) && Number.isFinite(this._value.lamel_move_timeout)) {
            this._value.total_ms = this._value.travel_ms + this._value.lamel_move_timeout;
            controls.total_ms.value = this._value.total_ms;
          }
        } else if (Number.isFinite(total) && Number.isFinite(counterpart)) {
          const derived = key === "travel_ms" ? "lamel_move_timeout" : "travel_ms";
          this._value[derived] = total - counterpart;
          controls[derived].value = this._value[derived];
        }
      }, "number");
      input.min = "1";
      input.max = {
        total_ms: "660000", travel_ms: "600000", lamel_move_timeout: "60000",
      }[key];
      input.step = "1";
      input.readOnly = key === "total_ms" && value.keep_total === false;
      controls[key] = input;
      const labelKey = key === "travel_ms" && settings.direction ? `travel_${settings.direction}_ms` : key;
      parent.append(this._field(this._text(`shutter_timings.${labelKey}`, fallback), input));
    }
    const adaptOpposite = this._input("adapt_opposite", value.adapt_opposite === true, (checked) => {
      this._value = { ...this._value, adapt_opposite: checked };
    }, "checkbox", false);
    const adaptField = document.createElement("label"), adaptLabel = document.createElement("span");
    adaptField.className = "shutter-sync";
    const adaptKey = settings.direction === "up" ? "adapt_closing" : settings.direction === "down" ? "adapt_opening" : "adapt_opposite";
    adaptLabel.textContent = this._text(`shutter_timings.${adaptKey}`, "Adjust opposite-direction travel time");
    adaptField.append(adaptOpposite, adaptLabel);
    const adaptHint = document.createElement("p");
    adaptHint.className = "hint";
    adaptHint.textContent = this._text("shutter_timings.adapt_hint", "Preserves the opposite direction's total runtime when slat time changes.");
    parent.append(adaptField, adaptHint);
  }
}

if (!customElements.get("ha-selector-grenton_shutter_timings")) {
  customElements.define("ha-selector-grenton_shutter_timings", GrentonShutterTimings);
}
