// Exercise the real shell's startup path with a revoked stored token.
import test from 'node:test';
import assert from 'node:assert/strict';

class El {
  constructor(tag) {
    this.tag = tag; this.tagName = tag.toUpperCase(); this.kids = []; this.attrs = {}; this.dataset = {}; this.on = {};
    this.classList = { add() {}, toggle() {} };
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
const stored = new Map([['fishdex.conn.v1', JSON.stringify({ base: 'https://fishdex.example', token: 'revoked' })]]);
globalThis.localStorage = { getItem: (k) => stored.get(k), setItem: (k, v) => stored.set(k, v) };
// A revoked token now still starts the demo screens, so the map needs a Leaflet stand-in.
const leaflet = () => new Proxy(function () {}, { get: (_, k) => (k === 'then' ? undefined : leaflet()), apply: () => leaflet() });
globalThis.window = { addEventListener() {}, dispatchEvent() {}, L: leaflet(), innerWidth: 1000 };
globalThis.CustomEvent = class {};
globalThis.history = { replaceState() {} };
globalThis.location = { search: '', pathname: '/app/', hash: '' };
globalThis.fetch = async () => ({ ok: false, status: 401, json: async () => ({ detail: 'Token revoked' }) });

test('revoked token opens the real connect dialog and clears persisted connection and private state', async () => {
  await import('../../app/js/main.js');
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(elements.get('connect').open, true);
  assert.match(elements.get('connect').textContent, /Connect to your FishDex/);
  assert.match(elements.get('connect').textContent, /Token revoked/);
  assert.equal(JSON.parse(stored.get('fishdex.conn.v1')).token, '');
  assert.deepEqual(JSON.parse(stored.get('fishdex.state.v1')), { place: null, chat: { session: null, turns: [] } });
});

test('connect privacy link follows the entered server and rejects executable URLs', () => {
  const all = (el) => [el, ...(el.kids || []).flatMap(all)];
  const dialog = elements.get('connect');
  const address = all(dialog).find((el) => el.attrs?.['aria-label'] === 'API address');
  const link = () => all(dialog).find((el) => el.tag === 'a' && el.textContent === 'Privacy note');
  assert.equal(link().attrs.href, 'https://fishdex.example/privacy');
  assert.equal(link().attrs.rel, 'noopener noreferrer');
  address.value = 'http://localhost:9000/';
  address.on.input();
  assert.equal(link().attrs.href, 'http://localhost:9000/privacy');
  address.value = 'javascript:alert(1)';
  address.on.input();
  assert.equal(link().attrs.href, undefined);
});
