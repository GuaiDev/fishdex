// Run with: node --test tests/js/trips.test.mjs
import test, { beforeEach } from 'node:test';
import assert from 'node:assert/strict';

// Same small DOM approach as onboard.test.mjs; no browser or build dependency.
class El {
  constructor(tag) { this.tag = tag; this.kids = []; this.attrs = {}; this.on = {}; }
  get nodeType() { return 1; }
  get firstChild() { return this.kids[0]; }
  get textContent() { return this.kids.map((k) => k.textContent).join(''); }
  set className(value) { this.attrs.class = value; }
  classList = { add: (value) => { this.attrs.class = value; } };
  setAttribute(k, v) { this.attrs[k] = String(v); }
  addEventListener(k, fn) { this.on[k] = fn; }
  append(...kids) {
    this.kids.push(...kids.map((k) => typeof k === 'string' ? document.createTextNode(k) : k));
  }
  removeChild(k) { this.kids.splice(this.kids.indexOf(k), 1); }
  all(pred) { return [ ...(pred(this) ? [this] : []), ...this.kids.flatMap((k) => k.all ? k.all(pred) : []) ]; }
  querySelector(tag) { return this.all((el) => el.tag === tag)[0]; }
  focus() { this.focused = true; }
  click() { return this.on.click(); }
}
globalThis.document = {
  createElement: (tag) => new El(tag),
  createTextNode: (text) => ({ nodeType: 3, textContent: String(text) }),
};
const listeners = new Map();
globalThis.window = { addEventListener: (name, fn) => listeners.set(name, fn) };
globalThis.localStorage = { getItem: () => null, setItem() {} };
const api = await import('../../app/js/api.js');
const { initTrips } = await import('../../app/js/trips.js');
const LABELS = { 1: 'skunked', 2: 'slow', 3: 'decent', 4: 'great', 5: 'best of the year' };
let rows, calls, failPatch, failLoad;
const trip = (id, extra = {}) => ({
  id, date: '2026-06-10', location: `Water ${id}`, rating: null,
  catches: [], species_caught: [], conditions: null, notes: null,
  started_at: null, ended_at: null, ...extra,
});
beforeEach(() => {
  rows = [trip(1)]; calls = []; failPatch = false; failLoad = false;
  api.saveConn({ base: 'https://fishdex.example', token: 'TEST-TOKEN' });
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    calls.push({ path, ...options });
    if (path === '/pins/labels') return { ok: true, json: async () => ({ rating_labels: LABELS }) };
    if (path === '/sessions') return failLoad
      ? { ok: false, status: 503, json: async () => ({ detail: 'Temporarily unavailable' }) }
      : { ok: true, json: async () => ({ sessions: structuredClone(rows) }) };
    assert.equal(options.method, 'PATCH');
    if (failPatch) return { ok: false, status: 500, json: async () => ({ detail: 'Save failed' }) };
    const row = rows.find((s) => String(s.id) === path.split('/').pop());
    Object.assign(row, JSON.parse(options.body));
    return { ok: true, json: async () => ({ id: row.id, rating: row.rating }) };
  };
});
const setup = () => { const root = new El('section'); return { root, screen: initTrips(root) }; };
const buttons = (root) => root.all((el) => el.tag === 'button');
const named = (root, name) => buttons(root).find((el) => el.textContent === name);
const cards = (root) => root.all((el) => el.attrs.class === 'trip-card');

test('newest first; blank list and detail say no fish, with honest missing fields', async () => {
  rows = [trip(1), trip(3), trip(2)];
  const { root, screen } = setup();
  await screen.refresh();
  assert.deepEqual(cards(root).map((c) => c.textContent.slice(0, 7)), ['Water 3', 'Water 2', 'Water 1']);
  assert.match(root.textContent, /no fish/);
  assert.doesNotMatch(root.textContent, /0 catches/);
  cards(root)[0].click();
  assert.match(root.textContent, /Catchesno fish/);
  assert.match(root.textContent, /No conditions snapshot recorded/);
  assert.match(root.textContent, /No reflection available/);
  assert.match(root.textContent, /StartedNot recordedEndedNot recorded/);
  assert.equal(root.querySelector('h2').focused, true);
});

test('rating persists through PATCH and a fresh screen reload, and can be cleared', async () => {
  const { root, screen } = setup();
  await screen.refresh();
  cards(root)[0].click();
  await named(root, '4 · great').click();
  assert.match(root.textContent, /Rating saved/);
  assert.equal(named(root, '4 · great').attrs['aria-pressed'], 'true');
  const patch = calls.find((c) => c.method === 'PATCH');
  assert.equal(patch.path, '/sessions/1');
  assert.deepEqual(JSON.parse(patch.body), { rating: 4 });
  assert.equal(patch.headers.Authorization, 'Bearer TEST-TOKEN');
  const reload = setup();
  await reload.screen.refresh();
  assert.match(cards(reload.root)[0].textContent, /4 · great/);
  cards(reload.root)[0].click();
  assert.equal(named(reload.root, '4 · great').attrs['aria-pressed'], 'true');
  await named(reload.root, 'Not rated').click();
  await reload.screen.refresh();
  assert.equal(named(reload.root, 'Not rated').attrs['aria-pressed'], 'true');
  assert.equal(rows[0].rating, null);
});

