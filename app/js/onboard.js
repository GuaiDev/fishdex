// The questionnaire: one question at a time, then an editable summary, then save.
// Signup and Account settings use the same flow. Every question needs an answer and
// "Not sure" is an answer, so there is no skip and nobody is stuck on a question they
// cannot answer. Nothing is sent until the summary's own button is pressed.

import { h, clear } from './util.js';

const SECTIONS = {
  capabilities: 'What you can do',
  preferences: 'What you enjoy',
};
const PAIR_BOTH = 'Both appeal to me';
const NOT_SURE = 'Not sure yet';

// A credited photo is only drawn from a plain web path: data from the server never
// becomes a script or a style.
const safeSrc = (src) => (/^(https:\/\/|\/|\.\/)/.test(src || '') ? src : null);

// Plain words for one answer, for the summary step.
export function describeAnswer(q, a) {
  if (a === undefined) return '';
  if (q.kind === 'home') return a.unknown ? NOT_SURE : a.name || 'Your chosen area';
  if (q.kind === 'pair') {
    if (a === 'both') return PAIR_BOTH;
    if (a === 'not_sure') return NOT_SURE;
    return (q.options.find((o) => o.value === a) || {}).label || '';
  }
  const label = (v) => (q.options.find((o) => o.value === v) || {}).label || v;
  return q.kind === 'multi_choice' ? a.map(label).join(', ') : label(a);
}

export const isAnswered = (q, a) => a !== undefined && a !== null && (!Array.isArray(a) || a.length > 0);

const optionBody = (o) => {
  const src = o.image && safeSrc(o.image.src);
  return [
    src && h('img', { class: 'card-photo', src, alt: o.image.alt, loading: 'lazy' }),
    src && h('span', { class: 'card-credit' }, `Photo: ${o.image.credit} · ${o.image.license}`),
    h('span', { class: 'card-text' }, o.label),
  ];
};

// Shows which option(s) are chosen without rebuilding the control (a rebuild would drop focus).
function mark(rows) {
  for (const [input, row] of rows) row.classList.toggle('on', !!input.checked);
}

function choiceControl(q, state, change) {
  const rows = [];
  const body = h('div', { class: 'q-opts', role: 'radiogroup', 'aria-label': q.prompt });
  for (const o of q.options) {
    const input = h('input', { type: 'radio', name: `q-${q.id}`, value: o.value });
    input.checked = state[q.id] === o.value;
    const row = h('label', { class: 'q-opt' }, input, h('span', null, o.label));
    input.addEventListener('change', () => { state[q.id] = o.value; mark(rows); change(); });
    rows.push([input, row]);
    body.append(row);
  }
  mark(rows);
  return body;
}

function multiControl(q, state, change) {
  const rows = [];
  const body = h('div', { class: 'q-opts', role: 'group', 'aria-label': q.prompt });
  const chosen = () => new Set(state[q.id] || []);
  for (const o of q.options) {
    const input = h('input', { type: 'checkbox', name: `q-${q.id}`, value: o.value });
    input.checked = chosen().has(o.value);
    const row = h('label', { class: 'q-opt' }, input, h('span', null, o.label));
    input.addEventListener('change', () => {
      // Not sure stands alone: it cannot be combined with an actual way of fishing.
      let set = chosen();
      if (input.checked) {
        set = o.unknown ? new Set([o.value]) : new Set([...set].filter((v) => !(q.options.find((x) => x.value === v) || {}).unknown).concat(o.value));
      } else {
        set.delete(o.value);
      }
      if (set.size) state[q.id] = [...set]; else delete state[q.id];
      for (const [i, r] of rows) i.checked = set.has(i.value);
      mark(rows);
      change();
    });
    rows.push([input, row]);
    body.append(row);
  }
  mark(rows);
  return body;
}

// A this-or-that pair: the two options as cards (in a random order, so neither side is
// favoured), then Both and Not sure. A card takes a credited photo when the question has
// one and is plain words otherwise.
function pairControl(q, state, change, random, orders) {
  if (!orders.has(q.id)) orders.set(q.id, random() < 0.5 ? q.options : [...q.options].reverse());
  const rows = [];
  const body = h('div', { class: 'pair', role: 'radiogroup', 'aria-label': q.prompt });
  const add = (value, kids, cls) => {
    const input = h('input', { type: 'radio', name: `q-${q.id}`, value });
    input.checked = state[q.id] === value;
    const row = h('label', { class: cls }, input, ...kids);
    input.addEventListener('change', () => { state[q.id] = value; mark(rows); change(); });
    rows.push([input, row]);
    return row;
  };
  const cards = h('div', { class: 'pair-cards' });
  for (const o of orders.get(q.id)) cards.append(add(o.value, optionBody(o), 'pair-card'));
  const alts = h('div', { class: 'pair-alts' });
  alts.append(add('both', [h('span', null, PAIR_BOTH)], 'pair-alt'), add('not_sure', [h('span', null, NOT_SURE)], 'pair-alt'));
  body.append(cards, alts);
  mark(rows);
  return body;
}

