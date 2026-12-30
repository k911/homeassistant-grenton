import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const component = new URL("../custom_components/homeassistant_grenton/", import.meta.url);
const source = readFileSync(new URL("frontend/scene-editor.js", component), "utf8");

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.dataset = {};
    this.listeners = {};
    this.attributes = {};
    this.value = "";
  }

  get childElementCount() { return this.children.length; }
  get textContent() { return (this.text ?? "") + this.children.map((child) => child.textContent).join(""); }
  set textContent(text) { this.text = text; }

  append(...children) {
    for (const child of children) {
      child.parent = this;
      this.children.push(child);
    }
  }

  replaceChildren(...children) {
    this.children = [];
    this.append(...children);
  }

  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(name, listener) { this.listeners[name] = listener; }
  fire(name, detail) { this.listeners[name]?.({ detail, stopPropagation() {} }); }
  showModal() { this.open = true; }
  close() { this.open = false; this.fire("close"); }
  focus() { this.focused = true; }
  remove() { this.parent.children = this.parent.children.filter((child) => child !== this); }
  querySelectorAll() { return descendants(this).filter((node) => node.dataset.rcluAction); }
}

function descendants(node) { return [node, ...node.children.flatMap(descendants)]; }

function device(id, label, type, events, locked = []) {
  return { id, label, type, search: `${label} ${id}`, attributes: ["Value"], events, locked };
}

const input = device("DIN1", "Front button", "DIN", [
  { name: "OnClick", slot: 1 }, { name: "OnClickAlias", slot: 1 }, { name: "OnHold", slot: 2 },
], [{ event: "OnClick", attributes: [] }]);
const output = device("POW2", "Hall light", "POW", [
  { name: "OnChange", slot: 1 }, { name: "OnChangeAlias", slot: 1 },
]);
const otherInput = device("DIN3", "Kitchen button", "DIN", [{ name: "OnHold", slot: 2 }]);

function selector(name, config, value) {
  const elements = new Map();
  vm.runInNewContext(source, {
    HTMLElement: class {}, structuredClone,
    CustomEvent: class { constructor(type, options) { this.type = type; Object.assign(this, options); } },
    document: { createElement: (tag) => new Element(tag) },
    customElements: {
      get: (name) => elements.get(name),
      define: (name, cls) => elements.set(name, cls),
    },
  });
  const widget = Object.create(elements.get(`ha-selector-grenton_${name}`).prototype);
  widget.shadowRoot = new Element("shadow");
  widget.getRootNode = () => null;
  widget._selector = { [`grenton_${name}`]: config };
  widget._value = value;
  widget.emitted = [];
  widget.dispatchEvent = (event) => widget.emitted.push(event.detail.value);
  widget._render();
  return widget;
}

function editor(devices, rows = []) { return selector("rclu_events", { devices }, rows); }
function find(node, rule) { return descendants(node).find(rule); }
function items(node, key) { return descendants(node).filter((child) => child.dataset[key]); }
function action(widget, key) {
  const button = find(widget.shadowRoot, child => child.dataset.rcluAction === key);
  assert.ok(button, `Action ${key} exists`);
  return button;
}
function click(node, text) {
  const button = find(node, (child) => child.tag === "button" && child.textContent === text);
  assert.ok(button, `Button ${text} exists`);
  button.fire("click");
}
function setValue(input, value) { input.value = value; input.fire("input"); }
function check(node, value) { node.checked = value; node.fire("change"); }
function dialog(widget) { return find(widget.shadowRoot, (child) => child.tag === "dialog"); }
function plain(value) { return JSON.parse(JSON.stringify(value)); }

function keydown(target, key) {
  const event = {
    key,
    stopped: false,
    prevented: false,
    stopPropagation() { this.stopped = true; },
    preventDefault() { this.prevented = true; },
  };
  for (let node = target; node && !event.stopped; node = node.parent) {
    node.listeners.keydown?.(event);
  }
  return event;
}

function pressEnter(button) {
  assert.equal(button.type, "button");
  assert.equal(keydown(button, "Enter").prevented, false);
  button.fire("click");
}

