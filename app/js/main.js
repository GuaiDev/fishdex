// The shell: one header, one set of screens kept alive, one shared store, one sign-in.

import * as api from './api.js';
import * as store from './store.js';
import { h, clear } from './util.js';
import { initMap } from './map.js';
import { initChat } from './chat.js';
import { initAttributions } from './attributions.js';
import { initAccount } from './account.js';
import { initLog } from './log.js';
import { initDex } from './dex.js';
import { renderQuestions } from './onboard.js';
import { initTrips } from './trips.js';
import { initFeedback } from './feedback.js';

const SCREENS = [
  { id: 'map', label: 'Map', icon: 'M9 4 3 6v14l6-2 6 2 6-2V4l-6 2-6-2zM9 4v14M15 6v14' },
  { id: 'log', label: 'Log', icon: 'M5 4h14v16H5zM8 9h8M8 13h8M8 17h4' },
  { id: 'coach', label: 'Coach', icon: 'M4 5h16v11H9l-5 4zM8 9h8M8 12h5' },
  { id: 'trips', label: 'Trips', icon: 'M6 3h12v18H6zM9 7h6M9 11h6M9 15h4' },
  { id: 'dex', label: 'Dex', icon: 'M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2V5zM19 19v2H6' },
  { id: 'anglers', label: 'Anglers', icon: 'M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21c0-4 3.6-7 8-7s8 3 8 7', sample: '../design/lavish/fishdex-anglers.html' },
  { id: 'attributions', label: 'Data sources', hidden: true },
  { id: 'theme', label: 'Theme', icon: 'M12 3a9 9 0 1 0 0 18c1.7 0 2-1.2 1.3-2.2-.8-1.2-.1-2.8 1.4-2.8H17a4 4 0 0 0 4-4c0-5-4-9-9-9z', sample: '../design/lavish/theme-rebuild.html' },
];

SCREENS.push({ id: 'account', label: 'Account', headerOnly: true });

const $ = (id) => document.getElementById(id);
const panes = {};

function buildDemoBanner() {
  $('demo-banner').append(
    h('b', null, 'Demo'), ' — a read-only look at FishDex. Browse the real map and nearby species records; ',
    'the coach shows a saved example and nothing you do is saved. ',
    h('button', { type: 'button', class: 'linklike', onclick: () => showConnect() }, 'Sign in'), ' if you have a token or invite code.');
}

function buildNav() {
  const seg = $('seg'), tabs = $('tabs'), stage = $('stage');
  for (const s of SCREENS) {
    const link = (cls) => h('a', { href: `#/${s.id}`, 'data-id': s.id, class: cls }, s.label);
    if (!s.hidden && !s.headerOnly) {
      seg.append(link());
      tabs.append(h('a', { href: `#/${s.id}`, 'data-id': s.id },
        (() => { const el = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
          el.setAttribute('viewBox', '0 0 24 24'); el.setAttribute('aria-hidden', 'true');
          const p = document.createElementNS('http://www.w3.org/2000/svg', 'path'); p.setAttribute('d', s.icon);
          el.append(p); return el; })(), s.label));
    }
    panes[s.id] = h('section', { class: 'pane', id: `pane-${s.id}`, 'aria-label': s.label });
    stage.append(panes[s.id]);
  }
}

