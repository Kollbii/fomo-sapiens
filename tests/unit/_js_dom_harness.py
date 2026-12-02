"""Shared Node.js ES-module fake DOM harness for dashboard JavaScript unit tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DASHBOARD_DIR = REPO_ROOT / "src" / "web" / "static" / "js" / "dashboard"

BASE_DOM_PREAMBLE = """
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";

const ROOT = process.env.DASHBOARD_ROOT;
const modUrl = (name) => pathToFileURL(`${ROOT}/${name}`).href;

const store = {};
const fetchCalls = [];
let nextFetchImpl = async (url, init) => {
  fetchCalls.push({ url: String(url), init: init || {} });
  return {
    ok: true,
    status: 200,
    text: async () => JSON.stringify({}),
  };
};

class FakeClassList {
  constructor(owner) {
    this.owner = owner;
    this._set = new Set();
  }
  _syncFromString(str) {
    this._set = new Set(String(str || "").split(/\\s+/).filter(Boolean));
  }
  _syncToOwner() {
    this.owner._className = Array.from(this._set).join(" ");
  }
  add(...names) {
    for (const n of names) {
      if (n) this._set.add(String(n));
    }
    this._syncToOwner();
  }
  remove(...names) {
    for (const n of names) this._set.delete(String(n));
    this._syncToOwner();
  }
  toggle(name, force) {
    if (force === true) this._set.add(name);
    else if (force === false) this._set.delete(name);
    else if (this._set.has(name)) this._set.delete(name);
    else this._set.add(name);
    this._syncToOwner();
    return this._set.has(name);
  }
  contains(name) {
    return this._set.has(name);
  }
}

class FakeStyle {
  constructor() {
    this._props = {};
  }
  setProperty(name, val) {
    this._props[String(name)] = String(val);
    this[String(name)] = String(val);
  }
  getPropertyValue(name) {
    if (Object.prototype.hasOwnProperty.call(this._props, name)) return this._props[name];
    return Object.prototype.hasOwnProperty.call(this, name) ? String(this[name] || "") : "";
  }
  removeProperty(name) {
    delete this._props[name];
    delete this[name];
  }
}

function matchesSingleSelector(el, selector) {
  if (!el || !selector) return false;
  if (selector.startsWith(".")) {
    return Boolean(el.classList && el.classList.contains(selector.slice(1)));
  }
  if (selector.startsWith("#")) {
    return el.id === selector.slice(1);
  }
  const attrMatch = selector.match(/^\\[([a-zA-Z0-9_-]+)(?:=["']?([^"'\\]]*)["']?)?\\]$/);
  if (attrMatch) {
    const key = attrMatch[1];
    let val = el.getAttribute ? el.getAttribute(key) : null;
    if (val === null && key === "value" && el.value !== undefined) {
      val = String(el.value);
    }
    if (val === null) return false;
    return attrMatch[2] === undefined ? true : val === attrMatch[2];
  }
  return el.tagName === selector.toUpperCase();
}

