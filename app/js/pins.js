// My map: the angler's own pins and unpinned stops drawn on the Explore map, and the pin sheet
// (facts, linked trips with undo, the conditions panel and the match). Every number and word
// about pins comes from /pins/labels and the pin routes; nothing here decides what a rating means.

import * as api from './api.js';
import { h, fill } from './util.js';

const L = window.L;
const LONG_PRESS_MS = 600;
const LONG_PRESS_SLOP_PX = 10;

// ── pure helpers (no DOM, tested in tests/js/pins.test.mjs) ──────────────────

export function ageText(row) {
  return row.age_label || null;
}

// One line saying where a reading came from: "Open-Meteo · 3 h ago", plus the station and how
// far away it is when there is one. An empty row says why, in the server's own words.
export function sourceLine(row) {
  const bits = [];
  if (row.source) bits.push(row.source);
  if (row.station) bits.push(row.distance_km != null ? `${row.station}, ${row.distance_km} km away` : row.station);
  const age = ageText(row);
  if (age) bits.push(age);
  return bits.join(' · ');
}

export function valueText(row, labels) {
  if (row.value == null || row.value === '') {
    return (labels.empty_reason_labels || {})[row.empty_reason] || 'No reading';
  }
  const trend = (labels.trend_labels || {})[row.value];
  if (trend) return trend;
  return row.unit ? `${row.value} ${row.unit}` : String(row.value);
}

// Rows in the order the server sent them, grouped by `group`, groups in first-seen order.
export function groupRows(rows) {
  const groups = [];
  const index = new Map();
  for (const r of rows) {
    if (!index.has(r.group)) { index.set(r.group, { group: r.group, rows: [] }); groups.push(index.get(r.group)); }
    index.get(r.group).rows.push(r);
  }
  return groups;
}

// The stops a pin is linked to, newest trip first, with the words for how each was linked.
export function linkedStops(detail, labels) {
  const out = [];
  for (const t of detail.trips || []) {
    for (const s of t.stops || []) {
      out.push({
        sessionId: t.session_id, stopId: s.stop_id, date: t.date || t.date_approx || 'undated',
        rating: t.rating, kind: s.kind, kindLabel: (labels.link_kind_labels || {})[s.kind] || s.kind,
        location: s.location, distanceM: s.distance_m,
      });
    }
  }
  return out.sort((a, b) => String(b.date).localeCompare(String(a.date)));
}

// "3 visits · 7 fish · 2 species". A pin with no trips says so rather than printing zeros.
export function factsLine(facts) {
  if (!facts.visits) return 'No logged trips here yet';
  const bits = [`${facts.visits} ${facts.visits === 1 ? 'visit' : 'visits'}`, `${facts.fish_logged} fish`];
  bits.push(`${facts.species.length} species`);
  return bits.join(' · ');
}

// ── the layer and the sheet ──────────────────────────────────────────────────