function route() {
  const id = (location.hash.replace(/^#\/?/, '').split('/')[0]) || 'map';
  const s = SCREENS.find((x) => x.id === (id === 'guide' ? 'dex' : id)) || SCREENS[0];
  for (const x of SCREENS) panes[x.id].classList.toggle('on', x.id === s.id);
  for (const c of [$('seg'), $('tabs')]) {
    for (const a of c.children) {
      if (a.dataset.id === s.id) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    }
  }
  if (s.sample && !panes[s.id].firstChild) {
    panes[s.id].append(h('p', { class: 'sample-note' }, 'This screen is still the sample mockup. It connects to the API later.'),
      h('iframe', { class: 'screen-frame', title: s.label, src: s.sample }));
  }
  document.title = `FishDex — ${s.label}`;
  window.dispatchEvent(new CustomEvent('fishdex:screen', { detail: s.id }));
}

const goto = (id) => { location.hash = `#/${id}`; };

function drawPlaceChip() {
  const chip = $('place'), pl = store.get().place;
  clear(chip);
  chip.hidden = !pl;
  if (!pl) return;
  chip.append(h('span', { class: 'pin' }, '◉'), h('span', { class: 'name' }, pl.name),
    h('button', { type: 'button', 'aria-label': 'Clear place', onclick: () => store.clearPlace() }, '×'));
}

// ── connection / sign-in ──────────────────────────────────────────────────
function privacyNote(apiBase) {
  const link = h('a', { target: '_blank', rel: 'noopener noreferrer' }, 'Privacy note');
  try {
    const url = new URL(`${apiBase.replace(/\/+$/, '')}/privacy`);
    if (url.protocol === 'https:' || url.protocol === 'http:') link.setAttribute('href', url.href);
  } catch { /* Leave invalid server addresses unlinked. */ }
  return link;
}

function showConnect(message, linkToken) {
  const dlg = $('connect');
  const conn = api.getConn();
  const err = h('p', { class: 'form-err', role: 'alert' }, message || '');
  const base = h('input', { value: conn.base, 'aria-label': 'API address', autocomplete: 'off' });
  const privacy = h('p', { class: 'muted small' }, privacyNote(base.value));
  base.addEventListener('input', () => clear(privacy).append(privacyNote(base.value)));
  const token = h('input', { placeholder: 'Paste the token', 'aria-label': 'Token', autocomplete: 'off', type: 'password' });
  const code = h('input', { placeholder: 'Invite code', 'aria-label': 'Invite code', autocomplete: 'off' });
  const user = h('input', { placeholder: 'Pick a username', 'aria-label': 'Username', autocomplete: 'off' });

  async function finish(newConn) {
    try {
      await api.me({ base: newConn.base.replace(/\/+$/, ''), token: api.cleanToken(newConn.token) });
      api.saveConn(newConn);
      // Reload so the coach and map are built for a signed-in user, not the demo.
      dlg.close();
      location.reload();
    } catch (e) { err.textContent = e.status === 401 ? 'That token was not accepted.' : e.message; }
  }
  if (linkToken) { showConfirmLinkToken(dlg, linkToken, err); return; }
  clear(dlg).append(h('form', { method: 'dialog', class: 'connect-form', onsubmit: (e) => e.preventDefault() },
    h('p', { class: 'kicker' }, 'FishDex'), h('h2', null, 'Connect to your FishDex'),
    h('p', { class: 'muted' }, 'This app talks to your own FishDex server. Start it with ', h('code', null, 'make serve'), ', then:'),
    h('label', null, 'API address', base),
    h('label', null, h('span', null, 'Token ', h('span', { class: 'muted small' }, '(run ', h('code', null, 'uv run python -m src.cli.main token'), ')')), token),
    h('button', { class: 'btn primary', type: 'button', onclick: () => finish({ base: base.value, token: token.value }) }, 'Connect'),
    api.isDemo() && h('button', { class: 'btn', type: 'button', onclick: () => dlg.close() }, 'Keep exploring the demo'),
    h('details', null, h('summary', null, 'I have an invite code'),
      h('label', null, 'Invite code', code), h('label', null, 'Username', user),
      h('button', { class: 'btn', type: 'button', onclick: async () => {
        try {
          const apiBase = base.value.replace(/\/+$/, '');
          const { questions } = await api.onboardingQuestions(apiBase);
          showOnboarding(dlg, err, { apiBase, code: code.value.trim(), username: user.value.trim(), questions });
        } catch (e) { err.textContent = e.message; }
      } }, 'Continue')),
    privacy, err));
  if (!dlg.open) dlg.showModal();
}

// The first-run questions. Every one must be answered before the account is created;
// the only other way out is back to the connect dialog, which makes no account.
function showOnboarding(dlg, err, { apiBase, code, username, questions }) {
  const create = h('button', { class: 'btn primary', type: 'button', disabled: true }, 'Create account');
  const qs = renderQuestions(questions, () => { create.disabled = !qs.complete(); });
  create.addEventListener('click', async () => {
    if (!qs.complete()) return;
    try {
      const r = await api.signup(apiBase, code, username, qs.answers());
      api.saveConn({ base: apiBase, token: r.token });
      dlg.close();
      location.reload();
    } catch (e) { err.textContent = e.message; }
  });
  clear(dlg).append(h('form', { method: 'dialog', class: 'connect-form', onsubmit: (e) => e.preventDefault() },
    h('p', { class: 'kicker' }, 'FishDex'), h('h2', null, 'A few questions first'),
    h('p', { class: 'muted' }, 'Answer all of them to create your account.'),
    qs.el, privacyNote(apiBase), create,
    h('button', { class: 'btn', type: 'button', onclick: () => showConnect() }, 'Back'), err));
}

// A token that came in through a link: show whose account it is and save only on confirm.
async function showConfirmLinkToken(dlg, linkToken, err) {
  const conn = api.getConn();
  let who = null;
  try {
    who = await api.me({ base: conn.base, token: linkToken });
  } catch (e) {
    err.textContent = e.status === 401 ? 'The token in that link was not accepted.' : e.message;
  }
  const form = h('form', { method: 'dialog', class: 'connect-form', onsubmit: (e) => e.preventDefault() },
    h('p', { class: 'kicker' }, 'FishDex'), h('h2', null, 'Sign in from a link?'));
  if (who) {
    form.append(
      h('p', null, 'This link signs you in to ', h('b', null, who.display_name || who.username), ' on ', h('code', null, conn.base), '.'),
      h('p', { class: 'muted' }, 'Only continue if you expected this. Anything you log will go to that account.'),
      h('button', { class: 'btn primary', type: 'button', onclick: () => {
        api.saveConn({ base: conn.base, token: linkToken });
        dlg.close();
        location.reload();
      } }, 'Sign in as this account'));
  }
  form.append(privacyNote(conn.base), h('button', { class: 'btn', type: 'button', onclick: () => dlg.close() }, 'Cancel'), err);
  clear(dlg).append(form);
  if (!dlg.open) dlg.showModal();
}

function setUser(u) {
  const el = $('who');
  clear(el);
  document.body.classList.toggle('demo', api.isDemo());
  if (api.isDemo()) {
    el.append(h('button', { type: 'button', title: 'Sign in with a token or invite code', onclick: () => showConnect() },
      h('i', { class: 'live' }), 'Demo · Sign in'));
    return;
  }
  el.append(h('button', { type: 'button', title: 'Account', 'aria-label': 'Account', onclick: () => goto('account') },
    h('i', { class: 'live' }), u ? (u.display_name || u.username) : 'Not connected'));
}

let started = false;
let mapApi = null;
let chatApi = null;
async function start() {
  if (!started) {
    started = true;
    mapApi = initMap(panes.map, { goto });
    chatApi = initChat(panes.coach);
    initLog(panes.log, { goto, pinThisSpot: (stop) => mapApi.mine.offerPinThisSpot(stop) });
    initTrips(panes.trips);
    initDex(panes.dex, { goto });
    initAttributions(panes.attributions);
    initAccount(panes.account, { connect: endSession });
    route();
  }
  mapApi.reboot();
}

function endSession(message) {
  store.set({ place: null, chat: { session: null, turns: [] } });
  chatApi?.reset();
  mapApi?.reset();
  setUser(null);
  showConnect(message);
}

async function init() {
  const { token: linkToken } = api.takeLinkParams();
  buildNav();
  buildDemoBanner();
  initFeedback(document.querySelector('.nav-end'), { signIn: () => showConnect() });
  store.subscribe(drawPlaceChip);
  drawPlaceChip();
  window.addEventListener('hashchange', route);
  api.onAuthNeeded((msg) => endSession(msg || 'Please sign in again.'));
  setUser(null);
  if (linkToken) showConnect('', linkToken);
  if (api.isDemo()) { setUser(null); start(); return; }
  try {
    setUser(await api.me());
    start();
  } catch (e) {
    if (e.status === 401) start(); else route();
    if (e.status !== 401) showConnect(e.message);
  }
}

init();
