/**
 * Shared Node.js ES-module fake DOM, EventSource, and Plotly harness for dashboard JS unit tests.
 */

export class FakeClassList {
  constructor(owner) {
    this.owner = owner;
    this._set = new Set();
  }

  _syncFromString(str) {
    this._set = new Set(String(str || "").split(/\s+/).filter(Boolean));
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

export class FakeStyle {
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

function camelToDataAttr(prop) {
  return "data-" + String(prop).replace(/[A-Z]/g, (m) => "-" + m.toLowerCase());
}

function dataAttrToCamel(attr) {
  return String(attr)
    .slice(5)
    .replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
}

function matchesSingleSelector(el, selector) {
  if (!el || !selector) return false;
  if (selector.startsWith(".")) {
    return Boolean(el.classList && el.classList.contains(selector.slice(1)));
  }
  if (selector.startsWith("#")) {
    return el.id === selector.slice(1);
  }
  const attrMatch = selector.match(/^\[([a-zA-Z0-9_-]+)(?:=["']?([^"'\]]*)["']?)?\]$/);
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
  const parts = String(selector || "").trim().split(/\s+/);
  if (parts.length === 1) {
    const segs = parts[0].match(/(?:#[^.#\[]+|\.[^.#\[]+|\[[^\]]+\]|[^.#\[]+)/g) || [];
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

export class FakeNode {
  constructor(tagName = "div", id = "") {
    this.tagName = String(tagName).toUpperCase();
    this.id = id;
    this._className = "";
    this.classList = new FakeClassList(this);
    this.attributes = {};
    this._rawDataset = {};
    this._datasetProxy = null;
    this.style = new FakeStyle();
    this.children = [];
    this.options = [];
    this._listeners = { capture: {}, bubble: {} };
    this.value = "";
    this._textContent = "";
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

  get dataset() {
    if (!this._datasetProxy) {
      const node = this;
      this._datasetProxy = new Proxy(node._rawDataset, {
        set(target, prop, value) {
          target[prop] = String(value);
          node.attributes[camelToDataAttr(prop)] = String(value);
          return true;
        },
        get(target, prop) {
          if (Object.prototype.hasOwnProperty.call(target, prop)) return target[prop];
          const attr = camelToDataAttr(prop);
          return Object.prototype.hasOwnProperty.call(node.attributes, attr)
            ? node.attributes[attr]
            : undefined;
        },
        deleteProperty(target, prop) {
          delete target[prop];
          delete node.attributes[camelToDataAttr(prop)];
          return true;
        },
      });
    }
    return this._datasetProxy;
  }

  set dataset(v) {
    this._rawDataset = v && typeof v === "object" ? { ...v } : {};
    for (const [k, val] of Object.entries(this._rawDataset)) {
      this.attributes[camelToDataAttr(k)] = String(val);
    }
    this._datasetProxy = null;
  }

  get textContent() {
    if (this._textContent !== undefined && this._textContent !== "") return this._textContent;
    if (this.children && this.children.length) {
      return this.children.map((c) => c.textContent || "").join("");
    }
    return this._textContent || "";
  }

  set textContent(val) {
    this._textContent = val === undefined || val === null ? "" : String(val);
    if (this._textContent === "") {
      for (const ch of this.children) ch.parentNode = null;
      this.children = [];
      this.options = [];
    }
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
    const key = String(name);
    const strVal = String(val);
    this.attributes[key] = strVal;
    if (key.startsWith("data-")) {
      this._rawDataset[dataAttrToCamel(key)] = strVal;
    }
  }

  getAttribute(name) {
    const key = String(name);
    return Object.prototype.hasOwnProperty.call(this.attributes, key)
      ? this.attributes[key]
      : null;
  }

  hasAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attributes, String(name));
  }

  removeAttribute(name) {
    const key = String(name);
    delete this.attributes[key];
    if (key.startsWith("data-")) {
      delete this._rawDataset[dataAttrToCamel(key)];
    }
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

  replaceChildren(...nodes) {
    for (const ch of this.children) ch.parentNode = null;
    this.children = [];
    this.options = [];
    for (const n of nodes) this.appendChild(n);
  }

  replaceWith(...nodes) {
    if (!this.parentNode) return;
    const parent = this.parentNode;
    const idx = parent.children.indexOf(this);
    if (idx === -1) return;
    this.parentNode = null;
    const clean = nodes.filter(Boolean);
    for (const n of clean) n.parentNode = parent;
    parent.children.splice(idx, 1, ...clean);
  }

  after(...nodes) {
    if (!this.parentNode) return;
    const parent = this.parentNode;
    const idx = parent.children.indexOf(this);
    if (idx === -1) return;
    const clean = nodes.filter(Boolean);
    for (const n of clean) n.parentNode = parent;
    parent.children.splice(idx + 1, 0, ...clean);
  }

  matches(sel) {
    return this.closest(sel) === this;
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

export const FakeElement = FakeNode;

export class FakeEvent {
  constructor(type, init = {}) {
    this.type = type;
    if (init && typeof init === "object") {
      Object.assign(this, init);
    }
  }
}

export class FakeCustomEvent {
  constructor(type, init = {}) {
    this.type = type;
    this.detail = init ? init.detail : undefined;
  }
}

export class FakeEventSource {
  constructor(url, registry = null) {
    this.url = String(url);
    this.closed = false;
    this.handlers = {};
    this.onerror = null;
    if (Array.isArray(registry)) {
      registry.push(this);
    }
  }

  addEventListener(type, fn) {
    if (!this.handlers[type]) this.handlers[type] = [];
    this.handlers[type].push(fn);
  }

  emit(type, payload) {
    const ev = typeof payload === "string" ? { data: payload } : payload || {};
    for (const fn of this.handlers[type] || []) {
      fn.call(this, ev);
    }
  }

  close() {
    this.closed = true;
  }
}

export function createMockPlotly({ onPurge } = {}) {
  const reactCalls = [];
  const relayoutCalls = [];
  const restyleCalls = [];
  const purgeCalls = [];
  const resizeCalls = [];

  const Plotly = {
    react(el, traces, layout, cfg) {
      if (el) {
        el.data = traces;
        el.layout = layout;
      }
      reactCalls.push({ id: el ? el.id : "", el, traces, layout, cfg });
    },
    relayout(el, update) {
      relayoutCalls.push({ id: el ? el.id : "", el, update });
      return Promise.resolve();
    },
    restyle(el, update, indices) {
      restyleCalls.push({ id: el ? el.id : "", el, update, indices });
      return Promise.resolve();
    },
    purge(el) {
      if (el) el.data = null;
      purgeCalls.push(el ? el.id : "");
      if (typeof onPurge === "function") onPurge(el);
    },
    Plots: {
      resize(el) {
        resizeCalls.push(el ? el.id : "");
      },
    },
  };

  return { Plotly, reactCalls, relayoutCalls, restyleCalls, purgeCalls, resizeCalls };
}

export function createDomEnv(opts = {}) {
  const store = {};
  const fetchCalls = [];
  const eventSources = [];
  const customEvents = [];
  const scrollIntoViewCalls = [];
  const cssVars = { ...(opts.cssVars || {}) };
  let syncTimeout = Boolean(opts.syncTimeout);

  const defaultFetch = async (url, init) => {
    fetchCalls.push({ url: String(url), init: init || {} });
    return {
      ok: true,
      status: 200,
      text: async () => JSON.stringify({}),
    };
  };
  let fetchImpl = opts.fetchImpl || defaultFetch;

  const plotlyMock = opts.plotly || createMockPlotly();
  const Plotly = plotlyMock.Plotly || plotlyMock;

  const docNode = new FakeNode("#document");
  const htmlEl = new FakeNode("html");
  htmlEl.setAttribute("data-theme", opts.theme ?? "print");
  if (opts.workspaceMode !== undefined) {
    htmlEl.setAttribute("data-workspace-mode", String(opts.workspaceMode));
  }
  const bodyEl = new FakeNode("body");
  docNode.appendChild(htmlEl);
  docNode.appendChild(bodyEl);

  const elementsById = {};
  function makeEl(tag, id = "", cls = "", parent = bodyEl) {
    const el = new FakeNode(tag, id);
    if (cls) el.className = cls;
    if (id) elementsById[id] = el;
    if (parent) parent.appendChild(el);
    return el;
  }

  class BoundEventSource extends FakeEventSource {
    constructor(url) {
      super(url, eventSources);
    }
  }

  const localStorage = {
    getItem(k) {
      return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null;
    },
    setItem(k, v) {
      store[k] = String(v);
    },
    removeItem(k) {
      delete store[k];
    },
  };

  const document = {
    documentElement: htmlEl,
    body: bodyEl,
    activeElement: null,
    getElementById(id) {
      return elementsById[id] || null;
    },
    querySelector(sel) {
      return docNode.querySelector(sel);
    },
    querySelectorAll(sel) {
      return docNode.querySelectorAll(sel);
    },
    createElement(tag) {
      return new FakeNode(tag);
    },
    createTextNode(txt) {
      const t = new FakeNode("#text");
      t.textContent = String(txt ?? "");
      return t;
    },
    addEventListener(type, fn, cap) {
      docNode.addEventListener(type, fn, cap);
    },
    removeEventListener(type, fn, cap) {
      docNode.removeEventListener(type, fn, cap);
    },
    dispatchEvent(ev) {
      customEvents.push(ev);
      return docNode.dispatchEvent(ev);
    },
    ...(opts.documentOverrides || {}),
  };

  const window = {
    document: docNode,
    location: { reload() {} },
    localStorage,
    getComputedStyle() {
      return {
        getPropertyValue(name) {
          if (Object.prototype.hasOwnProperty.call(cssVars, name)) {
            return cssVars[name];
          }
          return opts.defaultCssVar ?? "#111111";
        },
      };
    },
    fetch(url, init) {
      return fetchImpl(url, init);
    },
    Plotly,
    EventSource: BoundEventSource,
    Event: FakeEvent,
    CustomEvent: FakeCustomEvent,
    addEventListener() {},
    removeEventListener() {},
    requestAnimationFrame(cb) {
      cb(16);
      return 1;
    },
    cancelAnimationFrame() {},
    setTimeout(fn, ms) {
      if (syncTimeout) {
        fn();
        return 1;
      }
      return globalThis.setTimeout(fn, ms);
    },
    clearTimeout: globalThis.clearTimeout,
    ...(opts.windowOverrides || {}),
  };

  if (opts.installGlobals !== false) {
    globalThis.Node = FakeNode;
    globalThis.Element = FakeNode;
    globalThis.Event = FakeEvent;
    globalThis.CustomEvent = FakeCustomEvent;
    globalThis.EventSource = BoundEventSource;
    globalThis.Plotly = Plotly;
    globalThis.document = document;
    globalThis.window = window;
    globalThis.__scrollIntoViewCalls = scrollIntoViewCalls;
  }

  return {
    store,
    fetchCalls,
    defaultFetch,
    setFetchImpl(fn) {
      fetchImpl = fn;
    },
    getFetchImpl() {
      return fetchImpl;
    },
    setCssVars(vars) {
      Object.assign(cssVars, vars || {});
    },
    setSyncTimeout(flag) {
      syncTimeout = Boolean(flag);
    },
    eventSources,
    customEvents,
    scrollIntoViewCalls,
    docNode,
    htmlEl,
    bodyEl,
    elementsById,
    byId: elementsById,
    makeEl,
    localStorage,
    plotlyMock,
    Plotly,
    EventSource: BoundEventSource,
    document,
    window,
  };
}
