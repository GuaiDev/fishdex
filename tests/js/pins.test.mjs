// Run with: node --test tests/js
// The pin sheet's pure helpers: how readings read, stale rows stay marked, and a hidden match shows nothing.
import test from 'node:test';
import assert from 'node:assert/strict';

globalThis.window = { FISHDEX_CONFIG: { api: 'http://localhost:8000' }, L: {} };
globalThis.localStorage = { getItem: () => null, setItem() {} };
const { sourceLine, valueText, groupRows, linkedStops, factsLine } = await import('../../app/js/pins.js');

const LABELS = {
  empty_reason_labels: { no_live_source: 'No live source exists, and no dated sample is on record nearby' },
  trend_labels: { rising: 'Rising', steady: 'Steady' },
  link_kind_labels: { confirmed: 'linked by you', inferred: 'linked automatically' },
  match_indicator_label: 'Conditions match',
};

test('a reading shows its value and unit, with source, station, distance and age', () => {
  const row = { value: 12.5, unit: '°C', source: 'WSC', station: 'Credit R.', distance_km: 6.4, age_label: '3 h ago' };
  assert.equal(valueText(row, LABELS), '12.5 °C');
  assert.equal(sourceLine(row), 'WSC · Credit R., 6.4 km away · 3 h ago');
});

test('an empty row says why in the server wording, never a bare "no data"', () => {
  assert.equal(valueText({ value: null, empty_reason: 'no_live_source' }, LABELS), LABELS.empty_reason_labels.no_live_source);
  assert.equal(sourceLine({ value: null }), '');
});

test('a trend word is shown as the server labels it', () => {
  assert.equal(valueText({ value: 'rising', unit: null }, LABELS), 'Rising');
});

test('rows group in the order the server sent them', () => {
  const g = groupRows([{ group: 'weather', field: 'a' }, { group: 'water_flow', field: 'b' }, { group: 'weather', field: 'c' }]);
  assert.deepEqual(g.map((x) => [x.group, x.rows.map((r) => r.field)]), [['weather', ['a', 'c']], ['water_flow', ['b']]]);
});

test('linked stops come newest first and carry how they were linked', () => {
  const detail = { trips: [
    { session_id: 1, date: '2026-05-01', stops: [{ stop_id: 10, kind: 'confirmed', location: 'Pool' }] },
    { session_id: 2, date: '2026-06-01', stops: [{ stop_id: 20, kind: 'inferred', location: null }] },
  ] };
  const s = linkedStops(detail, LABELS);
  assert.deepEqual(s.map((x) => x.stopId), [20, 10]);
  assert.equal(s[0].kindLabel, 'linked automatically');
});

test('a pin with no trips says so; a pin with trips counts them', () => {
  assert.equal(factsLine({ visits: 0 }), 'No logged trips here yet');
  assert.equal(factsLine({ visits: 1, fish_logged: 0, species: [] }), '1 visit · 0 fish · 0 species');
});

class El {
  constructor(tag) { this.tag = tag; this.kids = []; this.attrs = {}; this.events = {}; this.value = ''; }
  get nodeType() { return 1; }
  get firstChild() { return this.kids[0]; }
  get textContent() { return this.kids.map((k) => k.textContent).join(''); }
  set textContent(value) { this.kids = [{ textContent: value }]; }
  setAttribute(key, value) { this.attrs[key] = value; if (key === 'value') this.value = value; }
  addEventListener(type, fn) { this.events[type] = fn; }
  append(...kids) { this.kids.push(...kids); }
  removeChild(kid) { this.kids.splice(this.kids.indexOf(kid), 1); }
  focus() { this.focused = true; }
  all(tag) { return [ ...(this.tag === tag ? [this] : []), ...this.kids.flatMap((k) => k.all ? k.all(tag) : []) ]; }
}

function pinHarness(t, { respond = () => undefined, trips = [] } = {}) {
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    requests.push({ path: new URL(url).pathname, ...options });
    const path = new URL(url).pathname;
    const response = respond(path, options);
    if (response !== undefined) return response;
    let body;
    if (path === '/pins' && options.method === 'POST') body = { pin: { id: 7 }, inferred_stop_ids: [] };
    else if (path === '/pins/labels') body = LABELS;
    else if (path === '/pins/7') body = {
      pin: { id: 7, name: 'Pool', lat: 43.4, lng: -79.6, state: 'visited', is_favourite: true, notes: 'By the bridge' },
      facts: { visits: 1, fish_logged: 2, species: ['Trout'] }, trips, recalled: [],
    };
    else if (path === '/pins/7/conditions') body = [];
    else if (path === '/pins/7/match') body = { status: 'hidden', headline: 'Log more rated trips' };
    else throw new Error(`Unexpected request: ${options.method} ${path}`);
    return { ok: true, json: async () => body };
  });
  const requests = [];
  const previousDocument = globalThis.document;
  t.after(() => {
    if (previousDocument === undefined) delete globalThis.document;
    else globalThis.document = previousDocument;
  });
  globalThis.document = {
    createElement: (tag) => new El(tag),
    createTextNode: (text) => ({ nodeType: 3, textContent: text }),
  };
  const markers = [];
  window.L.layerGroup = () => ({ addTo() {}, clearLayers() {}, remove() {} });
  window.L.DomEvent = { stop() {} };
  window.L.circleMarker = () => {
    const marker = { events: {}, addTo() { return this; }, remove() {},
      bindTooltip() { return this; }, on(type, fn) { this.events[type] = fn; return this; } };
    markers.push(marker);
    return marker;
  };
  const views = [];
  const panel = new El('section');
  const mine = initPins({
    map: { getContainer: () => new El('div'), on() {}, getZoom: () => 10,
      setView: (...args) => views.push(args), panTo() {} },
    panel, onOpen: (render) => render(), onClose() {},
  });
  return { mine, panel, views, requests, markers };
}

