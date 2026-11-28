import test from 'node:test';
import assert from 'node:assert/strict';

class El {
  constructor(tag) { this.tag = tag; this.kids = []; this.attrs = {}; this.on = {}; this.dataset = {}; }
  setAttribute(k, v) { this.attrs[k] = v; }
  getAttribute(k) { return this.attrs[k]; }
  addEventListener(t, fn) { (this.on[t] ||= []).push(fn); }
  append(...kids) { this.kids.push(...kids); }
  removeChild(k) { this.kids.splice(this.kids.indexOf(k), 1); }
  get firstChild() { return this.kids[0]; }
  get nodeType() { return 1; }
  set textContent(v) { this.kids = [{ nodeType: 3, text: v }]; }
  get textContent() { return this.kids.map((k) => k.textContent ?? k.text ?? '').join(' '); }
  all(pred) { return [ ...(pred(this) ? [this] : []), ...this.kids.flatMap((k) => k.all ? k.all(pred) : []) ]; }
  fire(t) { (this.on[t] || []).forEach((fn) => fn()); }
}
const events = {};
globalThis.document = { createElement: (t) => new El(t), createTextNode: (text) => ({ nodeType: 3, text }) };
globalThis.window = { FISHDEX_CONFIG: { api: 'https://api.example' }, addEventListener: (t, fn) => (events[t] ||= []).push(fn) };
globalThis.localStorage = { getItem: () => null, setItem() {} };
const api = await import('../../app/js/api.js');
const store = await import('../../app/js/store.js');
const { initDex } = await import('../../app/js/dex.js');
const art = { status: 'approved', thumbUrl: '/static/species/bass.webp', creator: 'Artist', licence: 'Public domain' };
const bass = { id: 'bass', commonName: '<Bass>', scientificName: 'Bass scientificus', family: 'Family', familyCommonName: 'Basses', image: art };
const caught = { ...bass, count: 2, personalBestLength: 10, representativePhotoUrl: '/photos/bass.jpg' };
let data, failure, photoFailure, calls, pending;
let root;
const turn = () => new Promise((r) => setImmediate(r));
const images = () => root.all((e) => e.tag === 'img');
const reopen = () => events['fishdex:screen'].forEach((fn) => fn({ detail: 'dex' }));
function setup({ demo = false } = {}) {
  for (const k of Object.keys(events)) delete events[k];
  api.saveConn({ base: 'https://api.example', token: demo ? '' : 'SECRET' });
  store.clearPlace();
  data = { caughtSpecies: [], regionSpeciesPool: [bass] };
  failure = photoFailure = pending = null; calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    if (url.endsWith('/fishdex')) {
      if (pending) await pending;
      return { ok: !failure, status: failure ? 500 : 200, json: async () => failure ? { detail: failure } : data };
    }
    if (url.includes('/photos/')) return { ok: !photoFailure, status: 404, json: async () => ({ detail: 'Missing photo' }), blob: async () => new Blob(['image']) };
    return { ok: true, json: async () => ({ card: { might_find: { species: [
      { name: 'One', cite: 'Survey', evidence: 'RECORD' },
      { name: 'Two', cite: 'Site', evidence: 'WEB' },
      { name: 'Three', cite: 'Reasoning', evidence: 'INFERENCE' },
    ], caveat: 'Records are not a guarantee.' } } }) };
  };
  root = new El('section');
}
function start() { initDex(root, { goto() {} }); }

test('uncaught illustration stays a silhouette; fresh load fills it with authenticated owner photo and personal best', async () => {
  setup(); start();
  assert.match(root.textContent, /Loading your Dex/);
  await turn();
  assert.match(images()[0].attrs.src, /silhouette.svg$/);
  assert.match(root.textContent, /No species caught yet/);
  assert.match(root.textContent, /Basses \(Family\) · 0\/1/);
  // Represents /fishdex after P3.1 has logged and confirmed the catch.
  data.caughtSpecies = [caught];
  root = new El('section'); start(); await turn();
  assert.match(images()[0].attrs.src, /^blob:/);
  assert.match(root.textContent, /Personal best: 25.4 cm/);
  assert.match(root.textContent, /1 species caught · 1 in your collection/);
  assert.match(root.textContent, /<Bass>/);
  assert.equal(root.all((e) => e.tag === 'Bass').length, 0);
  const photo = calls.find((c) => c.url.endsWith('/photos/bass.jpg'));
  assert.equal(photo.options.headers.Authorization, 'Bearer SECRET');
  assert.ok(!photo.url.includes('SECRET'));
  assert.equal(root.all((e) => e.tag === 'iframe').length, 0);
});

