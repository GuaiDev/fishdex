// Run with: node --test tests/js
// The questionnaire flow: one question at a time, Not sure is an answer, nothing is sent
// until the summary's button, and there is no way to skip a question.
import test from 'node:test';
import assert from 'node:assert/strict';

class El {
  constructor(tag) {
    this.tag = tag; this.kids = []; this.attrs = {}; this.on = {}; this.value = ''; this.checked = false;
    this.classes = new Set(); this.focused = false;
    this.classList = {
      add: (c) => this.classes.add(c), remove: (c) => this.classes.delete(c),
      toggle: (c, on) => { if (on === undefined ? !this.classes.has(c) : on) this.classes.add(c); else this.classes.delete(c); },
    };
  }
  setAttribute(k, v) { this.attrs[k] = v; if (k === 'class') this.classes = new Set(String(v).split(' ')); }
  set className(v) { this.classes = new Set(String(v).split(' ')); }
  addEventListener(t, fn) { this.on[t] = fn; }
  append(...k) { this.kids.push(...k); }
  removeChild(k) { this.kids.splice(this.kids.indexOf(k), 1); }
  get firstChild() { return this.kids[0]; }
  get nodeType() { return 1; }
  focus() { this.focused = true; }
  get textContent() { return this.content ?? this.kids.map((k) => k.textContent ?? k.text ?? k).join(' '); }
  set textContent(v) { this.content = v; this.kids = []; }
  all(pred, out = []) { if (pred(this)) out.push(this); this.kids.forEach((k) => k.all && k.all(pred, out)); return out; }
  fire(t, ...a) { return this.on[t] && this.on[t](...a); }
}
globalThis.document = { createElement: (t) => new El(t), createTextNode: (s) => ({ nodeType: 3, text: s }) };
globalThis.window = {};
const { renderQuestionnaire, describeAnswer, isAnswered } = await import('../../app/js/onboard.js');

const UNSURE = { value: 'unknown', label: 'Not sure yet', unknown: true };
const QUESTIONS = [
  { id: 'starting_area', section: 'capabilities', kind: 'home', title: 'Where you start', prompt: 'Where do you start?', why: 'So the map starts here.', options: [] },
  { id: 'water_access', section: 'capabilities', kind: 'multi_choice', title: 'How you fish', prompt: 'How can you fish?',
    options: [{ value: 'shore', label: 'From the shore' }, { value: 'wading', label: 'Wading' }, UNSURE] },
  { id: 'transport', section: 'capabilities', kind: 'choice', title: 'How you get there', prompt: 'How do you get there?',
    options: [{ value: 'car', label: 'By car' }, { value: 'walk', label: 'On foot' }, UNSURE] },
  { id: 'familiar_or_new', section: 'preferences', kind: 'pair', title: 'Familiar or new water', prompt: 'Which would you rather do?', presentation: 'photo',
    options: [{ value: 'a', label: 'Return to a familiar place' }, { value: 'b', label: 'Try water I have not fished' }] },
  { id: 'size_interest', section: 'preferences', kind: 'pair', title: 'Size', prompt: 'Which would you rather do?',
    options: [{ value: 'a', label: 'Enjoy my catches' }, { value: 'b', label: 'Work toward a personal best' }] },
];
const first = () => 0.1; // fixed order: a then b
const radios = (f, name) => f.el.all((e) => e.tag === 'input' && e.attrs.type === 'radio' && (!name || e.attrs.name === name));
const boxes = (f) => f.el.all((e) => e.tag === 'input' && e.attrs.type === 'checkbox');
const btn = (f, label) => f.el.all((e) => e.tag === 'button' && e.textContent === label)[0];
const pick = (input) => { input.checked = true; input.fire('change'); };
const choose = (f, value) => pick(radios(f).find((r) => r.attrs.value === value));
const tick = () => new Promise((r) => setTimeout(r, 5));

function leaflet() {
  const handlers = {};
  const map = { setView() { return this; }, on(n, f) { handlers[n] = f; }, remove() { map.removed = true; } };
  const layer = () => ({ addTo() { return this; }, setLatLng() {} });
  window.L = { map: () => map, tileLayer: layer, circleMarker: layer };
  return { map, handlers };
}

test('isAnswered: Not sure is an answer, an empty pick is not', () => {
  assert.equal(isAnswered(QUESTIONS[0], undefined), false);
  assert.equal(isAnswered(QUESTIONS[0], { unknown: true }), true);
  assert.equal(isAnswered(QUESTIONS[1], []), false);
  assert.equal(isAnswered(QUESTIONS[3], 'not_sure'), true);
});

