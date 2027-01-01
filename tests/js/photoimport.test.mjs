// Run with: node --test tests/js
// Starting a collection from chosen photos: optional, never blocking, nothing saved until the
// person says so, cancelling saves nothing, and the copy never promises a camera-roll scan.
import test from 'node:test';
import assert from 'node:assert/strict';

class El {
  constructor(tag) {
    this.tag = tag; this.kids = []; this.attrs = {}; this.on = {}; this.value = ''; this.checked = false;
    this.classes = new Set(); this.disabled = false; this.hidden = false;
    this.classList = { add: (c) => this.classes.add(c), remove: (c) => this.classes.delete(c), toggle() {} };
  }
  setAttribute(k, v) { this.attrs[k] = v; }
  set className(v) { this.classes = new Set(String(v).split(' ')); }
  addEventListener(t, fn) { this.on[t] = fn; }
  append(...k) { this.kids.push(...k); }
  removeChild(k) { this.kids.splice(this.kids.indexOf(k), 1); }
  get firstChild() { return this.kids[0]; }
  get nodeType() { return 1; }
  focus() {}
  get textContent() { return this.content ?? this.kids.map((k) => k.textContent ?? k.text ?? k).join(' '); }
  set textContent(v) { this.content = v; this.kids = []; }
  all(pred, out = []) { if (pred(this)) out.push(this); this.kids.forEach((k) => k.all && k.all(pred, out)); return out; }
  fire(t, ...a) { return this.on[t] && this.on[t](...a); }
}
globalThis.document = { createElement: (t) => new El(t), createTextNode: (s) => ({ nodeType: 3, text: s }) };
globalThis.window = {};
const { renderPhotoImport, OFFER_TEXT, PHOTO_LIMIT } = await import('../../app/js/photoimport.js');

const tick = () => new Promise((r) => setTimeout(r, 5));
const btn = (f, label) => f.el.all((e) => e.tag === 'button' && e.textContent === label)[0];
const btnLike = (f, re) => f.el.all((e) => e.tag === 'button' && re.test(e.textContent))[0];
const radio = (f, name, value) => f.el.all((e) => e.tag === 'input' && e.attrs.type === 'radio' && e.attrs.name === name && e.attrs.value === value)[0];
const pick = (input) => { input.checked = true; input.fire('change'); };

const fish = (id, extra = {}) => ({ id, state: 'review', photo_url: `/photos/${id}.jpg`, taken_date: null, has_location: false,
  suggestion_state: 'suggested', candidates: [{ species: 'Creek Chub', confidence: 'high' }], note: null, handling_note: null, duplicate_of: null, ...extra });

function fakeApi({ items = [fish(1)], failUploads = [], startError = null } = {}) {
  const calls = [];
  const api = {
    calls,
    startPhotoImport: async (o) => { calls.push(['start', o]); if (startError) throw new Error(startError); return { batch_id: 7 }; },
    uploadImportPhoto: async (id, file) => { calls.push(['upload', file.name]); if (failUploads.includes(file.name)) throw new Error('bad photo'); return items[0]; },
    photoImport: async () => { calls.push(['get']); return { items, species_options: ['Creek Chub', 'Rainbow Darter'] }; },
    commitPhotoImport: async (id, decisions) => { calls.push(['commit', decisions]); return { saved: decisions.filter((d) => d.mine).length, species: ['Rainbow Darter'], unidentified: 0 }; },
    cancelPhotoImport: async (id, o) => { calls.push(['cancel', id, o]); return { status: 'cancelled' }; },
    photo: async () => { throw new Error('no blob in tests'); },
  };
  return api;
}
const files = (n) => Array.from({ length: n }, (_, i) => ({ name: `p${i}.jpg` }));

async function chosen(api, { n = 1, ai = true } = {}) {
  const done = [];
  const f = renderPhotoImport(api, { onDone: (r) => done.push(r), pickFiles: async () => files(n) });
  pick(radio(f, 'import-mode', ai ? 'ai' : 'manual'));
  btn(f, 'Choose photos').fire('click');
  await tick(); await tick();
  return { f, done };
}

test('the offer is optional: Later leaves at once and touches nothing', () => {
  const api = fakeApi();
  const done = [];
  const f = renderPhotoImport(api, { onDone: (r) => done.push(r) });
  assert.match(f.el.textContent, /Start your collection with past catches/);
  btn(f, 'Later').fire('click');
  assert.deepEqual(done, [{ saved: 0 }]);
  assert.equal(api.calls.length, 0);
});

test('the offer says the person chooses the photos, where they go, and never promises a camera-roll scan', () => {
  const f = renderPhotoImport(fakeApi(), {});
  const text = f.el.textContent;
  assert.match(text, /You choose the photos yourself/);
  assert.match(text, /does not look through your camera roll/);
  assert.match(text, /sent to the FishDex server/);
  assert.match(text, /AI service/);
  assert.match(text, /name the species myself/);
  assert.doesNotMatch(text, /automatic|scan your|all your photos|every photo/i);
  assert.equal(`${OFFER_TEXT.saved}`.includes('first-ever'), false);
});

test('choosing photos waits for a choice about AI, and location starts off', async () => {
  const api = fakeApi();
  const f = renderPhotoImport(api, { pickFiles: async () => files(1) });
  assert.equal(btn(f, 'Choose photos').disabled, true);
  const location = f.el.all((e) => e.attrs.name === 'import-location')[0];
  assert.equal(location.checked, false);
  pick(radio(f, 'import-mode', 'manual'));
  assert.equal(btn(f, 'Choose photos').disabled, false);
  btn(f, 'Choose photos').fire('click');
  await tick(); await tick();
  assert.deepEqual(api.calls[0], ['start', { useAi: false, useLocation: false }]);
});