test('photo failure falls back to credited art; missing art falls back to silhouette', async () => {
  setup(); data.caughtSpecies = [caught]; photoFailure = true; start(); await turn();
  assert.equal(images()[0].attrs.src, 'https://api.example/static/species/bass.webp');
  assert.match(root.textContent, /Artist · Public domain\s+· Catch photo unavailable/);
  images()[0].fire('error');
  assert.match(images()[0].attrs.src, /silhouette.svg$/);
  data.caughtSpecies = [{ ...caught, image: { status: 'placeholder' }, representativePhotoUrl: null, personalBestLength: null }];
  reopen(); await turn();
  assert.match(images()[0].attrs.src, /silhouette.svg$/);
  assert.match(root.textContent, /no length recorded/);
});

test('a broken catch photo falls back to art, then silhouette', async () => {
  setup(); data.caughtSpecies = [caught]; start(); await turn();
  images()[0].fire('error');
  assert.match(images()[0].attrs.src, /bass.webp$/);
  images()[0].fire('error');
  assert.match(images()[0].attrs.src, /silhouette.svg$/);
});

test('collection has error/retry and empty states, and retains catches outside the regional pool', async () => {
  setup(); failure = 'Collection unavailable'; start(); await turn();
  assert.match(root.textContent, /Collection unavailable/);
  failure = null; data = { caughtSpecies: [], regionSpeciesPool: [] };
  root.all((e) => e.tag === 'button' && e.textContent === 'Retry collection')[0].fire('click'); await turn();
  assert.match(root.textContent, /No species are available/);
  data.caughtSpecies = [{ ...caught, representativePhotoUrl: null }];
  reopen(); await turn();
  assert.equal(images().length, 1);
});

test('demo explains sign-in without requesting the private collection', async () => {
  setup({ demo: true }); start(); await turn();
  assert.match(root.textContent, /Sign in to see your collection/);
  assert.equal(calls.length, 0);
});

test('nearby strip keeps all three provenance labels and caveat visible', async () => {
  setup(); store.selectPlace({ kind: 'spot', id: 'one', name: 'Creek' }); start(); await turn();
  for (const label of ['RECORD', 'WEB', 'INFERENCE', 'Records are not a guarantee.']) assert.match(root.textContent, new RegExp(label));
});

test('obsolete collection responses cannot overwrite a newer empty state', async () => {
  setup(); let resolve;
  pending = new Promise((r) => { resolve = r; }); start();
  pending = null;
  data = { caughtSpecies: [], regionSpeciesPool: [] };
  reopen(); await turn();
  data = { caughtSpecies: [caught], regionSpeciesPool: [bass] };
  resolve(); await turn();
  assert.equal(images().length, 0);
  assert.match(root.textContent, /No species are available/);
});

test('photo helper rejects paths that could send credentials outside the owner photo route', () => {
  assert.throws(() => api.photo('https://evil.example/photos/fish.jpg'));
  assert.throws(() => api.photo('/photos/../auth/me'));
  assert.equal(api.speciesImage('https://evil.example/art.jpg'), null);
});


test('refresh and page exit release catch photo object URLs', async () => {
  setup(); data.caughtSpecies = [caught];
  const revoked = [];
  const original = URL.revokeObjectURL;
  URL.revokeObjectURL = (url) => { revoked.push(url); original(url); };
  try {
    start(); await turn();
    const first = images()[0].attrs.src;
    reopen(); await turn();
    assert.ok(revoked.includes(first));
    const second = images()[0].attrs.src;
    events.pagehide.forEach((fn) => fn());
    assert.ok(revoked.includes(second));
  } finally { URL.revokeObjectURL = original; }
});