test('describeAnswer puts every kind of answer in plain words', () => {
  assert.equal(describeAnswer(QUESTIONS[0], { name: 'Oakville', lat: 1, lng: 2 }), 'Oakville');
  assert.equal(describeAnswer(QUESTIONS[0], { unknown: true }), 'Not sure yet');
  assert.equal(describeAnswer(QUESTIONS[1], ['shore', 'wading']), 'From the shore, Wading');
  assert.equal(describeAnswer(QUESTIONS[2], 'unknown'), 'Not sure yet');
  assert.equal(describeAnswer(QUESTIONS[3], 'b'), 'Try water I have not fished');
  assert.equal(describeAnswer(QUESTIONS[3], 'both'), 'Both appeal to me');
  assert.equal(describeAnswer(QUESTIONS[3], 'not_sure'), 'Not sure yet');
});

test('it opens on the first question, with its reason, and Next waits for an answer', () => {
  const f = renderQuestionnaire(QUESTIONS, { random: first });
  assert.equal(f.step(), 0);
  assert.match(f.el.textContent, /What you can do/);
  assert.match(f.el.textContent, /1 of 5/);
  assert.match(f.el.textContent, /Where do you start\?/);
  assert.match(f.el.textContent, /So the map starts here/);
  assert.equal(btn(f, 'Next').attrs.disabled, undefined);
  assert.equal(btn(f, 'Next').disabled, true);
});

test('there is no skip: no control moves on without an answer, and the summary cannot be sent incomplete', () => {
  const f = renderQuestionnaire(QUESTIONS, { random: first });
  assert.equal(f.el.all((e) => e.tag === 'button' && /skip|later/i.test(e.textContent)).length, 0);
  btn(f, 'Next').fire('click'); // disabled in a browser; the handler must also refuse
  assert.equal(f.step(), 0);
  f.go(QUESTIONS.length); // straight to the summary
  assert.equal(btn(f, 'Create account').disabled, true);
  assert.equal(f.complete(), false);
});

test('Back on the first question leaves the flow; Back elsewhere keeps the answers', () => {
  let exited = 0;
  const f = renderQuestionnaire(QUESTIONS, { random: first, onExit: () => { exited += 1; }, exitLabel: 'Back to sign in',
    initial: { starting_area: { unknown: true }, water_access: ['shore'] } });
  f.go(0);
  btn(f, 'Back to sign in').fire('click');
  assert.equal(exited, 1);
  f.go(2);
  pick(radios(f)[0]);
  btn(f, 'Back').fire('click');
  assert.equal(f.step(), 1);
  btn(f, 'Next').fire('click');
  assert.equal(radios(f)[0].checked, true, 'the earlier answer is still selected');
  assert.equal(f.answers().transport, 'car');
});

test('single choice: one answer, Not sure included, and it enables Next', () => {
  const f = renderQuestionnaire(QUESTIONS, { random: first, initial: { starting_area: { unknown: true }, water_access: ['shore'] } });
  assert.equal(f.step(), 2);
  assert.equal(btn(f, 'Next').disabled, true);
  choose(f, 'unknown');
  assert.equal(f.answers().transport, 'unknown');
  assert.equal(btn(f, 'Next').disabled, false);
});

test('multi choice: Not sure stands alone and picking a real option removes it', () => {
  const f = renderQuestionnaire(QUESTIONS, { random: first, initial: { starting_area: { unknown: true } } });
  const [shore, wading, unsure] = boxes(f);
  pick(shore); pick(wading);
  assert.deepEqual(f.answers().water_access, ['shore', 'wading']);
  pick(unsure);
  assert.deepEqual(f.answers().water_access, ['unknown']);
  assert.equal(shore.checked, false);
  pick(wading);
  assert.deepEqual(f.answers().water_access, ['wading']);
  assert.equal(unsure.checked, false);
  wading.checked = false; wading.fire('change');
  assert.equal(f.answers().water_access, undefined);
  assert.equal(btn(f, 'Next').disabled, true);
});