test("the picker starts empty and stages only devices explicitly checked across filters", () => {
  const widget = editor([output, otherInput]);
  click(widget.shadowRoot, "Add devices");
  let picker = dialog(widget);
  assert.ok(items(picker, "device").every(({ children }) => !children[0].checked));
  click(picker, "Apply");
  assert.equal(items(widget.shadowRoot, "device").length, 0);

  click(widget.shadowRoot, "Add devices");
  picker = dialog(widget);
  const type = find(picker, (node) => node.tag === "select");
  const search = find(picker, (node) => node.type === "search");
  type.value = "Digital IN";
  type.fire("change");
  assert.deepEqual(items(picker, "device").map(({ dataset }) => dataset.device), ["DIN3"]);
  check(items(picker, "device")[0].children[0], true);
  type.value = "";
  type.fire("change");
  setValue(search, "hall POW2");
  assert.deepEqual(items(picker, "device").map(({ dataset }) => dataset.device), ["POW2"]);
  check(items(picker, "device")[0].children[0], true);
  assert.deepEqual(widget.emitted, []);
  click(picker, "Apply");
  assert.deepEqual(items(widget.shadowRoot, "device").map(({ dataset }) => dataset.device), ["POW2", "DIN3"]);
  assert.deepEqual(widget.emitted, []);
});

test("event editing preserves YAML slots and publishes only after applying", () => {
  const widget = editor([input]);
  action(widget, "device:DIN1").fire("click");
  let popup = dialog(widget);
  assert.deepEqual(items(popup, "event").map(({ dataset }) => dataset.event), ["OnHold"]);
  assert.equal(items(popup, "event")[0].children[0].checked, false);
  check(items(popup, "event")[0].children[0], true);
  click(popup, "Cancel");
  assert.deepEqual(widget.emitted, []);

  action(widget, "device:DIN1").fire("click");
  popup = dialog(widget);
  check(items(popup, "event")[0].children[0], true);
  const attributes = find(popup, (node) => node.tag === "ha-selector");
  attributes.fire("value-changed", { value: ["Value"] });
  assert.deepEqual(widget.emitted, []);
  click(popup, "Apply");
  assert.deepEqual(plain(widget.emitted), [[{ object: "DIN1", event: "OnHold", attributes: ["Value"] }]]);
  const [locked, editable] = items(widget.shadowRoot, "subscription");
  assert.match(locked.textContent, /OnClick🔒/);
  assert.match(editable.textContent, /OnHoldValue/);
  assert.equal(action(widget, "remove-event:DIN1:OnHold").attributes["aria-label"],
    "Remove event · OnHold · Front button");
});

test("unchecking subscribed devices removes UI rows and retains YAML rows", () => {
  const widget = editor([input, output], [
    { object: "DIN1", event: "OnHold", attributes: ["Value"] },
    { object: "POW2", event: "OnChange", attributes: [] },
  ]);
  click(widget.shadowRoot, "Add devices");
  let picker = dialog(widget);
  assert.ok(items(picker, "device").every(({ children }) => children[0].checked));
  items(picker, "device").forEach(({ children }) => check(children[0], false));
  click(picker, "Cancel");
  assert.deepEqual(widget.emitted, []);
  click(widget.shadowRoot, "Add devices");
  picker = dialog(widget);
  items(picker, "device").forEach(({ children }) => check(children[0], false));
  click(picker, "Apply");
  assert.deepEqual(plain(widget.emitted), [[]]);
  assert.deepEqual(items(widget.shadowRoot, "device").map(({ dataset }) => dataset.device), ["DIN1"]);
  assert.match(widget.shadowRoot.textContent, /OnClick🔒/);
});

test("existing attributes stay selected and aliases sharing a slot cannot be selected together", () => {
  const widget = editor([output], [{ object: "POW2", event: "OnChange", attributes: ["Value"] }]);
  action(widget, "device:POW2").fire("click");
  const popup = dialog(widget);
  const [event, alias] = items(popup, "event").map(({ children }) => children[0]);
  assert.equal(event.checked, true);
  assert.equal(alias.disabled, true);
  const attributes = find(popup, (node) => node.tag === "ha-selector" && !node.hidden);
  assert.deepEqual(plain(attributes.value), ["Value"]);
  click(popup, "Apply");
  assert.deepEqual(widget.emitted, []);
});