// The starting area: search for a town, lake or river by name, tap the map, use the current
// location (only when asked), or say you are not sure. A person without location access, or
// who cannot place themselves on a map, can still answer by name. Coordinates are never typed
// or shown; the server rounds the point to about a kilometre and reads the jurisdiction from it.
function homeControl(q, state, change, searchPlaces) {
  const body = h('div', { class: 'home' });
  const status = h('p', { class: 'muted small', role: 'status', 'aria-live': 'polite' });
  const name = h('input', { type: 'text', 'aria-label': 'Name this area', placeholder: 'Name this area, such as your town', maxlength: 120, autocomplete: 'off' });
  const notSure = h('button', { type: 'button', class: 'btn' }, NOT_SURE);
  const locate = h('button', { type: 'button', class: 'btn' }, 'Use my current location');
  const mapEl = h('div', { class: 'home-map', role: 'application', 'aria-label': 'Map. Tap to choose where you usually start a fishing trip.' });
  const query = h('input', { type: 'search', 'aria-label': 'Search for a town, lake or river', placeholder: 'Search for a town, lake or river', maxlength: 100, autocomplete: 'off' });
  const find = h('button', { type: 'button', class: 'btn' }, 'Search');
  const found = h('ul', { class: 'home-results', 'aria-label': 'Places found' });
  const searchStatus = h('p', { class: 'muted small', role: 'status', 'aria-live': 'polite' });
  const current = state[q.id];
  if (current && !current.unknown) name.value = current.name || '';
  let marker = null;
  let map = null;

  const show = () => {
    const a = state[q.id];
    notSure.classList.toggle('on', !!(a && a.unknown));
    notSure.setAttribute('aria-pressed', String(!!(a && a.unknown)));
    status.textContent = !a ? 'Nothing chosen yet.' : a.unknown ? 'You said you are not sure yet. You can set it later in Account.' : 'Starting area chosen.';
  };
  const choose = (lat, lng, placeName) => {
    if (placeName) name.value = placeName;
    state[q.id] = { name: name.value.trim() || undefined, lat, lng };
    if (!state[q.id].name) delete state[q.id].name;
    if (map && window.L) {
      if (marker) marker.setLatLng([lat, lng]);
      else marker = window.L.circleMarker([lat, lng], { radius: 9, weight: 3 }).addTo(map);
    }
    show();
    change();
  };
  name.addEventListener('input', () => {
    const a = state[q.id];
    if (!a || a.unknown) return;
    const v = name.value.trim();
    if (v) a.name = v; else delete a.name;
    change();
  });
  notSure.addEventListener('click', () => { state[q.id] = { unknown: true }; show(); change(); });
  // Only a press of Search (or Enter) asks: never a keystroke, so one question is one lookup.
  const search = async () => {
    const text = query.value.trim();
    clear(found);
    if (text.length < 3) { searchStatus.textContent = 'Type at least 3 letters to search.'; return; }
    searchStatus.textContent = 'Searching…';
    find.disabled = true;
    try {
      const { results } = await searchPlaces(text);
      searchStatus.textContent = results.length
        ? 'Choose the place you mean. Check the region, in case two towns share a name.'
        : 'No place found by that name. Try another spelling, tap the map, or choose Not sure.';
      for (const r of results) {
        found.append(h('li', null, h('button', { type: 'button', class: 'btn result', onclick: () => {
          clear(found);
          searchStatus.textContent = `Chosen: ${r.label}`;
          choose(r.lat, r.lng, r.name);
          if (map) map.setView([r.lat, r.lng], 11);
        } }, r.label)));
      }
    } catch (e) {
      // The reason is the server's own words (too many searches, or search is down), and the
      // other ways of answering are still there.
      searchStatus.textContent = e.message || 'Search did not work. Tap the map or choose Not sure.';
    } finally {
      find.disabled = false;
    }
  };
  find.addEventListener('click', search);
  query.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); search(); } });
  locate.addEventListener('click', () => {
    if (!navigator.geolocation) { status.textContent = 'This browser cannot share a location. Tap the map instead.'; return; }
    status.textContent = 'Asking for your location…';
    navigator.geolocation.getCurrentPosition(
      (p) => { choose(p.coords.latitude, p.coords.longitude); if (map) map.setView([p.coords.latitude, p.coords.longitude], 11); },
      () => { status.textContent = 'Could not get your location. Tap the map instead.'; },
      { maximumAge: 600000, timeout: 10000 },
    );
  });
  if (searchPlaces) body.append(h('div', { class: 'home-search' }, h('div', { class: 'home-actions' }, query, find), searchStatus, found));
  body.append(
    h('div', { class: 'home-actions' }, locate, notSure), mapEl,
    h('label', { class: 'home-name' }, h('span', null, 'Name this area'), name), status);
  show();

  // Leaflet needs the element in the page before it can measure it, so start it a tick later.
  const start = () => {
    const L = window.L;
    if (!L || map) return;
    const at = state[q.id] && !state[q.id].unknown ? [state[q.id].lat, state[q.id].lng] : null;
    map = L.map(mapEl, { zoomControl: true }).setView(at || [45, -79], at ? 11 : 4);
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    }).addTo(map);
    if (at) marker = L.circleMarker(at, { radius: 9, weight: 3 }).addTo(map);
    map.on('click', (e) => choose(e.latlng.lat, e.latlng.lng));
  };
  return { body, start, stop: () => { if (map) { map.remove(); map = null; marker = null; } } };
}

