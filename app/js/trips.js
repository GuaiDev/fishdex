// Trips use the stored snapshot, never today's weather. GET /sessions includes
// the detail fields; older logs may have no catches, timer or reflection yet.
import * as api from './api.js';
import { h, fill, titleCase } from './util.js';

const button = (text, onclick, attrs = {}) => h('button', { type: 'button', class: 'btn', onclick, ...attrs }, text);
const section = (title, ...body) => h('section', { class: 'trip-block' }, h('h3', null, title), ...body);
const species = (s) => s.catches?.length ? s.catches : (s.species_caught || []).map((name) => ({ species: name }));
const outcome = (s) => species(s).map((c) => c.species).join(', ') || 'no fish';

function time(value) {
  if (!value) return h('span', { class: 'muted' }, 'Not recorded');
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? h('span', null, value)
    : h('time', { datetime: value }, parsed.toLocaleString());
}

// Keep evidence labels verbatim if a snapshot field carries one. Plain strings
// (including RECORD / WEB / INFERENCE markers) also remain intact as text.
function evidence(field) {
  if (field == null) return h('span', { class: 'muted' }, 'Not recorded');
  if (typeof field !== 'object') return h('span', null, String(field));
  return h('span', null, field.value ?? field.text ?? 'Not recorded',
    (field.label || field.provenance) && h('span', { class: 'tag' }, field.label || field.provenance));
}

export function initTrips(root) {
  root.classList.add('trips');
  const content = h('div', { class: 'trips-content' });
  root.append(content);
  let sessions = [], labels = {}, selected = null, generation = 0;

  function heading(title = 'Trips') {
    return h('div', { class: 'trips-head' }, h('h2', { tabindex: '-1' }, title),
      button('Refresh', () => refresh()));
  }

  function ratingText(s) {
    return s.rating == null ? 'Not rated' : `${s.rating} · ${labels[s.rating] || ''}`;
  }

  function drawList() {
    selected = null;
    fill(content, heading(), sessions.length
      ? h('ul', { class: 'trip-list' }, sessions.map((s) => h('li', null,
        button([
          h('span', { class: 'trip-title' }, s.location || 'Unknown location'),
          h('span', { class: 'muted small' }, s.date || 'Date not recorded'),
          h('span', null, outcome(s)), h('span', { class: 'small' }, ratingText(s)),
        ], () => open(s.id), { class: 'trip-card' }))))
      : h('p', { role: 'status' }, 'No trips yet. Log an outing, with fish or no fish, to see it here.'));
  }

  function open(id) {
    const s = sessions.find((trip) => trip.id === id);
    if (!s) { drawList(); return; }
    selected = id;
    const status = h('p', { class: 'trip-rating-status', role: 'status', 'aria-live': 'polite' });
    const ratings = h('div', { class: 'trip-ratings', 'aria-label': 'Trip rating' });
    const currentRating = h('p', null, ratingText(s));
    const choices = [[null, 'Not rated'], ...Object.entries(labels).map(([n, label]) => [Number(n), `${n} · ${label}`])];
    const controls = choices.map(([value, label]) => button(label, async () => {
      controls.forEach((b) => { b.disabled = true; });
      fill(status, 'Saving rating…');
      try {
        const saved = await api.rateSession(s.id, value);
        s.rating = saved.rating;
        fill(currentRating, ratingText(s));
        controls.forEach((b, i) => b.setAttribute('aria-pressed', String(choices[i][0] === s.rating)));
        fill(status, 'Rating saved.');
      } catch (e) {
        fill(status, 'Rating was not saved. ', e.message, ' Try again.');
      } finally { controls.forEach((b) => { b.disabled = false; }); }
    }, { 'aria-pressed': String(s.rating === value) }));
    ratings.append(...controls);
    const caught = species(s);
    const conditionNames = { air_temp_c: 'Air temperature (°C)', pressure_hpa: 'Pressure (hPa)', anomaly_flag: 'Conditions note' };
    fill(content, heading(s.location || 'Trip'), button('Back to trips', drawList),
      h('p', { class: 'muted' }, s.date || 'Date not recorded'),
      section('Catches', caught.length ? h('ul', null, caught.map((c) => h('li', null,
        h('b', null, c.species), c.count != null ? ` · ${c.count} fish` : '',
        c.biggest_size_cm != null ? ` · biggest ${c.biggest_size_cm} cm` : c.biggest_size ? ` · ${c.biggest_size}` : '',
        c.bait ? ` · bait: ${c.bait}` : ''))) : h('p', null, 'no fish')),
      section('Conditions snapshot', s.conditions && Object.keys(s.conditions).length
        ? h('dl', null, Object.entries(s.conditions).map(([key, value]) => h('div', null,
          h('dt', null, conditionNames[key] || titleCase(key)), h('dd', null, evidence(value)))))
        : h('p', { class: 'muted' }, 'No conditions snapshot recorded.')),
      section('Trip rating', currentRating, ratings, status),
      section('Times', h('dl', null, h('dt', null, 'Started'), h('dd', null, time(s.started_at)),
        h('dt', null, 'Ended'), h('dd', null, time(s.ended_at)))),
      section('Notes', h('p', { class: 'trip-text' }, s.notes || 'No notes recorded.')),
      section('Reflection', h('p', { class: 'trip-text' }, s.reflection || 'No reflection available for this trip.')));
    content.querySelector('h2').focus();
    root.scrollTop = 0;
  }

  async function refresh() {
    const turn = ++generation;
    if (api.isDemo()) {
      fill(content, h('h2', null, 'Trips'), h('p', null, 'Sign in to see your trips.'));
      return;
    }
    fill(content, heading(), h('p', { role: 'status' }, 'Loading trips…'));
    try {
      const [data, vocabulary] = await Promise.all([api.sessions(), api.pinLabels()]);
      if (turn !== generation) return;
      // The endpoint orders by session id descending (newest logged first).
      sessions = [...data.sessions].sort((a, b) => b.id - a.id);
      labels = vocabulary.rating_labels;
      if (selected != null) open(selected); else drawList();
    } catch (e) {
      if (turn !== generation) return;
      fill(content, heading(), h('p', { role: 'alert' }, 'Could not load trips. ', e.message), button('Try again', refresh));
    }
  }

  window.addEventListener('fishdex:screen', (e) => { if (e.detail === 'trips') refresh(); });
  return { refresh, open };
}