const { initPins } = await import('../../app/js/pins.js');

test('offerPinThisSpot focuses a named creation prompt and saves the logged stop', async (t) => {
  const { mine, panel, views, requests } = pinHarness(t);
  mine.offerPinThisSpot({ stop_id: 12, lat: 43.4, lng: -79.6, location_name: 'Pool' });
  assert.deepEqual(views, [[[43.4, -79.6], 14]]);
  const [input] = panel.all('input');
  assert.equal(input.value, 'Pool');
  assert.equal(input.focused, true);
  input.value = '  My pool  ';
  await panel.all('button').find((b) => b.textContent === 'Save pin').events.click();
  await new Promise((resolve) => setImmediate(resolve));
  const created = requests.find((r) => r.method === 'POST');
  assert.deepEqual(JSON.parse(created.body), { name: 'My pool', lat: 43.4, lng: -79.6, from_stop_id: 12 });
  assert.equal(panel.all('h2')[0].textContent, 'Pool');
});

test('offerPinThisSpot ignores a stop without coordinates', (t) => {
  const { mine, panel, views, requests } = pinHarness(t);
  mine.offerPinThisSpot({ stop_id: 12, lat: null, lng: -79.6 });
  assert.deepEqual(views, []);
  assert.deepEqual(panel.kids, []);
  assert.deepEqual(requests, []);
});

test('pin sheet keeps facts and conditions without editing or deletion controls', async (t) => {
  const { mine, panel } = pinHarness(t);
  await mine.open(7);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(panel.all('button').map((b) => b.textContent), ['×']);
  assert.deepEqual(panel.all('input'), []);
  assert.deepEqual(panel.all('textarea'), []);
  assert.ok(panel.textContent.includes('1 visit · 2 fish · 1 species'));
  assert.ok(panel.textContent.includes('By the bridge'));
  assert.ok(panel.textContent.includes('favourite'));
  assert.deepEqual(panel.all('summary').map((s) => s.textContent), ['Conditions here now', 'Conditions match', 'Linked trips']);
  assert.ok(panel.textContent.includes('Log more rated trips'));
});

test('candidate link failure stays visible and retryable until a successful retry', async (t) => {
  let attempts = 0;
  const { mine, panel, markers } = pinHarness(t, { respond(path, options) {
    if (path === '/pins' && options.method === 'GET') return { ok: true, json: async () => ({
      pins: [], unpinned_stops: [{ stop_id: 12, lat: 43.4, lng: -79.6, location: 'Pool',
        species: [], candidates: [{ pin_id: 7, name: 'Pool', distance_m: 10 }] }],
    }) };
    if (path === '/pins/7/links') {
      attempts++;
      if (attempts === 1) throw new Error('Offline');
      return { ok: true, json: async () => ({}) };
    }
  } });
  const api = await import('../../app/js/api.js');
  const previous = api.getConn();
  api.saveConn({ token: 'test-token' });
  t.after(() => api.saveConn(previous));
  mine.setOn(true);
  await new Promise((resolve) => setImmediate(resolve));
  markers[0].events.click({});
  const button = panel.all('button').find((b) => b.textContent.startsWith('Link to'));
  await button.events.click({ currentTarget: button });
  assert.equal(button.disabled, false);
  assert.ok(panel.textContent.includes('Could not link this stop:'));
  assert.ok(panel.textContent.includes("Can't reach the API"));
  assert.equal(panel.all('h2')[0].textContent, 'Pool');
  await button.events.click({ currentTarget: button });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(attempts, 2);
  assert.ok(!panel.textContent.includes('Could not link this stop:'));
  assert.ok(panel.textContent.includes('Linked trips'));
});

test('undo and re-link errors preserve link state and allow successful retries', async (t) => {
  const attempts = { DELETE: 0, POST: 0 };
  const { mine, panel } = pinHarness(t, {
    trips: [{ session_id: 1, date: '2026-06-01', stops: [{ stop_id: 12, kind: 'inferred', location: 'Pool' }] }],
    respond(path, options) {
      if (!path.startsWith('/pins/7/links')) return;
      attempts[options.method]++;
      return attempts[options.method] === 1
        ? { ok: false, status: 503, json: async () => ({ detail: 'Please retry' }) }
        : { ok: true, json: async () => ({}) };
    },
  });
  await mine.open(7);
  for (const [action, error, next] of [
    ['Undo link', 'Could not undo this link: Please retry', 'Link again'],
    ['Link again', 'Could not link this stop: Please retry', 'Undo link'],
  ]) {
    const button = panel.all('button').find((b) => b.textContent === action);
    await button.events.click({ currentTarget: button });
    assert.equal(button.disabled, false);
    assert.ok(panel.textContent.includes(error));
    assert.ok(!panel.all('button').some((b) => b.textContent === next));
    await button.events.click({ currentTarget: button });
    assert.ok(!panel.textContent.includes(error));
    assert.ok(panel.all('button').some((b) => b.textContent === next));
  }
  assert.deepEqual(attempts, { DELETE: 2, POST: 2 });
  assert.ok(panel.textContent.includes('linked by you'));
});