test("the English type labels match the rows and group catalog aliases in the picker", () => {
  const types = ["AnalogIN", "DIN", "DOU", "DOUT", "ONE_WIRE_HUB", "PowerSupplyVoltage", "CustomSensor"];
  const devices = types.map(type => device(type, type, type, [{ name: "OnChange", slot: 1 }]));
  const widget = editor(devices, [{ object: "DIN", event: "OnChange", attributes: [] }]);
  widget._hass = { language: "pl" };
  assert.match(widget.shadowRoot.textContent, /Digital IN/);
  click(widget.shadowRoot, "Add devices");
  const picker = dialog(widget);
  const filter = find(picker, node => node.tag === "select");
  assert.deepEqual(filter.children.map(option => option.textContent), [
    "All types", "Analog IN", "Custom Sensor", "Digital IN", "Digital OUT", "One Wire Hub", "Power Supply Voltage",
  ]);
  filter.value = "Digital OUT";
  filter.fire("change");
  assert.deepEqual(items(picker, "device").map(node => node.dataset.device), ["DOU", "DOUT"]);
  assert.ok(items(picker, "device").every(node => node.textContent.includes("Digital OUT")));
  assert.deepEqual(widget.emitted, []);
});

test("the picker distinguishes One Wire hubs from sensors and groups both LED RGBW models", () => {
  const types = ["ONE_WIRE_HUB", "ONEW_SENSOR", "LED_RGBW_DIN", "LED_RGBW_FM", "LEDRGB", "LED_CCT", "LED_CHANNEL"];
  const devices = types.map(type => device(type, type, type, [{ name: "OnChange", slot: 1 }]));
  const widget = editor(devices);
  click(widget.shadowRoot, "Add devices");
  const picker = dialog(widget);
  const filter = find(picker, node => node.tag === "select");
  assert.deepEqual(filter.children.map(option => option.textContent), ["All types", "LED", "One Wire", "One Wire Hub"]);
  filter.value = "One Wire";
  filter.fire("change");
  const [sensor] = items(picker, "device");
  assert.deepEqual(items(picker, "device").map(row => row.dataset.device), ["ONEW_SENSOR"]);
  assert.match(sensor.textContent, /One Wire Sensor/);

  filter.value = "One Wire Hub";
  filter.fire("change");
  const [hub] = items(picker, "device");
  assert.deepEqual(items(picker, "device").map(row => row.dataset.device), ["ONE_WIRE_HUB"]);
  assert.match(hub.textContent, /One Wire Hub/);

  filter.value = "LED";
  filter.fire("change");
  assert.deepEqual(items(picker, "device").map(row => row.dataset.device).sort(),
    ["LEDRGB", "LED_CCT", "LED_CHANNEL", "LED_RGBW_DIN", "LED_RGBW_FM"]);
  assert.deepEqual(widget.emitted, []);
});

test("device rows preserve their disclosure state when configuring events", () => {
  const widget = editor([input, output], [{ object: "POW2", event: "OnChange", attributes: [] }]);
  const toggle = action(widget, "toggle:DIN1");
  const panel = find(widget.shadowRoot, node => node.id === toggle.attributes["aria-controls"]);
  assert.equal(toggle.attributes["aria-expanded"], "true");
  toggle.fire("click");
  assert.equal(toggle.attributes["aria-expanded"], "false");
  assert.equal(panel.hidden, true);
  assert.equal(action(widget, "toggle:POW2").attributes["aria-expanded"], "true");
  action(widget, "device:DIN1").fire("click");
  click(dialog(widget), "Apply");
  assert.equal(action(widget, "toggle:DIN1").attributes["aria-expanded"], "false");
  assert.ok(action(widget, "device:DIN1").focused);
  action(widget, "toggle:DIN1").fire("click");
  assert.equal(action(widget, "toggle:DIN1").attributes["aria-expanded"], "true");
  assert.deepEqual(widget.emitted, []);
});

test("Enter activates event-list controls without submitting the enclosing HA form", () => {
  const editable = { object: "DIN1", event: "OnHold", attributes: [] };
  const other = { object: "POW2", event: "OnChange", attributes: [] };
  const widget = editor([input, output], [editable, other]);
  const form = new Element("step-flow-form");
  form.append(widget.shadowRoot);
  const outerKeys = [];
  form.addEventListener("keydown", ({ key }) => outerKeys.push(key));

  const disclosure = action(widget, "toggle:DIN1");
  assert.equal(keydown(disclosure, "Tab").prevented, false);
  assert.deepEqual(outerKeys.splice(0), ["Tab"]);
  pressEnter(disclosure);
  assert.equal(action(widget, "toggle:DIN1").attributes["aria-expanded"], "false");
  pressEnter(action(widget, "device:DIN1"));
  let popup = dialog(widget);
  assert.equal(popup.open, true);
  pressEnter(find(popup, (node) => node.tag === "button" && node.textContent === "Apply"));
  assert.equal(dialog(widget), undefined);
  assert.equal(action(widget, "toggle:DIN1").attributes["aria-expanded"], "false");
  assert.deepEqual(widget.emitted, []);

  pressEnter(action(widget, "toggle:DIN1"));
  pressEnter(action(widget, "remove-event:DIN1:OnHold"));
  pressEnter(action(widget, "remove-device:POW2"));
  assert.deepEqual(plain(widget.emitted), [[other], []]);
  assert.match(widget.shadowRoot.textContent, /OnClick🔒/);

  const add = action(widget, "devices");
  widget.shadowRoot.activeElement = add;
  pressEnter(add);
  popup = dialog(widget);
  const search = find(popup, (node) => node.type === "search");
  assert.equal(keydown(search, "Enter").prevented, false);
  assert.equal(keydown(search, "Escape").prevented, false);
  popup.close();
  assert.ok(add.focused);
  assert.deepEqual(outerKeys, []);
  assert.deepEqual(plain(widget.emitted), [[other], []]);
});