test('a batch is bounded: only the first 20 chosen photos are sent', async () => {
  const api = fakeApi();
  await chosen(api, { n: PHOTO_LIMIT + 5 });
  assert.equal(api.calls.filter((c) => c[0] === 'upload').length, PHOTO_LIMIT);
});

test('one unreadable photo does not stop the rest', async () => {
  const api = fakeApi({ failUploads: ['p1.jpg'] });
  const { f } = await chosen(api, { n: 3 });
  assert.equal(api.calls.filter((c) => c[0] === 'upload').length, 3);
  assert.match(f.el.textContent, /1 photo could not be read/);
});

test('only photos marked as my catch are sent as mine, with the corrected species', async () => {
  const api = fakeApi({ items: [fish(1), fish(2), fish(3)] });
  const { f, done } = await chosen(api);
  const mine1 = radio(f, 'mine-1', 'yes'), no2 = radio(f, 'mine-2', 'no');
  pick(mine1); pick(no2);
  const save = btnLike(f, /^Save \d/);
  assert.equal(save.textContent, 'Save 1 catch');
  const select = f.el.all((e) => e.tag === 'select')[0];
  select.value = 'Rainbow Darter'; // the suggestion was wrong; the person corrects it
  save.fire('click');
  await tick();
  const [, decisions] = api.calls.find((c) => c[0] === 'commit');
  assert.deepEqual(decisions.map((d) => [d.item_id, d.mine]), [[1, true], [2, false], [3, false]]);
  assert.equal(decisions[0].species, 'Rainbow Darter');
  assert.match(f.el.textContent, /first photographed in your imported records/);
  assert.doesNotMatch(f.el.textContent, /first-ever/i);
  btn(f, 'Continue').fire('click');
  assert.deepEqual(done, [{ saved: 1 }]);
});

test('nothing can be saved until a photo is marked as mine', async () => {
  const api = fakeApi();
  const { f } = await chosen(api);
  const save = btnLike(f, /^Save \d/);
  assert.equal(save.disabled, true);
  save.fire('click');
  await tick();
  assert.equal(api.calls.some((c) => c[0] === 'commit'), false);
});

test('photos that do not look like fish are held back until Show all selected photos', async () => {
  const api = fakeApi({ items: [fish(1), fish(2, { suggestion_state: 'no_fish', candidates: [] })] });
  const { f } = await chosen(api);
  assert.equal(radio(f, 'mine-2', 'yes'), undefined);
  btnLike(f, /^Show all selected photos/).fire('click');
  assert.ok(radio(f, 'mine-2', 'yes'), 'the missed photo can still be claimed');
});

test('a species can be kept unidentified, and location is kept only when ticked', async () => {
  const api = fakeApi({ items: [fish(1, { has_location: true, candidates: [], suggestion_state: 'manual' })] });
  const { f } = await chosen(api, { ai: false });
  pick(radio(f, 'mine-1', 'yes'));
  const keep = f.el.all((e) => e.attrs.name === 'loc-1')[0];
  assert.equal(keep.checked, false);
  btnLike(f, /^Save \d/).fire('click');
  await tick();
  const [, decisions] = api.calls.find((c) => c[0] === 'commit');
  assert.equal(decisions[0].species, null);
  assert.equal(decisions[0].keep_location, false);
  assert.equal(decisions[0].date, null);
});

test('skipped duplicates are reported', async () => {
  const api = fakeApi({ items: [fish(1), { id: 2, state: 'duplicate', duplicate_of: 1 }] });
  const { f } = await chosen(api);
  assert.match(f.el.textContent, /1 photo was already added and skipped/);
});

test('cancelling saves nothing: it asks the server to drop the copies and never commits', async () => {
  const api = fakeApi();
  const { f, done } = await chosen(api);
  pick(radio(f, 'mine-1', 'yes'));
  btn(f, 'Cancel import').fire('click');
  await tick();
  assert.equal(api.calls.some((c) => c[0] === 'cancel'), true);
  assert.equal(api.calls.some((c) => c[0] === 'commit'), false);
  assert.match(f.el.textContent, /Nothing was saved/);
  btn(f, 'Continue').fire('click');
  assert.deepEqual(done, [{ saved: 0 }]);
});

test('a failure never traps the person: there is always a way out', async () => {
  const api = fakeApi({ startError: 'The server is down.' });
  const { f, done } = await chosen(api);
  assert.match(f.el.textContent, /could not be added/);
  btn(f, 'Continue').fire('click');
  assert.deepEqual(done, [{ saved: 0 }]);
});

test('closing the window on the review screen asks the server to remove the batch, once', async () => {
  const api = fakeApi();
  const { f, done } = await chosen(api);
  f.abandon();
  f.abandon();
  const cancels = api.calls.filter((c) => c[0] === 'cancel');
  assert.deepEqual(cancels, [['cancel', 7, { keepalive: true }]]);
  assert.equal(api.calls.some((c) => c[0] === 'commit'), false);
  assert.deepEqual(done, []);
});

test('closing before any photo was chosen, or after saving, sends no cancel', async () => {
  const idle = fakeApi();
  renderPhotoImport(idle, {}).abandon();
  assert.equal(idle.calls.length, 0);

  const api = fakeApi();
  const { f } = await chosen(api);
  pick(radio(f, 'mine-1', 'yes'));
  btnLike(f, /^Save 1/).fire('click');
  await tick();
  f.abandon();
  assert.equal(api.calls.some((c) => c[0] === 'cancel'), false);
});
