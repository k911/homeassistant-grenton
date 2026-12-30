import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../custom_components/homeassistant_grenton/frontend/scene-editor.js", import.meta.url), "utf8");

class Element {
  constructor(localName) {
    this.localName = localName;
    this.children = [];
    this.listeners = {};
    this.style = { display: "" };
  }

  append(...children) {
    for (const child of children) {
      child.parentElement = this;
      this.children.push(child);
    }
  }

  replaceChildren(...children) {
    this.children = [];
    this.append(...children);
  }

  remove() {
    const parent = this.parentElement;
    parent.children = parent.children.filter(child => child !== this);
  }

  setAttribute(name, value) { this[name] = value; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
}

function setup({ footer = true } = {}) {
  const elements = new Map();
  vm.runInNewContext(source, {
    HTMLElement: class {},
    document: { createElement: name => new Element(name) },
    customElements: {
      get: name => elements.get(name),
      define: (name, constructor) => elements.set(name, constructor),
    },
  });
  const flow = new Element("dialog-data-entry-flow");
  const nativeFooter = footer ? new Element("ha-dialog-footer") : undefined;
  flow.shadowRoot = { querySelector: () => nativeFooter };
  flow.closed = 0;
  flow.closeDialog = () => { flow.closed++; };
  const field = new Element("ha-form-selector");
  field.style.display = "block";
  field.getRootNode = () => ({ host: flow });
  const selector = new Element("ha-selector");
  field.append(selector);
  const control = Object.create(elements.get("ha-selector-grenton_flow_cancel").prototype);
  control.getRootNode = () => ({ host: selector });
  control.shadowRoot = new Element("shadow-root");
  control.dispatchEvent = () => assert.fail("Cancel must not emit form input");
  control._localizeValue = () => "Anuluj";
  control._render();
  return { control, field, flow, nativeFooter };
}

test("the native footer receives one localized Cancel action that closes the flow", () => {
  const { control, field, flow, nativeFooter } = setup();
  const [button] = nativeFooter.children;
  assert.equal(button.slot, "secondaryAction");
  assert.equal(button.textContent, "Anuluj");
  assert.equal(field.style.display, "none");

  control._localizeValue = () => "Cancel";
  control._render();
  assert.deepEqual(nativeFooter.children, [button]);
  assert.equal(button.textContent, "Cancel");
  button.listeners.click();
  assert.equal(flow.closed, 1);
  control.disconnectedCallback();
  assert.deepEqual(nativeFooter.children, []);
  assert.equal(field.style.display, "block");
});

test("the fallback Cancel button stays inside the form and does not submit it", () => {
  const { control, field, flow } = setup({ footer: false });
  const button = control.shadowRoot.children[1].children[0];
  assert.equal(button.type, "button");
  assert.equal(button.className, "flow-cancel");
  assert.equal(field.style.display, "block");
  let stopped = false;
  button.listeners.keydown({ key: "Enter", stopPropagation: () => { stopped = true; } });
  assert.ok(stopped);
  control._disabled = true;
  control._render();
  assert.ok(button.disabled);
  button.listeners.click();
  assert.equal(flow.closed, 0);
  control._disabled = false;
  control._render();
  button.listeners.click();
  assert.equal(flow.closed, 1);
});