test('a pair offers its two options plus Both and Not sure, in the order the random source picks', () => {
  const answered = { starting_area: { unknown: true }, water_access: ['shore'], transport: 'car' };
  const forward = renderQuestionnaire(QUESTIONS, { random: () => 0.1, initial: answered });
  assert.deepEqual(radios(forward).map((r) => r.attrs.value), ['a', 'b', 'both', 'not_sure']);
  const flipped = renderQuestionnaire(QUESTIONS, { random: () => 0.9, initial: answered });
  assert.deepEqual(radios(flipped).map((r) => r.attrs.value), ['b', 'a', 'both', 'not_sure']);
  assert.match(forward.el.textContent, /Both appeal to me/);
  assert.match(forward.el.textContent, /Not sure yet/);
  for (const v of ['a', 'both', 'not_sure', 'b']) { choose(forward, v); assert.equal(forward.answers().familiar_or_new, v); }
});

test('a pair card stays in the same order when you come back to it', () => {
  let calls = 0;
  const f = renderQuestionnaire(QUESTIONS, { random: () => { calls += 1; return calls === 1 ? 0.9 : 0.1; }, initial: { starting_area: { unknown: true }, water_access: ['shore'], transport: 'car' } });
  const order = () => radios(f).map((r) => r.attrs.value).join();
  const before = order();
  choose(f, 'a');
  btn(f, 'Next').fire('click');
  btn(f, 'Back').fire('click');
  assert.equal(order(), before);
});

test('a card without a photo is words only; one with a credited photo shows it with alt text and credit', () => {
  const answered = { starting_area: { unknown: true }, water_access: ['shore'], transport: 'car' };
  const plain = renderQuestionnaire(QUESTIONS, { random: first, initial: answered });
  assert.equal(plain.el.all((e) => e.tag === 'img').length, 0);
  const withPhoto = structuredClone(QUESTIONS);
  withPhoto[3].options[0].image = { src: 'https://example.org/pond.jpg', alt: 'A quiet pond', credit: 'A. Person', license: 'CC BY 4.0' };
  const f = renderQuestionnaire(withPhoto, { random: first, initial: answered });
  const img = f.el.all((e) => e.tag === 'img');
  assert.equal(img.length, 1);
  assert.equal(img[0].attrs.alt, 'A quiet pond');
  assert.match(f.el.textContent, /Photo: A\. Person · CC BY 4\.0/);
  assert.match(f.el.textContent, /Return to a familiar place/, 'the caption still carries the choice');
});

test('a photo from anything but a web path is never drawn', () => {
  const bad = structuredClone(QUESTIONS);
  bad[3].options[0].image = { src: 'javascript:alert(1)', alt: 'x', credit: 'c', license: 'l' };
  const f = renderQuestionnaire(bad, { random: first, initial: { starting_area: { unknown: true }, water_access: ['shore'], transport: 'car' } });
  assert.equal(f.el.all((e) => e.tag === 'img').length, 0);
});

test('home: no coordinates are asked for, Not sure is an answer', () => {
  const f = renderQuestionnaire(QUESTIONS, { random: first });
  assert.equal(f.el.all((e) => e.tag === 'input' && e.attrs.type === 'number').length, 0);
  assert.doesNotMatch(f.el.textContent, /latitude|longitude|jurisdiction/i);
  assert.equal(btn(f, 'Next').disabled, true);
  btn(f, 'Not sure yet').fire('click');
  assert.deepEqual(f.answers().starting_area, { unknown: true });
  assert.equal(btn(f, 'Next').disabled, false);
});

test('home: a map tap chooses the area, the name is optional, and Not sure can replace it', async () => {
  const { handlers, map } = leaflet();
  const f = renderQuestionnaire(QUESTIONS, { random: first });
  await tick();
  handlers.click({ latlng: { lat: 43.451, lng: -79.681 } });
  assert.deepEqual(f.answers().starting_area, { lat: 43.451, lng: -79.681 });
  assert.equal(btn(f, 'Next').disabled, false);
  const name = f.el.all((e) => e.tag === 'input' && e.attrs['aria-label'] === 'Name this area')[0];
  name.value = ' Oakville '; name.fire('input');
  assert.deepEqual(f.answers().starting_area, { lat: 43.451, lng: -79.681, name: 'Oakville' });
  btn(f, 'Not sure yet').fire('click');
  assert.deepEqual(f.answers().starting_area, { unknown: true });
  btn(f, 'Next').fire('click');
  assert.equal(map.removed, true, 'the map is taken down when you leave the step');
  delete window.L;
});

test('home: the current location is only asked for when the button is pressed', async () => {
  leaflet();
  let asked = 0;
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { geolocation: { getCurrentPosition: (ok) => { asked += 1; ok({ coords: { latitude: 44.1, longitude: -79.2 } }); } } } });
  const f = renderQuestionnaire(QUESTIONS, { random: first });
  await tick();
  assert.equal(asked, 0);
  btn(f, 'Use my current location').fire('click');
  assert.equal(asked, 1);
  assert.deepEqual(f.answers().starting_area, { lat: 44.1, lng: -79.2 });
  delete window.L; delete globalThis.navigator;
});

