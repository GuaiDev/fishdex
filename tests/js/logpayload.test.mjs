// Run with: node --test tests/js
// The Log screen's payload: a blank is a real trip, coordinates travel as the selected location fields,
// and the place name stays out of the sentence so the server cannot re-resolve it elsewhere.
import test from 'node:test';
import assert from 'node:assert/strict';
import { speciesPool, searchSpecies, buildTrip, parseSize, formatElapsed } from '../../app/js/logpayload.js';

const PLACE = { name: 'Sixteen Mile Creek', lat: 43.43, lng: -79.7 };

test('a blank trip has no catches and says so', () => {
  const t = buildTrip({ place: PLACE, catches: [], notes: '' });
  assert.equal(JSON.parse(t.catches_json).length, 0);
  assert.match(t.text, /no fish/);
  assert.equal(t.selected_lat, 43.43);
  assert.equal(t.selected_lng, -79.7);
});

test('a two-species trip carries count and size, and omits the place name from the text', () => {
  const t = buildTrip({
    place: PLACE, notes: 'Cloudy.', startedAt: '2026-11-25T14:00:00.000Z', endedAt: '2026-11-25T16:00:00.000Z',
    catches: [{ species: 'Rainbow Darter', count: 3, sizeCm: null }, { species: 'Creek Chub', count: 1, sizeCm: 14.5 }],
  });
  assert.deepEqual(JSON.parse(t.catches_json), [
    { species: 'Rainbow Darter', count: 3, source: 'detailed' },
    { species: 'Creek Chub', count: 1, source: 'detailed', biggest_size_cm: 14.5 },
  ]);
  assert.ok(!t.text.includes('Sixteen Mile'));
  assert.match(t.text, /3 Rainbow Darter, 1 Creek Chub \(biggest 14.5 cm\)/);
  assert.match(t.text, /Cloudy\./);
  assert.equal(t.started_at, '2026-11-25T14:00:00.000Z');
  assert.equal(t.ended_at, '2026-11-25T16:00:00.000Z');
});

test('no place means no coordinates are sent', () => {
  const t = buildTrip({ place: null, catches: [] });
  assert.ok(!('selected_lat' in t));
});

test('pool merges caught and regional species once, caught first', () => {
  const pool = speciesPool({
    caughtSpecies: [{ commonName: 'Creek Chub', scientificName: 'Semotilus atromaculatus' }],
    regionSpeciesPool: [{ commonName: 'creek chub' }, { commonName: 'Banded Killifish' }, { commonName: '' }],
  });
  assert.deepEqual(pool.map((s) => [s.name, s.caught]), [['Creek Chub', true], ['Banded Killifish', false]]);
});

test('search ranks prefix matches first and shows nothing for an empty query', () => {
  const pool = speciesPool({ regionSpeciesPool: [{ commonName: 'Blacknose Dace' }, { commonName: 'Longnose Dace' }, { commonName: 'Dace Hybrid' }] });
  assert.deepEqual(searchSpecies(pool, 'dace').map((s) => s.name), ['Dace Hybrid', 'Blacknose Dace', 'Longnose Dace']);
  assert.deepEqual(searchSpecies(pool, '  '), []);
});

test('size is blank, a positive number, or an error', () => {
  assert.equal(parseSize('').value, null);
  assert.equal(parseSize('32.04').value, 32);
  assert.ok(parseSize('abc').error);
  assert.ok(parseSize('0').error);
  assert.ok(parseSize('-3').error);
});

test('elapsed time formats as h:mm:ss', () => {
  assert.equal(formatElapsed(3723000), '1:02:03');
  assert.equal(formatElapsed(-5), '0:00:00');
});
