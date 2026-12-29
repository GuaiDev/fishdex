// Run the real shell and inspect the navigation it renders.
import test from 'node:test';
import assert from 'node:assert/strict';

const created = [];
class El {
  constructor(tag) {
    this.tag = tag; this.tagName = tag.toUpperCase(); this.kids = []; this.attrs = {}; this.dataset = {}; this.on = {};
    this.classList = { add() {}, toggle() {} };
    created.push(tag);
  }
  get nodeType() { return 1; }
  get firstChild() { return this.kids[0]; }
  get children() { return this.kids; }
  setAttribute(k, v) { this.attrs[k] = v; if (k === 'value') this.value = String(v); if (k.startsWith('data-')) this.dataset[k.slice(5)] = v; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(t, f) { this.on[t] = f; }
  append(...kids) { this.kids.push(...kids); }
  prepend(...kids) { this.kids.unshift(...kids); }
  removeChild(k) { this.kids.splice(this.kids.indexOf(k), 1); }
  showModal() { this.open = true; }
  get textContent() { return this.content ?? this.kids.map((k) => k.textContent ?? k.text ?? k).join(''); }
  set textContent(v) { this.content = v; this.kids = []; }
}
const elements = new Map(['seg', 'tabs', 'stage', 'demo-banner', 'place', 'who', 'connect'].map((id) => [id, new El('div')]));
globalThis.document = {
  body: new El('body'), getElementById: (id) => elements.get(id), querySelector: () => new El('div'),
  createElement: (tag) => new El(tag), createElementNS: (_, tag) => new El(tag),
  createTextNode: (text) => ({ nodeType: 3, text }), createDocumentFragment: () => new El('fragment'),
};
const stored = new Map();
globalThis.localStorage = { getItem: (k) => stored.get(k), setItem: (k, v) => stored.set(k, v) };
const leaflet = () => new Proxy(function () {}, { get: (_, k) => (k === 'then' ? undefined : leaflet()), apply: () => leaflet() });
globalThis.window = { addEventListener() {}, dispatchEvent() {}, L: leaflet(), innerWidth: 1000 };
globalThis.CustomEvent = class {};
globalThis.history = { replaceState() {} };
globalThis.location = { search: '', pathname: '/app/', hash: '' };
globalThis.fetch = async () => ({ ok: false, status: 401, json: async () => ({ detail: 'unauthorised' }) });

test('tabs are Map, Log, Trips, Dex, Coach; Account is header-only; no iframe is created', async () => {
  await import('../../app/js/main.js');
  await new Promise((resolve) => setImmediate(resolve));
  const labels = (el) => el.kids.map((a) => a.textContent);
  assert.deepEqual(labels(elements.get('seg')), ['Map', 'Log', 'Trips', 'Dex', 'Coach']);
  assert.deepEqual(labels(elements.get('tabs')), ['Map', 'Log', 'Trips', 'Dex', 'Coach']);
  const panes = elements.get('stage').kids.map((p) => p.attrs.id);
  assert.ok(panes.includes('pane-account'));
  assert.ok(![...elements.get('seg').kids, ...elements.get('tabs').kids].some((a) => a.dataset.id === 'account'));
  assert.ok(!panes.some((id) => id === 'pane-anglers' || id === 'pane-theme'));
  assert.ok(!created.some((t) => t.toLowerCase() === 'iframe'));
});
