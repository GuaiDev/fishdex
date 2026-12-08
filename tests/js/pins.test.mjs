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
