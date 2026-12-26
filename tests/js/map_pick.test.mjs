import test from 'node:test';
import assert from 'node:assert/strict';

class El {
  constructor() { this.kids = []; this.classList = { add() {}, remove() {} }; }
  setAttribute() {}
  addEventListener() {}
  append(...kids) { this.kids.push(...kids); }
  get firstChild() { return this.kids[0]; }
  removeChild(kid) { this.kids.splice(this.kids.indexOf(kid), 1); }
  get nodeType() { return 1; }
}
const listeners = new Map();
const handlers = new Map();
const layer = () => ({ addTo() { return this; }, remove() {}, clearLayers() {} });
const map = {
  getContainer: () => new El(),
  setView() { return this; },
  fitBounds() {},
  getZoom() { return 12; },
  getBounds() { return { getWest: () => -75.71, getEast: () => -75.69, getSouth: () => 45.41, getNorth: () => 45.43 }; },
  on(name, fn) { handlers.set(name, fn); },
};
globalThis.document = {
  createElement: () => new El(), createTextNode: (text) => ({ nodeType: 3, text }),
};
globalThis.localStorage = { getItem: () => null, setItem() {} };
globalThis.window = {
  addEventListener(name, fn) { listeners.set(name, fn); },
  L: {
    map: () => map, control: { zoom: layer }, tileLayer: layer, canvas: () => ({}),
    layerGroup: layer, circleMarker: layer, geoJSON: layer,
  },
};
const store = await import('../../app/js/store.js');
const { initMap } = await import('../../app/js/map.js');

test('log map picker saves an arbitrary tap and returns to log; cancellation saves nothing', () => {
  const routes = [];
  initMap(new El(), { goto: (screen) => {
    routes.push(screen);
    listeners.get('fishdex:screen')({ detail: screen });
  } });
  listeners.get('fishdex:pick-location')();
  handlers.get('click')({ latlng: { lat: 43.45, lng: -79.72 } });
  assert.equal(routes.at(-1), 'log');
  assert.deepEqual(store.get().place, {
    kind: 'point', id: 'point:43.45,-79.72', name: 'Map location', lat: 43.45, lng: -79.72,
  });
  listeners.get('fishdex:pick-location')();
  listeners.get('fishdex:screen')({ detail: 'log' });
  assert.equal(store.get().place.lat, 43.45);
  handlers.get('click')({ latlng: { lat: 10, lng: 20 } });
  assert.equal(store.get().place, null);
  assert.equal(routes.length, 1);
});

test('map keeps the coverage notice visible with spots and clears it inside coverage', async () => {
  let notice = 'Detailed data covers the Toronto-Hamilton-Guelph area. Elsewhere only global records exist; access not measured here.';
  globalThis.fetch = async (url) => ({
    ok: true,
    json: async () => url.includes('/labels') ? { kinds: [] } : {
      features: [], meta: { kind_counts: {} }, coverage_notice: notice,
    },
  });
  store.clearPlace();
  const root = new El();
  const controller = initMap(root, { goto() {} });
  await controller.boot();
  const status = root.kids[2];
  assert.ok(status.textContent.includes(notice));
  assert.equal(status.hidden, false);

  // Reboot with a spot on the map: a nonempty view must not hide the warning.
  globalThis.fetch = async (url) => ({
    ok: true,
    json: async () => url.includes('/labels') ? { kinds: [] }
      : url.includes('/sections') ? { features: [{ geometry: null, properties: { bbox: [-75.71, 45.41, -75.69, 45.43] } }], coverage_notice: notice }
        : { features: [{ properties: { tier: 1, kind: 'pool' }, geometry: { coordinates: [-75.7, 45.42] } }], meta: { kind_counts: {} } },
  });
  window.L.circleMarker = () => ({ ...layer(), bindTooltip() { return this; }, on() { return this; } });
  await controller.reboot();
  assert.equal(status.textContent, notice);
  notice = null;
  await controller.reboot();
  assert.equal(status.textContent, '');
  assert.equal(status.hidden, true);
});
