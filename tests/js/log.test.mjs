import test from 'node:test';
import assert from 'node:assert/strict';

class El {
  constructor(tag) { this.tag = tag; this.kids = []; this.attrs = {}; this.on = {}; }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(name, fn) { this.on[name] = fn; }
  append(...kids) { this.kids.push(...kids.map((k) => typeof k === 'string' ? { nodeType: 3, textContent: k } : k)); }
  get nodeType() { return 1; }
  get firstChild() { return this.kids[0]; }
  removeChild(kid) { this.kids.splice(this.kids.indexOf(kid), 1); }
  get textContent() { return this.kids.map((k) => k.textContent).join(''); }
  set textContent(text) { this.kids = [{ textContent: text }]; }
  all(pred) { return [...(pred(this) ? [this] : []), ...this.kids.flatMap((k) => k.all ? k.all(pred) : [])]; }
  fire(name, event) { return this.on[name]?.(event); }
}
const storageCalls = [];
globalThis.localStorage = {
  getItem(key) {
    storageCalls.push(['get', key]);
    if (key === 'fishdex.conn.v1') return JSON.stringify({ token: 'test' });
    if (key === 'fishdex.log.timer.v1') return JSON.stringify({ startedAt: '2026-01-01T00:00:00Z' });
    return null;
  },
  setItem(key) { storageCalls.push(['set', key]); },
  removeItem(key) { storageCalls.push(['remove', key]); },
};
globalThis.window = { addEventListener() {} };
globalThis.document = {
  createElement: (tag) => new El(tag),
  createTextNode: (text) => ({ nodeType: 3, textContent: text }),
  getElementById: () => null,
};
const requests = [];
globalThis.fetch = async (url, options) => {
  requests.push({ url, ...options });
  return { ok: true, json: async () => ({ catches: [] }) };
};
const store = await import('../../app/js/store.js');
const { initLog } = await import('../../app/js/log.js');
store.selectPlace({ name: 'Creek', lat: 43.4, lng: -79.7 });
const button = (root, text) => root.all((e) => e.tag === 'button' && e.textContent.startsWith(text))[0];
const photoInput = (root) => root.all((e) => e.attrs.type === 'file')[0];

test('No fish removes an attached photo and submits without an upload', async () => {
  const root = new El('main');
  initLog(root, { goto() {} });
  photoInput(root).fire('change', { target: { files: [{ name: 'water.jpg' }] } });
  assert.ok(button(root, 'Change photo'));
  button(root, 'No fish').fire('click');
  assert.equal(photoInput(root), undefined);
  button(root, 'No fish').fire('click');
  assert.ok(button(root, 'Add a photo'));
  assert.equal(button(root, 'Change photo'), undefined);
  button(root, 'No fish').fire('click');
  await button(root, 'Save trip').fire('click');
  const request = requests.filter((r) => r.method === 'POST').at(-1);
  assert.ok(request.url.endsWith('/log-trip'));
  assert.deepEqual(JSON.parse(JSON.parse(request.body).catches_json), []);
});

test('timer stays in screen state and submits start and end times', async () => {
  storageCalls.length = 0;
  const root = new El('main');
  initLog(root, { goto() {} });
  assert.ok(button(root, 'Start fishing'));
  button(root, 'Start fishing').fire('click');
  try {
    const freshRoot = new El('main');
    initLog(freshRoot, { goto() {} });
    assert.ok(button(freshRoot, 'Start fishing'));
    assert.ok(button(root, 'Stop'));
  } finally {
    button(root, 'Stop').fire('click');
  }
  button(root, 'No fish').fire('click');
  await button(root, 'Save trip').fire('click');
  const trip = JSON.parse(requests.filter((r) => r.method === 'POST').at(-1).body);
  assert.ok(Number.isFinite(Date.parse(trip.started_at)));
  assert.ok(Date.parse(trip.ended_at) >= Date.parse(trip.started_at));
  assert.deepEqual(storageCalls, []);
});

test('a saved unpinned stop opens Pin this spot with the response coordinates', async () => {
  const stop = { stop_id: 7, lat: 43.4, lng: -79.7, location_name: 'Creek', link: null };
  const previousFetch = globalThis.fetch;
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ catches: [], pin_links: [stop] }) });
  try {
    const root = new El('main');
    const calls = [];
    initLog(root, { goto: (screen) => calls.push(screen), pinThisSpot: (s) => calls.push(s) });
    button(root, 'No fish').fire('click');
    await button(root, 'Save trip').fire('click');
    button(root, 'Pin this spot').fire('click');
    assert.deepEqual(calls, ['map', stop]);
  } finally {
    globalThis.fetch = previousFetch;
  }
});