function matchesCompoundSelector(el, selector) {
  const parts = String(selector || "").trim().split(/\\s+/);
  if (parts.length === 1) {
    const segs = parts[0].match(/(?:#[^.#\\[]+|\\.[^.#\\[]+|\\[[^\\]]+\\]|[^.#\\[]+)/g) || [];
    return segs.length > 0 && segs.every((s) => matchesSingleSelector(el, s));
  }
  if (!matchesCompoundSelector(el, parts[parts.length - 1])) return false;
  let cur = el.parentNode;
  for (let i = parts.length - 2; i >= 0; i--) {
    while (cur && !matchesCompoundSelector(cur, parts[i])) {
      cur = cur.parentNode;
    }
    if (!cur) return false;
    cur = cur.parentNode;
  }
  return true;
}

class FakeNode {
  constructor(tagName = "div", id = "") {
    this.tagName = String(tagName).toUpperCase();
    this.id = id;
    this._className = "";
    this.classList = new FakeClassList(this);
    this.attributes = {};
    this.style = new FakeStyle();
    this.dataset = {};
    this.children = [];
    this.options = [];
    this._listeners = { capture: {}, bubble: {} };
    this.value = "";
    this.textContent = "";
    this._innerHTML = "";
    this.checked = false;
    this.disabled = false;
    this.selected = false;
    this.hidden = false;
    this.inert = false;
    this.title = "";
    this.type = "";
    this.min = "";
    this.max = "";
    this.scrollTop = 0;
    this.scrollLeft = 0;
    this.scrollHeight = 400;
    this.clientHeight = 200;
    this.clientWidth = 260;
    this.parentNode = null;
    this.focused = false;
    this._rectFn = null;
    this._rectBottom = 300;
    this.data = null;
  }
  get className() {
    return this._className;
  }
  set className(val) {
    this._className = String(val || "");
    this.classList._syncFromString(this._className);
  }
  get innerHTML() {
    return this._innerHTML;
  }
  set innerHTML(val) {
    this._innerHTML = String(val || "");
    if (this._innerHTML === "") {
      for (const ch of this.children) ch.parentNode = null;
      this.children = [];
      this.options = [];
    }
  }
  get nextElementSibling() {
    if (!this.parentNode) return null;
    const idx = this.parentNode.children.indexOf(this);
    return idx >= 0 && idx + 1 < this.parentNode.children.length
      ? this.parentNode.children[idx + 1]
      : null;
  }
  get previousElementSibling() {
    if (!this.parentNode) return null;
    const idx = this.parentNode.children.indexOf(this);
    return idx > 0 ? this.parentNode.children[idx - 1] : null;
  }
  setAttribute(name, val) {
    this.attributes[name] = String(val);
    if (name === "data-strategy-preset") this.dataset.strategyPreset = String(val);
  }
  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attributes, name)
      ? this.attributes[name]
      : null;
  }
  removeAttribute(name) {
    delete this.attributes[name];
  }
  appendChild(child) {
    if (!child) return child;
    if (child.parentNode && child.parentNode !== this) {
      child.parentNode.removeChild(child);
    }
    child.parentNode = this;
    if (!this.children.includes(child)) {
      this.children.push(child);
    }
    if (this.tagName === "SELECT" && child.tagName === "OPTION") {
      if (!this.options.includes(child)) {
        this.options.push(child);
      }
      if (child.selected || this.options.length === 1) {
        this.value = child.value;
      }
    } else if (child.tagName === "OPTION" && !this.options.includes(child)) {
      this.options.push(child);
    }
    return child;
  }
  removeChild(child) {
    const idx = this.children.indexOf(child);
    if (idx !== -1) {
      this.children.splice(idx, 1);
      child.parentNode = null;
    }
    const optIdx = this.options.indexOf(child);
    if (optIdx !== -1) this.options.splice(optIdx, 1);
    return child;
  }
  remove() {
    if (this.parentNode) {
      this.parentNode.removeChild(this);
    }
  }
  contains(node) {
    let cur = node;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentNode;
    }
    return false;
  }
  focus() {
    this.focused = true;
    if (globalThis.document) {
      globalThis.document.activeElement = this;
    }
  }
  scrollIntoView() {
    if (Array.isArray(globalThis.__scrollIntoViewCalls)) {
      globalThis.__scrollIntoViewCalls.push(
        this.id || this.getAttribute("data-panel-id") || this.tagName
      );
    }
  }
  getBoundingClientRect() {
    if (typeof this._rectFn === "function") return this._rectFn();
    return {
      left: 0,
      top: 0,
      right: 1000,
      bottom: this._rectBottom,
      width: 1000,
      height: this._rectBottom,
    };
  }
  addEventListener(type, fn, useCapture = false) {
    const bucket = useCapture ? this._listeners.capture : this._listeners.bubble;
    if (!bucket[type]) bucket[type] = [];
    bucket[type].push(fn);
  }
  removeEventListener(type, fn, useCapture = false) {
    const bucket = useCapture ? this._listeners.capture : this._listeners.bubble;
    const list = bucket[type];
    if (!list) return;
    bucket[type] = list.filter((f) => f !== fn);
  }
  dispatchEvent(ev) {
    const eventObj = ev || { type: "" };
    const isPlain = typeof Event === "undefined" || !(eventObj instanceof Event);
    if (!eventObj.target) eventObj.target = this;
    if (isPlain || typeof eventObj.preventDefault !== "function") {
      eventObj.defaultPrevented = Boolean(eventObj.defaultPrevented);
      eventObj.preventDefault = () => {
        eventObj.defaultPrevented = true;
      };
    }
    let stopped = false;
    if (isPlain || typeof eventObj.stopPropagation !== "function") {
      eventObj.stopPropagation = () => {
        stopped = true;
      };
    }
    const chain = [];
    let cur = this;
    while (cur) {
      chain.push(cur);
      cur = cur.parentNode;
    }
    for (let i = chain.length - 1; i >= 0; i--) {
      if (stopped) break;
      const node = chain[i];
      const handlers = (node._listeners.capture[eventObj.type] || []).slice();
      for (const fn of handlers) {
        if (isPlain) eventObj.currentTarget = node;
        fn.call(node, eventObj);
      }
    }
    for (let i = 0; i < chain.length; i++) {
      if (stopped) break;
      const node = chain[i];
      const handlers = (node._listeners.bubble[eventObj.type] || []).slice();
      for (const fn of handlers) {
        if (isPlain) eventObj.currentTarget = node;
        fn.call(node, eventObj);
      }
    }
    return !eventObj.defaultPrevented;
  }
  closest(selector) {
    let cur = this;
    while (cur) {
      if (matchesCompoundSelector(cur, selector)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }
  querySelector(selector) {
    const all = this.querySelectorAll(selector);
    return all.length ? all[0] : null;
  }
  querySelectorAll(selector) {
    const out = [];
    for (const ch of this.children) {
      if (matchesCompoundSelector(ch, selector)) out.push(ch);
      out.push(...ch.querySelectorAll(selector));
    }
    return out;
  }
}

const FakeElement = FakeNode;
globalThis.Node = FakeNode;
globalThis.Element = FakeNode;

globalThis.Event = class FakeEvent {
  constructor(type) {
    this.type = type;
  }
};
globalThis.CustomEvent = class FakeCustomEvent {
  constructor(type, init = {}) {
    this.type = type;
    this.detail = init.detail;
  }
};
"""


def run_node_scenario(
    preamble: str,
    script_body: str,
    *,
    timeout: int = 20,
    skip_if_missing_node: bool = True,
) -> dict[str, Any]:
    """Execute one Node.js ES-module test scenario against the shared fake DOM harness."""
    node_bin = shutil.which("node")
    if not node_bin:
        if skip_if_missing_node:
            pytest.skip("Node.js binary not found on PATH for JS unit tests")
        pytest.fail("Node.js binary not found on PATH for JS unit tests")

    full_script = BASE_DOM_PREAMBLE + "\n" + preamble + "\n" + script_body
    env = os.environ.copy()
    env["DASHBOARD_ROOT"] = str(DASHBOARD_DIR).replace("\\", "/")
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", full_script],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        pytest.fail(
            f"Node ES-module test failed (rc={proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    lines = [line for line in proc.stdout.strip().splitlines() if line.strip()]
    parsed: dict[str, Any] = json.loads(lines[-1]) if lines else {}
    return parsed