test('home: without a map library the other two ways still work', async () => {
  const f = renderQuestionnaire(QUESTIONS, { random: first });
  await tick();
  btn(f, 'Not sure yet').fire('click');
  assert.equal(f.complete(), false);
  assert.equal(btn(f, 'Next').disabled, false);
});

// ── searching for the starting area by name ─────────────────────────────────

const searchBox = (f) => f.el.all((e) => e.tag === 'input' && e.attrs.type === 'search')[0];
const OAKVILLE = { name: 'Oakville', label: 'Oakville, Halton Region, Ontario, Canada', lat: 43.447, lng: -79.667 };
const IOWA = { name: 'Oakville', label: 'Oakville, Eliot Township, Louisa County, Iowa, United States', lat: 41.1, lng: -91.04 };
const resultButtons = (f) => f.el.all((e) => e.tag === 'button' && e.classes.has('result'));

test('home search: a person with no location access and no map can answer by name', async () => {
  const asked = [];
  const f = renderQuestionnaire(QUESTIONS, { random: first, searchPlaces: async (text) => { asked.push(text); return { results: [OAKVILLE, IOWA] }; } });
  await tick();
  assert.ok(searchBox(f), 'the search box is offered');
  searchBox(f).value = ' Oakville ';
  assert.deepEqual(asked, [], 'nothing is asked while typing');
  btn(f, 'Search').fire('click');
  await tick();
  assert.deepEqual(asked, ['Oakville']);
  // Both towns of the name are offered with their region, so the person can tell them apart.
  assert.deepEqual(resultButtons(f).map((b) => b.textContent), [OAKVILLE.label, IOWA.label]);
  assert.equal(f.complete(), false);
  resultButtons(f)[0].fire('click');
  assert.deepEqual(f.answers().starting_area, { name: 'Oakville', lat: 43.447, lng: -79.667 });
  assert.equal(btn(f, 'Next').disabled, false);
  assert.match(f.el.textContent, /Chosen: Oakville, Halton Region/);
});

test('home search: Enter searches, a short text does not, and the choice moves the map', async () => {
  const { map } = leaflet();
  let moved = null;
  map.setView = (at, z) => { moved = [at, z]; return map; };
  const asked = [];
  const f = renderQuestionnaire(QUESTIONS, { random: first, searchPlaces: async (t) => { asked.push(t); return { results: [OAKVILLE] }; } });
  await tick();
  searchBox(f).value = 'ab';
  btn(f, 'Search').fire('click');
  await tick();
  assert.deepEqual(asked, []);
  assert.match(f.el.textContent, /at least 3 letters/);
  searchBox(f).value = 'Oakville';
  searchBox(f).fire('keydown', { key: 'Enter', preventDefault() {} });
  await tick();
  assert.deepEqual(asked, ['Oakville']);
  resultButtons(f)[0].fire('click');
  assert.deepEqual(moved, [[43.447, -79.667], 11]);
  delete window.L;
});

test('home search: no match and a failed search say what else can be done, and Not sure still works', async () => {
  let reply = { results: [] };
  const f = renderQuestionnaire(QUESTIONS, { random: first, searchPlaces: async () => { if (reply.error) throw reply.error; return reply; } });
  await tick();
  searchBox(f).value = 'zzqxjvk';
  btn(f, 'Search').fire('click');
  await tick();
  assert.match(f.el.textContent, /No place found by that name/);
  assert.equal(resultButtons(f).length, 0);
  reply = { error: new Error('Too many searches. Wait a moment, or tap the map instead.') };
  btn(f, 'Search').fire('click');
  await tick();
  assert.match(f.el.textContent, /Too many searches/);
  assert.equal(btn(f, 'Search').disabled, false, 'search can be tried again');
  btn(f, 'Not sure yet').fire('click');
  assert.deepEqual(f.answers().starting_area, { unknown: true });
});

test('home search: without a searchPlaces function the question has no search box', () => {
  const f = renderQuestionnaire(QUESTIONS, { random: first });
  assert.equal(searchBox(f), undefined);
  assert.ok(btn(f, 'Use my current location'));
});

// ── the order each pair was shown in ────────────────────────────────────────