test('failed rating keeps the saved choice and lets the person retry', async () => {
  rows[0].rating = 3;
  const { root, screen } = setup();
  await screen.refresh(); screen.open(1);
  failPatch = true;
  await named(root, '5 · best of the year').click();
  assert.equal(named(root, '3 · decent').attrs['aria-pressed'], 'true');
  assert.match(root.textContent, /Rating was not saved/);
  assert.equal(named(root, '5 · best of the year').disabled, false);
  failPatch = false;
  await named(root, '5 · best of the year').click();
  assert.equal(named(root, '5 · best of the year').attrs['aria-pressed'], 'true');
});

test('detail shows catch metadata, zero-degree snapshot, times, reflection and labels as safe text', async () => {
  const hostile = '<img src=x onerror=alert(1)>';
  rows = [trip(1, {
    catches: [{ species: hostile, count: 2, biggest_size_cm: 12, bait: 'worm' }],
    conditions: { air_temp_c: 0, pressure_hpa: 1010, anomaly_flag: null,
      source: { value: 'Survey', provenance: 'RECORD' },
      weather: { value: 'Cold', provenance: 'WEB' },
      explanation: { value: 'Likely', provenance: 'INFERENCE' } },
    started_at: '2026-06-10T08:00:00-04:00', ended_at: '2026-06-10T09:00:00-04:00',
    notes: hostile, reflection: 'RECORD: logged visit\nWEB: weather\nINFERENCE: likely reasons',
  })];
  const { root, screen } = setup();
  await screen.refresh(); screen.open(1);
  assert.match(root.textContent, /2 fish · biggest 12 cm · bait: worm/);
  assert.match(root.textContent, /Air temperature \(°C\)0/);
  assert.match(root.textContent, /1010/);
  for (const label of ['RECORD', 'WEB', 'INFERENCE']) assert.ok(root.textContent.includes(label));
  assert.equal(root.all((el) => el.tag === 'img').length, 0);
  assert.ok(root.textContent.includes(hostile));
  assert.ok(root.textContent.includes(rows[0].reflection));
  assert.deepEqual(root.all((el) => el.tag === 'time').map((el) => el.attrs.datetime), [rows[0].started_at, rows[0].ended_at]);
  named(root, 'Back to trips').click();
  assert.equal(cards(root).length, 1);
});

test('legacy species-only logs are catches, not blanks', async () => {
  rows = [trip(1, { species_caught: ['Creek chub', 'Yellow perch'] })];
  const { root, screen } = setup();
  await screen.refresh();
  assert.match(root.textContent, /Creek chub, Yellow perch/);
  screen.open(1);
  assert.match(root.textContent, /Creek chub/);
  assert.match(root.textContent, /Yellow perch/);
  assert.doesNotMatch(root.textContent, /no fish/);
});

test('loading, empty, error and retry states are visible', async () => {
  rows = [];
  const { root, screen } = setup();
  const pending = screen.refresh();
  assert.match(root.textContent, /Loading trips/);
  await pending;
  assert.match(root.textContent, /No trips yet/);
  failLoad = true;
  await screen.refresh();
  assert.match(root.textContent, /Could not load trips.*Temporarily unavailable/);
  assert.equal(root.all((el) => el.attrs.role === 'alert').length, 1);
  failLoad = false; rows = [trip(1)];
  await named(root, 'Try again').click();
  assert.equal(cards(root).length, 1);
});

test('demo asks for sign-in without reading or writing private endpoints', async () => {
  api.forgetToken();
  const { root, screen } = setup();
  await screen.refresh();
  assert.match(root.textContent, /Sign in to see your trips/);
  assert.equal(calls.length, 0);
});

test('opening the tab reloads the list; older responses cannot overwrite a newer load', async () => {
  const { root, screen } = setup();
  listeners.get('fishdex:screen')({ detail: 'map' });
  assert.equal(calls.length, 0);
  const waiters = [];
  globalThis.fetch = (url) => new URL(url).pathname === '/pins/labels'
    ? Promise.resolve({ ok: true, json: async () => ({ rating_labels: LABELS }) })
    : new Promise((resolve) => waiters.push((id) => resolve({ ok: true, json: async () => ({ sessions: [trip(id)] }) })));
  const first = screen.refresh(), second = screen.refresh();
  waiters[1](2); await second;
  waiters[0](1); await first;
  assert.match(cards(root)[0].textContent, /Water 2/);
  listeners.get('fishdex:screen')({ detail: 'trips' });
  assert.equal(waiters.length, 3);
  waiters[2](3);
});