// Returns { el, answers(), presentedOrder(), complete(), step() }.
//   questions  the list from GET /onboarding/questions
//   initial    answers already given (settings), in the shape the API stores
//   onSubmit   async (answers, { presented_order }) => void, called by the summary's button;
//              presented_order is the left-to-right order each pair was shown in, which the
//              server keeps with the answer so a lean toward the left card can be audited.
//              If it throws, the message is shown and the answers stay as they are
//   onExit     called by Back on the first question (leave without saving)
//   searchPlaces  async (text) => { results: [{ name, label, lat, lng }] }, for the starting-area
//              question's name search; without it the question offers the map and Not sure only
export function renderQuestionnaire(questions, { initial = {}, submitLabel = 'Create account', exitLabel = 'Back', onSubmit, onExit, searchPlaces, random = Math.random } = {}) {
  const state = { ...initial };
  const orders = new Map();
  const el = h('div', { class: 'qflow' });
  const total = questions.length;
  const answered = (q) => isAnswered(q, state[q.id]);
  const complete = () => questions.every(answered);
  let step = complete() ? total : Math.max(0, questions.findIndex((q) => !answered(q)));
  let home = null;
  // Only the pairs this session actually showed: an unseen pair has no order to record.
  const presentedOrder = () => Object.fromEntries([...orders].map(([id, opts]) => [id, opts.map((o) => o.value)]));

  function go(i) {
    if (home) { home.stop(); home = null; }
    step = Math.min(Math.max(i, 0), total);
    render();
  }

  function render() {
    clear(el);
    const q = questions[step];
    const heading = (text) => h('h3', { class: 'qprompt', tabindex: -1 }, text);
    let focusTarget;
    if (!q) {
      focusTarget = heading('Here is where we will start');
      el.append(summary(focusTarget));
    } else {
      focusTarget = heading(q.prompt);
      el.append(questionView(q, focusTarget));
    }
    if (focusTarget.focus) focusTarget.focus();
  }

  function questionView(q, title) {
    const next = h('button', { type: 'button', class: 'btn primary' }, step === total - 1 ? 'Review' : 'Next');
    const sync = () => { next.disabled = !answered(q); };
    let control;
    if (q.kind === 'pair') control = pairControl(q, state, sync, random, orders);
    else if (q.kind === 'multi_choice') control = multiControl(q, state, sync);
    else if (q.kind === 'home') { home = homeControl(q, state, sync, searchPlaces); control = home.body; }
    else control = choiceControl(q, state, sync);
    sync();
    next.addEventListener('click', () => { if (answered(q)) go(step + 1); });
    const back = h('button', { type: 'button', class: 'btn', onclick: () => (step === 0 ? onExit && onExit() : go(step - 1)) }, step === 0 ? exitLabel : 'Back');
    const view = h('div', { class: 'qstep' },
      h('p', { class: 'kicker' }, SECTIONS[q.section], ` · ${step + 1} of ${total}`),
      title, q.why && h('p', { class: 'muted' }, q.why), control,
      h('div', { class: 'qnav' }, back, next));
    if (home) setTimeout(() => home && home.start(), 0);
    return view;
  }

  function summary(title) {
    const list = h('ul', { class: 'qsummary' });
    questions.forEach((q, i) => {
      list.append(h('li', null,
        h('span', { class: 'qs-title' }, q.title),
        h('span', { class: 'qs-answer' }, describeAnswer(q, state[q.id]) || 'Not answered'),
        h('button', { type: 'button', class: 'link', 'aria-label': `Change: ${q.title}`, onclick: () => go(i) }, 'Change')));
    });
    const error = h('p', { class: 'form-err', role: 'alert' });
    const submit = h('button', { type: 'button', class: 'btn primary' }, submitLabel);
    submit.addEventListener('click', async () => {
      if (!complete() || !onSubmit) return;
      submit.disabled = true;
      error.textContent = '';
      try { await onSubmit({ ...state }, { presented_order: presentedOrder() }); } catch (e) { error.textContent = e.message; submit.disabled = false; }
    });
    submit.disabled = !complete();
    return h('div', { class: 'qstep' }, h('p', { class: 'kicker' }, 'Review'), title,
      h('p', { class: 'muted' }, 'These are starting points, not promises. Change any of them now, and again later in Account. They fade as your own trips show what you do.'),
      list, error,
      h('div', { class: 'qnav' }, h('button', { type: 'button', class: 'btn', onclick: () => go(total - 1) }, 'Back'), submit));
  }

  render();
  return { el, answers: () => ({ ...state }), presentedOrder, complete, step: () => step, go };
}