test('the order each pair was shown in goes to the server with the answers', async () => {
  const sent = [];
  let calls = 0;
  const f = renderQuestionnaire(QUESTIONS, {
    random: () => { calls += 1; return calls === 1 ? 0.9 : 0.1; }, // the first pair is flipped, the second is not
    initial: { starting_area: { unknown: true }, water_access: ['shore'], transport: 'car' },
    submitLabel: 'Save',
    onSubmit: async (answers, extras) => { sent.push([answers, extras]); },
  });
  assert.deepEqual(f.presentedOrder(), { familiar_or_new: ['b', 'a'] });
  choose(f, 'a'); btn(f, 'Next').fire('click');
  assert.deepEqual(f.presentedOrder(), { familiar_or_new: ['b', 'a'], size_interest: ['a', 'b'] });
  choose(f, 'b'); btn(f, 'Review').fire('click');
  await btn(f, 'Save').fire('click');
  assert.deepEqual(sent[0][1], { presented_order: { familiar_or_new: ['b', 'a'], size_interest: ['a', 'b'] } });
  assert.equal(sent[0][0].size_interest, 'b');
});

test('a pair that was never shown has no order to send', () => {
  const f = renderQuestionnaire(QUESTIONS, { random: first, initial: filled() });
  assert.deepEqual(f.presentedOrder(), {});
});

function filled() {
  return {
    starting_area: { name: 'Oakville', lat: 43.45, lng: -79.68 }, water_access: ['shore'], transport: 'unknown',
    familiar_or_new: 'both', size_interest: 'not_sure',
  };
}

test('all answered: it opens on the summary, which lists every answer with a Change button each', () => {
  const f = renderQuestionnaire(QUESTIONS, { random: first, initial: filled() });
  assert.equal(f.step(), QUESTIONS.length);
  const text = f.el.textContent;
  assert.match(text, /Here is where we will start/);
  assert.match(text, /Oakville/);
  assert.match(text, /From the shore/);
  assert.match(text, /Both appeal to me/);
  assert.match(text, /fade as your own trips show what you do/);
  assert.equal(f.el.all((e) => e.tag === 'button' && /^Change: /.test(e.attrs['aria-label'] || '')).length, QUESTIONS.length);
});

test('walking through the last question leads to the summary, and nothing is sent on the way', () => {
  let sent = 0;
  const f = renderQuestionnaire(QUESTIONS, { random: first, onSubmit: async () => { sent += 1; } });
  btn(f, 'Not sure yet').fire('click'); btn(f, 'Next').fire('click');
  pick(boxes(f)[2]); btn(f, 'Next').fire('click');
  choose(f, 'car'); btn(f, 'Next').fire('click');
  choose(f, 'a'); btn(f, 'Next').fire('click');
  choose(f, 'b');
  assert.equal(btn(f, 'Review').disabled, false);
  btn(f, 'Review').fire('click');
  assert.equal(f.step(), QUESTIONS.length);
  assert.equal(sent, 0);
  assert.equal(f.complete(), true);
});

test('Change goes back to that question and Review comes back to the summary with the new answer', () => {
  const f = renderQuestionnaire(QUESTIONS, { random: first, initial: filled() });
  f.el.all((e) => e.tag === 'button' && e.attrs['aria-label'] === 'Change: Familiar or new water')[0].fire('click');
  assert.equal(f.step(), 3);
  choose(f, 'b');
  btn(f, 'Next').fire('click');
  btn(f, 'Review').fire('click');
  assert.match(f.el.textContent, /Try water I have not fished/);
  assert.equal(f.answers().familiar_or_new, 'b');
});

test('the summary button sends the answers once; a failure shows why and can be retried', async () => {
  const sent = [];
  let fail = true;
  const f = renderQuestionnaire(QUESTIONS, { random: first, initial: filled(), onSubmit: async (a) => {
    sent.push(a);
    if (fail) throw new Error('That invite code was already used.');
  } });
  const submit = btn(f, 'Create account');
  assert.equal(submit.disabled, false);
  await submit.fire('click');
  assert.equal(sent.length, 1);
  assert.deepEqual(sent[0], filled());
  assert.match(f.el.textContent, /already used/);
  assert.equal(submit.disabled, false);
  fail = false;
  await submit.fire('click');
  assert.equal(sent.length, 2);
});

test('settings wording: the submit label is the caller\'s and the exit says Cancel', () => {
  const f = renderQuestionnaire(QUESTIONS, { random: first, initial: filled(), submitLabel: 'Save answers', exitLabel: 'Cancel' });
  assert.ok(btn(f, 'Save answers'));
  f.go(0);
  assert.ok(btn(f, 'Cancel'));
});