export function initPins({ map, canvas, panel, onOpen, onClose }) {
  const layer = L.layerGroup();
  let labels = null;
  let on = false;
  let data = null;
  let openId = null;
  let marker = null;

  const labelsReady = () => (labels ? Promise.resolve(labels) : api.pinLabels().then((l) => (labels = l)));
  const closeBtn = () => h('button', { class: 'x', type: 'button', 'aria-label': 'Close', onclick: close }, '×');

  function close() {
    openId = null;
    if (marker) { marker.remove(); marker = null; }
    onClose();
  }

  // ── drawing ────────────────────────────────────────────────────────────────
  async function load() {
    if (!on || api.isDemo()) return;
    try {
      data = await api.myPins();
      draw();
    } catch (e) {
      onOpen(() => fill(panel, head('My map'), h('p', { class: 'muted' }, e.message),
        h('button', { class: 'btn', type: 'button', onclick: load }, 'Try again')));
    }
  }

  function draw() {
    layer.clearLayers();
    if (!data) return;
    for (const s of data.unpinned_stops) {
      L.circleMarker([s.lat, s.lng], {
        renderer: canvas, radius: 5, color: '#fff', weight: 1, fillColor: '#6B5B7B', fillOpacity: 0.4,
      }).bindTooltip(h('span', null, `${s.location} · ${s.date || 'undated'}`), { direction: 'top' })
        .on('click', (ev) => { L.DomEvent.stop(ev); openStop(s); })
        .addTo(layer);
    }
    for (const p of data.pins) {
      L.circleMarker([p.lat, p.lng], {
        renderer: canvas, radius: p.is_favourite ? 10 : 8, color: '#fff', weight: 2,
        fillColor: p.state === 'visited' ? '#2E4A6B' : '#6B7A9A', fillOpacity: 0.95,
      }).bindTooltip(h('span', null, p.name), { direction: 'top' })
        .on('click', (ev) => { L.DomEvent.stop(ev); open(p.id); })
        .addTo(layer);
    }
  }

  function setOn(next) {
    on = next && !api.isDemo();
    if (on) { layer.addTo(map); load(); } else { layer.remove(); if (openId) close(); }
  }

  // ── long-press to create ───────────────────────────────────────────────────
  // Right-click covers a mouse; a held touch covers a phone. Leaflet's own long-press support is
  // not reliable across browsers, so the hold is timed here and cancelled by any drag or second finger.
  const el = map.getContainer();
  let timer = null;
  let start = null;
  let swallowClickUntil = 0;
  const cancelHold = () => { clearTimeout(timer); timer = null; start = null; };
  el.addEventListener('pointerdown', (ev) => {
    if (!on || ev.pointerType === 'mouse' || !ev.isPrimary) return cancelHold();
    start = { x: ev.clientX, y: ev.clientY };
    timer = setTimeout(() => {
      const at = map.mouseEventToLatLng(ev);
      cancelHold();
      swallowClickUntil = Date.now() + 700; // lifting the finger would otherwise click the map and close the prompt
      askName(at.lat, at.lng);
    }, LONG_PRESS_MS);
  });
  el.addEventListener('click', (ev) => {
    if (Date.now() < swallowClickUntil) { ev.stopPropagation(); ev.preventDefault(); }
  }, true);
  el.addEventListener('pointermove', (ev) => {
    if (start && Math.hypot(ev.clientX - start.x, ev.clientY - start.y) > LONG_PRESS_SLOP_PX) cancelHold();
  });
  for (const t of ['pointerup', 'pointercancel', 'pointerleave']) el.addEventListener(t, cancelHold);
  map.on('contextmenu', (ev) => { if (on) askName(ev.latlng.lat, ev.latlng.lng); });
  map.on('zoomstart movestart', cancelHold);

  // ── panels ─────────────────────────────────────────────────────────────────
  const head = (title, kicker) => h('div', { class: 'panel-head' },
    h('div', null, kicker ? h('p', { class: 'kicker' }, kicker) : null, h('h2', null, title)), closeBtn());

  function show(render) { onOpen(render); }

  // The name prompt: a pin needs a name; the point is already chosen.
  function askName(lat, lng, { fromStopId = null, suggested = '' } = {}) {
    const input = h('input', {
      type: 'text', class: 'field', maxlength: 120, value: suggested, 'aria-label': 'Pin name', placeholder: 'Name this spot',
    });
    const msg = h('p', { class: 'muted small', role: 'status' });
    const save = h('button', { class: 'btn primary tap', type: 'button' }, 'Save pin');
    save.addEventListener('click', async () => {
      const name = input.value.trim();
      if (!name) { msg.textContent = 'Give the pin a name first.'; return; }
      save.disabled = true; msg.textContent = 'Saving…';
      try {
        const body = { name, lat, lng };
        if (fromStopId != null) body.from_stop_id = fromStopId;
        const made = await api.createPin(body);
        await load();
        open(made.pin.id, { inferred: made.inferred_stop_ids || [] });
      } catch (e) {
        save.disabled = false; msg.textContent = e.message;
      }
    });
    show(() => fill(panel, head('New pin', 'My map'),
      h('p', { class: 'muted small' }, `At ${lat.toFixed(4)}, ${lng.toFixed(4)}.`), input, msg,
      h('div', { class: 'actions' }, save, h('button', { class: 'btn tap', type: 'button', onclick: close }, 'Cancel'))));
    input.focus();
  }

  // A logged stop that is not on a pin yet: the sheet offers "Pin this spot".
  function openStop(s) {
    show(() => fill(panel, head(s.location, 'Unpinned stop'),
      h('p', { class: 'muted' }, `${s.date || 'undated'}${s.species.length ? ' · ' + s.species.join(', ') : ' · no fish logged'}`),
      s.candidates.length ? h('div', null,
        h('p', { class: 'small b' }, 'Pins within reach'),
        s.candidates.map((c) => h('button', { class: 'btn tap', type: 'button', onclick: async () => {
          await api.linkStop(c.pin_id, s.stop_id); await load(); open(c.pin_id);
        } }, `Link to ${c.name} (${Math.round(c.distance_m)} m)`))) : null,
      h('button', { class: 'btn primary tap', type: 'button', onclick: () => askName(s.lat, s.lng, { fromStopId: s.stop_id, suggested: s.location === 'Unknown' ? '' : s.location }) }, 'Pin this spot')));
  }

  // Called by the log screen after a trip is saved: stop is one entry of the log response's pin_links.
  function offerPinThisSpot(stop) {
    if (stop.lat == null || stop.lng == null) return;
    map.setView([stop.lat, stop.lng], Math.max(map.getZoom(), 14));
    askName(stop.lat, stop.lng, { fromStopId: stop.stop_id, suggested: stop.location_name || '' });
  }

  async function open(id, { inferred = [] } = {}) {
    openId = id;
    show(() => fill(panel, head('Loading pin…'), h('p', { class: 'muted' }, 'Loading…')));
    let detail;
    try {
      [labels, detail] = await Promise.all([labelsReady(), api.pinDetail(id)]);
    } catch (e) {
      if (openId !== id) return;
      show(() => fill(panel, head('Could not load this pin'), h('p', { class: 'muted' }, e.message),
        h('button', { class: 'btn tap', type: 'button', onclick: () => open(id) }, 'Try again')));
      return;
    }
    if (openId !== id) return;
    if (marker) marker.remove();
    marker = L.circleMarker([detail.pin.lat, detail.pin.lng], {
      radius: 15, color: '#1E2A27', weight: 2, fill: false, interactive: false,
    }).addTo(map);
    map.panTo([detail.pin.lat, detail.pin.lng]);
    renderSheet(detail, inferred);
  }

  function renderSheet(detail, inferred) {
    const { pin, facts } = detail;
    const stateLabel = (labels.state_labels || {})[pin.state] || pin.state;
    const links = linkedStops(detail, labels);
    const undone = []; // stops unlinked in this view, offered back as "Link again"
    const linkBox = h('div', null);

    const drawLinks = () => fill(linkBox,
      links.length || undone.length ? h('ul', { class: 'pins' },
        links.map((l) => h('li', null,
          h('span', null, `${l.date} · ${l.location || 'stop'} · `, h('span', { class: 'tag' }, l.kindLabel)),
          h('button', { class: 'btn tap', type: 'button', onclick: async (ev) => {
            ev.target.disabled = true;
            try { await api.unlinkStop(pin.id, l.stopId); } catch (e) { ev.target.disabled = false; return; }
            links.splice(links.indexOf(l), 1); undone.push(l); drawLinks();
          } }, 'Undo link'))),
        undone.map((l) => h('li', null,
          h('span', { class: 'muted' }, `${l.date} · ${l.location || 'stop'} · unlinked`),
          h('button', { class: 'btn tap', type: 'button', onclick: async (ev) => {
            ev.target.disabled = true;
            try { await api.linkStop(pin.id, l.stopId); } catch (e) { ev.target.disabled = false; return; }
            undone.splice(undone.indexOf(l), 1); links.push({ ...l, kind: 'confirmed', kindLabel: labels.link_kind_labels.confirmed }); drawLinks();
          } }, 'Link again')))) : h('p', { class: 'muted' }, 'No trips linked yet. A trip logged within '
        + `${labels.link_radius_m} m of this pin links to it by itself.`));
    drawLinks();

    const condBox = h('div', null, h('p', { class: 'muted' }, 'Loading conditions…'));
    const matchBox = h('div', null, h('p', { class: 'muted' }, 'Loading…'));

    show(() => fill(panel,
      head(pin.name, `${stateLabel}${pin.is_favourite ? ' · favourite' : ''}`),
      inferred.length ? h('p', { class: 'note' }, `${inferred.length} earlier ${inferred.length === 1 ? 'stop was' : 'stops were'} linked to this pin automatically. You can undo that below.`) : null,
      h('p', null, factsLine(facts)),
      facts.species.length ? h('p', { class: 'muted small' }, facts.species.join(', ')) : null,
      facts.biggest_fish ? h('p', { class: 'muted small' }, `Biggest: ${facts.biggest_fish.species || 'unnamed species'}, ${facts.biggest_fish.size_cm} cm`) : null,
      facts.fish_per_hour != null ? h('p', { class: 'muted small' }, `${facts.fish_per_hour} fish per hour over ${facts.fish_per_hour_trips} timed ${facts.fish_per_hour_trips === 1 ? 'trip' : 'trips'} here`) : null,
      facts.last_visit ? h('p', { class: 'muted small' }, `Last visit ${facts.last_visit}`) : null,
      pin.notes ? h('p', { class: 'small' }, pin.notes) : null,
      h('div', { class: 'actions' },
        h('button', { class: 'btn tap', type: 'button', 'aria-pressed': pin.is_favourite, onclick: async () => {
          await api.updatePin(pin.id, { is_favourite: !pin.is_favourite }); await load(); open(pin.id);
        } }, pin.is_favourite ? 'Remove favourite' : 'Mark favourite'),
        h('button', { class: 'btn tap', type: 'button', onclick: () => renameSheet(detail) }, 'Rename or edit notes')),
      h('details', { class: 'blk', open: true }, h('summary', null, 'Conditions here now'), condBox),
      h('details', { class: 'blk', open: true }, h('summary', null, labels.match_indicator_label), matchBox),
      h('details', { class: 'blk', open: true }, h('summary', null, 'Linked trips'), linkBox),
      detail.recalled.length ? h('details', { class: 'blk' }, h('summary', null, `Fished here before · ${labels.recalled_marker}`),
        h('ul', null, detail.recalled.map((r) => h('li', null,
          `${r.date_approx || 'sometime'}${r.species ? ' · ' + r.species : ''} `, h('span', { class: 'tag' }, labels.recalled_marker)))),
        h('p', { class: 'muted small' }, 'Recalled records are your memory, not logged trips, and never count in any total.')) : null,
      h('button', { class: 'btn tap danger', type: 'button', onclick: () => confirmDelete(detail) }, 'Delete pin')));

    loadConditions(pin.id, condBox);
    loadMatch(pin.id, matchBox);
  }

  // ── (b) conditions and match, each with its own loading, empty and error state ──
  async function loadConditions(id, box) {
    try {
      const rows = await api.pinConditions(id);
      if (openId !== id) return;
      if (!rows.length) { fill(box, h('p', { class: 'muted' }, 'No conditions are available for this pin.')); return; }
      const g = labels.condition_group_labels || {};
      fill(box, groupRows(rows).map((grp) => h('div', { class: 'cond-group' },
        h('p', { class: 'small b' }, g[grp.group] || grp.group),
        h('ul', { class: 'cond' }, grp.rows.map((r) => h('li', { class: r.stale ? 'stale' : '' },
          h('div', { class: 'cond-main' }, h('span', null, r.label),
            h('b', { class: 'num' }, valueText(r, labels)),
            r.stale ? h('span', { class: 'tag stale-tag' }, labels.stale_label) : null),
          sourceLine(r) ? h('div', { class: 'muted small' }, sourceLine(r)) : null,
          r.stale ? h('div', { class: 'muted small' }, labels.stale_note) : null,
          r.meaning ? h('div', { class: 'muted small' }, r.meaning) : null))))));
    } catch (e) {
      if (openId === id) fill(box, h('p', { class: 'muted' }, e.message),
        h('button', { class: 'btn tap', type: 'button', onclick: () => { fill(box, h('p', { class: 'muted' }, 'Loading conditions…')); loadConditions(id, box); } }, 'Try again'));
    }
  }

  async function loadMatch(id, box) {
    try {
      const m = await api.pinMatch(id);
      if (openId !== id) return;
      // Hidden: fewer rated trips than the minimum. The server's headline says how many more; nothing else.
      if (m.status === 'hidden') { fill(box, h('p', { class: 'muted' }, m.headline)); return; }
      fill(box,
        h('p', { class: 'b' }, m.status_label || m.headline),
        h('p', { class: 'muted small' }, m.headline),
        m.comparisons.length ? h('ul', { class: 'small' }, m.comparisons.map((c) => h('li', null, c.text))) : null,
        m.left_out.length ? h('p', { class: 'muted small' }, 'Not compared: ' + m.left_out.map((x) => `${x.label} (${x.text})`).join('; ')) : null,
        h('p', { class: 'muted small' }, m.reason));
    } catch (e) {
      if (openId === id) fill(box, h('p', { class: 'muted' }, e.message));
    }
  }

  function renameSheet(detail) {
    const { pin } = detail;
    const name = h('input', { type: 'text', class: 'field', maxlength: 120, value: pin.name, 'aria-label': 'Pin name' });
    const notes = h('textarea', { class: 'field', rows: 4, maxlength: 2000, 'aria-label': 'Notes' }, pin.notes || '');
    const msg = h('p', { class: 'muted small', role: 'status' });
    show(() => fill(panel, head('Edit pin'), name, notes, msg,
      h('div', { class: 'actions' },
        h('button', { class: 'btn primary tap', type: 'button', onclick: async () => {
          if (!name.value.trim()) { msg.textContent = 'A pin needs a name.'; return; }
          try { await api.updatePin(pin.id, { name: name.value.trim(), notes: notes.value.trim() }); await load(); open(pin.id); }
          catch (e) { msg.textContent = e.message; }
        } }, 'Save'),
        h('button', { class: 'btn tap', type: 'button', onclick: () => open(pin.id) }, 'Cancel'))));
  }

  function confirmDelete(detail) {
    const { pin } = detail;
    show(() => fill(panel, head(`Delete ${pin.name}?`),
      h('p', { class: 'muted' }, 'Its trips are kept and become unpinned stops. Records you recalled for this pin are deleted with it.'),
      h('div', { class: 'actions' },
        h('button', { class: 'btn tap danger', type: 'button', onclick: async () => {
          await api.deletePin(pin.id); close(); await load();
        } }, 'Delete'),
        h('button', { class: 'btn tap', type: 'button', onclick: () => open(pin.id) }, 'Keep it'))));
  }

  // dismiss: the map already cleared its own panel, so do not call onClose again.
  const dismiss = () => { openId = null; if (marker) { marker.remove(); marker = null; } };

  return { setOn, dismiss, reload: load, open, offerPinThisSpot, isOn: () => on, hasOpen: () => openId != null };
}