test("entity and script rows offer explicit actions and show YAML ownership", () => {
  const widget = selector("rclu_shares", { kind: "entities", rows: [
    { alias: "fixed", target: "sensor.fixed", locked: true },
    { alias: "desk", target: "light.desk", locked: false },
  ] });
  assert.match(widget.shadowRoot.textContent, /fixed🔒/);
  assert.deepEqual(items(widget.shadowRoot, "rcluAction").map(node => node.dataset.rcluAction),
    ["edit:desk", "remove:desk", "add"]);
  assert.deepEqual(widget.emitted, []);
  action(widget, "edit:desk").fire("click");
  assert.equal(action(widget, "edit:desk").attributes["aria-pressed"], "true");
  assert.match(widget.shadowRoot.textContent, /Select Continue\./);
  action(widget, "remove:desk").fire("click");
  assert.equal(action(widget, "edit:desk").attributes["aria-pressed"], "false");
  assert.equal(action(widget, "remove:desk").attributes["aria-pressed"], "true");
  assert.match(widget.shadowRoot.textContent, /Select Continue to remove this alias\./);
  assert.deepEqual(plain(widget.emitted), [{ action: "edit", alias: "desk" }, { action: "remove", alias: "desk" }]);

  const scripts = selector("rclu_shares", { kind: "scripts", rows: [] });
  assert.match(scripts.shadowRoot.textContent, /No exposed scripts/);
  click(scripts.shadowRoot, "Add script");
  assert.deepEqual(plain(scripts.emitted), [{ action: "add" }]);
});

test("Add entity and Add script pass their action to the enclosing HA form and submit", async () => {
  for (const kind of ["entities", "scripts"]) {
    const widget = selector("rclu_shares", { kind, rows: [] });
    const submitted = [];
    let data;
    const step = { localName: "step-flow-form", submit: async () => submitted.push(data) };
    const outerSelector = { parentElement: step };
    widget.getRootNode = () => ({ host: outerSelector });
    widget.dispatchEvent = (event) => {
      assert.equal(event.type, "value-changed");
      assert.ok(event.bubbles && event.composed);
      data = { share: plain(event.detail.value) };
    };

    const add = action(widget, "add");
    assert.equal(add.type, "button");
    let stopped = false;
    add.listeners.keydown({ key: "Enter", stopPropagation: () => { stopped = true; } });
    assert.ok(stopped);
    assert.deepEqual(submitted, []);
    await add.listeners.click();
    assert.deepEqual(submitted, [{ share: { action: "add" } }]);
    assert.doesNotMatch(widget.shadowRoot.textContent, /Select Continue/);
  }
});

test("Edit opens the existing target once while Remove waits for confirmation", async () => {
  const widget = selector("rclu_shares", { kind: "entities", rows: [
    { alias: "desk", target: "light.desk", locked: false },
  ] });
  const submitted = [];
  let release;
  const pending = new Promise((resolve) => { release = resolve; });
  widget.parentElement = {
    localName: "step-flow-form",
    submit() {
      submitted.push(plain(widget.emitted.at(-1)));
      return pending;
    },
  };
  const editing = action(widget, "edit:desk").listeners.click();
  await action(widget, "edit:desk").listeners.click();
  assert.deepEqual(submitted, [{ action: "edit", alias: "desk" }]);
  release();
  await editing;
  await action(widget, "remove:desk").listeners.click();
  assert.deepEqual(plain(widget.emitted.at(-1)), { action: "remove", alias: "desk" });
  assert.deepEqual(submitted, [{ action: "edit", alias: "desk" }]);
});
