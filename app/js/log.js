// Log screen: record an outing, catch or blank. Where (the place picked on the map, or the phone's
// location), when (an optional start/stop timer), what (species from the FishDex pool, count, size),
// notes and one optional photo. Submits to POST /log-trip, or /log-trip/photo when a photo is attached.

import * as api from './api.js';
import * as store from './store.js';
import { h, fill } from './util.js';
import { speciesPool, searchSpecies, buildTrip, parseSize, formatElapsed } from './logpayload.js';

const TIMER_KEY = 'fishdex.log.timer.v1';

function loadTimer() {
  try {
    const t = JSON.parse(localStorage.getItem(TIMER_KEY) || 'null');
    return t && typeof t.startedAt === 'string' && !Number.isNaN(Date.parse(t.startedAt)) ? t : null;
  } catch (e) { return null; }
}
function saveTimer(t) {
  try {
    if (t) localStorage.setItem(TIMER_KEY, JSON.stringify(t)); else localStorage.removeItem(TIMER_KEY);
  } catch (e) { /* private window: the timer then lasts until reload */ }
}

export function initLog(root, { goto }) {
  // ── state ────────────────────────────────────────────────────────────────
  let pool = null;            // null = not loaded, [] = loaded (maybe empty)
  let poolError = '';
  let device = null;          // {lat, lng} from the phone
  let deviceMsg = '';
  let useDevice = false;
  let blank = false;
  let catches = [];           // {species, count, sizeText}
  let query = '';
  let notesText = '';
  let timer = loadTimer();    // {startedAt, endedAt?}
  let photo = null;
  let submitting = false;
  let result = null;
  let error = '';
  let tick = null;

  const body = h('div', { class: 'log-body' });
  root.append(h('div', { class: 'log-wrap' }, body));

  // ── data ─────────────────────────────────────────────────────────────────
  async function loadPool() {
    if (pool || api.isDemo()) return;
    try {
      pool = speciesPool(await api.fishdex());
      poolError = '';
    } catch (e) {
      poolError = e.message;
    }
    draw();
  }

  function locate() {
    if (!navigator.geolocation) { deviceMsg = "This browser can't share a location."; draw(); return; }
    deviceMsg = 'Finding you…';
    draw();
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        device = { lat: pos.coords.latitude, lng: pos.coords.longitude };
        useDevice = true;
        deviceMsg = '';
        draw();
      },
      (err) => { deviceMsg = err.code === 1 ? 'Location is blocked for this site.' : "Couldn't get a location fix."; draw(); },
      { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 });
  }

  // The chosen point: the phone's, if picked, otherwise the place picked on the map.
  function where() {
    if (useDevice && device) return { name: 'Your location', lat: device.lat, lng: device.lng };
    const pl = store.get().place;
    return pl && Number.isFinite(pl.lat) && Number.isFinite(pl.lng) ? { name: pl.name, lat: pl.lat, lng: pl.lng } : null;
  }

  // ── timer ────────────────────────────────────────────────────────────────
  function startTimer() { timer = { startedAt: new Date().toISOString() }; saveTimer(timer); draw(); }
  function stopTimer() { timer = { ...timer, endedAt: new Date().toISOString() }; saveTimer(timer); draw(); }
  function resetTimer() { timer = null; saveTimer(null); draw(); }
  function updateClock() {
    const el = document.getElementById('log-clock');
    if (!el || !timer) return;
    el.textContent = formatElapsed((timer.endedAt ? Date.parse(timer.endedAt) : Date.now()) - Date.parse(timer.startedAt));
  }

  // ── catches ──────────────────────────────────────────────────────────────
  function addSpecies(name) {
    const have = catches.find((c) => c.species.toLowerCase() === name.toLowerCase());
    if (have) have.count += 1; else catches.push({ species: name, count: 1, sizeText: '' });
    blank = false;
    query = '';
    draw();
  }

  function validate() {
    const w = where();
    if (!w) return 'Pick where you fished: choose a spot on the map or use your location.';
    if (!blank && !catches.length) return 'Add the fish you caught, or choose “No fish”.';
    for (const c of catches) {
      const s = parseSize(c.sizeText);
      if (s.error) return `${c.species}: ${s.error}`;
    }
    if (timer && !timer.endedAt) return 'Stop the timer first, or reset it.';
    return '';
  }

  async function submit() {
    error = validate();
    if (error) { draw(); return; }
    submitting = true;
    draw();
    const trip = buildTrip({
      place: where(),
      catches: blank ? [] : catches.map((c) => ({ species: c.species, count: c.count, sizeCm: parseSize(c.sizeText).value })),
      notes: notesText,
      startedAt: timer && timer.startedAt,
      endedAt: timer && timer.endedAt,
    });
    try {
      result = photo ? await api.logTripPhoto(trip, photo) : await api.logTrip(trip);
      catches = []; blank = false; photo = null; timer = null; saveTimer(null); query = ''; notesText = '';
      pool = null; // a new species changes what the Dex and the picker show as caught
    } catch (e) {
      error = e.message;
    }
    submitting = false;
    draw();
    if (result) loadPool();
  }

  // ── drawing ──────────────────────────────────────────────────────────────
  function drawWhere() {
    const pl = store.get().place;
    const w = where();
    return h('section', { class: 'log-sec' },
      h('h3', null, 'Where'),
      w ? h('p', null, h('b', null, w.name), h('span', { class: 'muted small' }, ` ${w.lat.toFixed(4)}, ${w.lng.toFixed(4)}`))
        : h('p', { class: 'muted' }, 'No place yet.'),
      h('div', { class: 'row' },
        h('button', { class: 'btn', type: 'button', onclick: () => { useDevice = false; window.dispatchEvent(new Event('fishdex:pick-location')); goto('map'); } }, pl ? 'Change on the map' : 'Choose on the map'),
        h('button', { class: 'btn', type: 'button', onclick: locate }, 'Use my location'),
        useDevice && pl && h('button', { class: 'btn', type: 'button', onclick: () => { useDevice = false; draw(); } }, `Use ${pl.name}`)),
      deviceMsg && h('p', { class: 'muted small', role: 'status' }, deviceMsg));
  }

  function drawTimer() {
    let inner;
    if (!timer) {
      inner = h('button', { class: 'btn', type: 'button', onclick: startTimer }, 'Start fishing');
    } else {
      inner = h('div', { class: 'row' },
        h('span', { id: 'log-clock', class: 'clock num', role: 'timer' }, formatElapsed(0)),
        !timer.endedAt && h('button', { class: 'btn primary', type: 'button', onclick: stopTimer }, 'Stop'),
        h('button', { class: 'btn', type: 'button', onclick: resetTimer }, 'Reset'));
    }
    return h('section', { class: 'log-sec' }, h('h3', null, 'When'),
      h('p', { class: 'muted small' }, timer ? (timer.endedAt ? 'Timer stopped. These times are logged with the trip.' : 'Timer running. Stop it when you are done.')
        : 'Optional. Start the timer when you begin and the trip logs its start and end times.'),
      inner);
  }

  function drawPicker() {
    if (api.isDemo()) return h('p', { class: 'muted' }, 'Sign in to log trips.');
    if (poolError) {
      return h('div', null, h('p', { class: 'form-err', role: 'alert' }, `Couldn't load the species list: ${poolError}`),
        h('button', { class: 'btn', type: 'button', onclick: () => { poolError = ''; loadPool(); draw(); } }, 'Try again'));
    }
    if (!pool) return h('p', { class: 'muted', role: 'status' }, 'Loading species…');
    const input = h('input', {
      class: 'log-input', type: 'search', value: query, placeholder: 'Search by common name', 'aria-label': 'Search species',
      autocomplete: 'off', oninput: (e) => { query = e.target.value; drawResults(); },
    });
    const results = h('div', { class: 'log-results', id: 'log-results' });
    function drawResults() {
      const list = searchSpecies(pool, query);
      fill(results, list.map((s) => h('button', { class: 'log-pick', type: 'button', onclick: () => addSpecies(s.name) },
        s.name, s.caught && h('span', { class: 'tag record' }, 'caught before'))),
      query.trim() && !list.length && h('p', { class: 'muted small' }, `No species named “${query.trim()}” in the list.`));
    }
    drawResults();
    return h('div', null, input, results);
  }

  function drawCatches() {
    return h('section', { class: 'log-sec' },
      h('h3', null, 'Catches'),
      h('button', {
        class: `log-blank${blank ? ' on' : ''}`, type: 'button', 'aria-pressed': blank ? 'true' : 'false',
        onclick: () => { blank = !blank; if (blank) catches = []; draw(); },
      }, 'No fish', h('span', { class: 'muted small' }, ' · a blank trip counts too')),
      !blank && drawPicker(),
      !blank && catches.length > 0 && h('ul', { class: 'log-catches' }, catches.map((c, i) => h('li', null,
        h('span', { class: 'sp' }, c.species),
        h('div', { class: 'row' },
          h('button', { class: 'step', type: 'button', 'aria-label': `Fewer ${c.species}`, onclick: () => { c.count -= 1; if (c.count < 1) catches.splice(i, 1); draw(); } }, '−'),
          h('span', { class: 'num count', 'aria-label': `${c.count} ${c.species}` }, String(c.count)),
          h('button', { class: 'step', type: 'button', 'aria-label': `More ${c.species}`, onclick: () => { c.count += 1; draw(); } }, '+'),
          h('input', {
            class: 'log-input size', inputmode: 'decimal', placeholder: 'cm', value: c.sizeText, 'aria-label': `Biggest ${c.species}, cm`,
            oninput: (e) => { c.sizeText = e.target.value; },
          }))))));
  }

  function drawPhoto() {
    const input = h('input', {
      type: 'file', accept: 'image/*', 'aria-label': 'Photo', hidden: true,
      onchange: (e) => { photo = e.target.files[0] || null; draw(); },
    });
    return h('section', { class: 'log-sec' }, h('h3', null, 'Photo'),
      h('p', { class: 'muted small' }, 'Optional. One photo of the water or the fish.'),
      h('div', { class: 'row' }, input,
        h('button', { class: 'btn', type: 'button', onclick: () => input.click() }, photo ? 'Change photo' : 'Add a photo'),
        photo && h('span', { class: 'small' }, photo.name),
        photo && h('button', { class: 'btn', type: 'button', onclick: () => { photo = null; draw(); } }, 'Remove')));
  }

  function drawResult() {
    const r = result;
    const links = (r.pin_links || []).filter(Boolean);
    const caught = (r.catches || []).length;
    return h('section', { class: 'log-sec log-done', role: 'status' },
      h('p', { class: 'kicker' }, 'Logged'),
      h('h2', null, caught ? 'Trip saved' : 'Blank trip saved'),
      h('p', null, caught ? `${caught} ${caught === 1 ? 'catch' : 'catches'} recorded` : 'No fish — that is a real result and it is kept.',
        r.location_name ? ` at ${r.location_name}.` : '.'),
      links.map((l) => l.link
        ? h('p', null, `Linked to your pin “${l.link.name}” (${Math.round(l.link.distance_m)} m away).`)
        : l.candidates && l.candidates.length
          ? h('p', null, `Near ${l.candidates.length} of your pins: ${l.candidates.map((c) => c.name).join(', ')}.`)
          : l.pin_prompt ? h('p', null, 'You have fished here before. Pinning it comes with the pins update.') : null),
      r.reflection && h('div', { class: 'log-reflection' }, h('p', { class: 'kicker' }, 'What this outing tells us'),
        h('p', null, String(r.reflection))),
      h('div', { class: 'actions' },
        h('button', { class: 'btn primary', type: 'button', onclick: () => { result = null; draw(); } }, 'Log another trip')));
  }

  function draw() {
    if (tick) { clearInterval(tick); tick = null; }
    if (result) { fill(body, drawResult()); return; }
    fill(body,
      h('div', { class: 'log-head' }, h('p', { class: 'kicker' }, 'Log'), h('h2', null, 'Log a trip')),
      api.isDemo() && h('p', { class: 'muted' }, 'Sign in to log trips. The demo saves nothing.'),
      drawWhere(), drawTimer(), drawCatches(),
      h('section', { class: 'log-sec' }, h('h3', null, 'Notes'),
        h('textarea', { id: 'log-notes', class: 'log-input', rows: '3', placeholder: 'Optional: water, weather, bait, what you saw', 'aria-label': 'Notes',
          maxlength: '2000', oninput: (e) => { notesText = e.target.value; } }, notesText)),
      drawPhoto(),
      error && h('p', { class: 'form-err', role: 'alert' }, error),
      h('button', { class: 'btn primary log-submit', type: 'button', disabled: submitting || api.isDemo(), onclick: submit },
        submitting ? 'Saving…' : 'Save trip'));
    if (timer && !timer.endedAt) tick = setInterval(updateClock, 1000);
    updateClock();
  }

  store.subscribe(() => { if (!result) draw(); });
  window.addEventListener('fishdex:screen', (e) => {
    if (e.detail === 'log') { loadPool(); draw(); } else if (tick) { clearInterval(tick); tick = null; }
  });
  draw();
}
