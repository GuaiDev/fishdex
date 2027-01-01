// The one place that talks to the FishDex API. Everything else calls these.

const KEY = 'fishdex.conn.v1';
// config.js (written by scripts/build_vercel.sh on the hosted site) sets the default API address.
export const DEFAULT_BASE = (window.FISHDEX_CONFIG && window.FISHDEX_CONFIG.api) || 'http://localhost:8000';

export class ApiError extends Error {
  constructor(status, detail) {
    super(detail);
    this.status = status;
  }
}

export function loadConn() {
  try {
    const c = JSON.parse(localStorage.getItem(KEY) || '{}');
    return { base: c.base || DEFAULT_BASE, token: c.token || '' };
  } catch (e) {
    return { base: DEFAULT_BASE, token: '' };
  }
}

let conn = loadConn();
export const getConn = () => conn;
// No token means the public read-only demo: nearby records remain public;
// the private collection is not requested and nothing is saved or sent to the coach.
export const isDemo = () => !conn.token;

export function saveConn(next) {
  const base = (next.base || DEFAULT_BASE).replace(/\/+$/, '');
  let token = cleanToken(next.token);
  // A token belongs to the server that issued it. Never carry it to a different address.
  if (base !== conn.base && token === conn.token) token = '';
  conn = { base, token };
  try { localStorage.setItem(KEY, JSON.stringify(conn)); } catch (e) { /* see store.js */ }
}

// ?api= may only point at the server this build was configured for, or at a local one for development.
export function isAllowedBase(value) {
  let u;
  try { u = new URL(value); } catch (e) { return false; }
  if (u.protocol !== 'http:' && u.protocol !== 'https:') return false;
  if (u.hostname === 'localhost' || u.hostname === '127.0.0.1' || u.hostname === '[::1]') return true;
  try { return u.origin === new URL(DEFAULT_BASE).origin; } catch (e) { return false; }
}

// Reads ?api=, ?token= and #token= from the link, removes them from the address bar, and
// returns the token to confirm (or ''). A token from a link is never saved here: the caller
// shows who it signs in as and saves only if the person agrees.
export function takeLinkParams(loc = location, hist = history) {
  const q = new URLSearchParams(loc.search);
  const f = new URLSearchParams((loc.hash || '').replace(/^#/, ''));
  if (!q.has('api') && !q.has('token') && !f.has('token')) return { token: '' };
  const wanted = q.get('api');
  if (wanted && isAllowedBase(wanted)) saveConn({ base: wanted, token: conn.token });
  const token = cleanToken(f.get('token') || q.get('token') || '');
  const hash = f.has('token') ? '' : loc.hash;
  hist.replaceState(null, '', loc.pathname + hash);
  return { token };
}

export function forgetToken() {
  saveConn({ base: conn.base, token: '' });
}

// `fishbot token` prints "Bearer abc..."; people paste either form.
export function cleanToken(t) {
  return (t || '').trim().replace(/^Bearer\s+/i, '');
}

const authListeners = new Set();
export const onAuthNeeded = (fn) => authListeners.add(fn);

async function request(path, { method = 'GET', body, form, signal, token, base, blob = false, keepalive = false } = {}) {
  const useBase = base || conn.base;
  const useToken = token !== undefined ? token : conn.token;
  const headers = {};
  if (useToken) headers.Authorization = `Bearer ${useToken}`;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res;
  try {
    res = await fetch(useBase + path, {
      method, headers, signal, keepalive, body: form || (body !== undefined ? JSON.stringify(body) : undefined),
    });
  } catch (e) {
    if (e.name === 'AbortError') throw e;
    throw new ApiError(0, `Can't reach the API at ${useBase}. Is it running? (make serve)`);
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const j = await res.json();
      detail = typeof j.detail === 'string' ? j.detail : (j.detail && j.detail.message) || JSON.stringify(j.detail || j);
    } catch (e) { /* not JSON */ }
    // A sign-in attempt passes its own token and handles its own 401.
    if (res.status === 401 && token === undefined && useToken === conn.token && useBase === conn.base) {
      forgetToken();
      authListeners.forEach((fn) => fn(detail));
    }
    throw new ApiError(res.status, detail);
  }
  return blob ? res.blob() : res.json();
}

export const me = (override) => request('/auth/me', override);

export const sessions = () => request('/sessions');
export const pinLabels = () => request('/pins/labels');
export const rateSession = (id, rating) =>
  request(`/sessions/${encodeURIComponent(id)}`, { method: 'PATCH', body: { rating } });

export const onboardingQuestions = (base) => request('/onboarding/questions', { base, token: '' });

// An account is made from an invite code, a username and an answer to every onboarding question.
export const signup = (base, code, username, answers, presentedOrder) =>
  request('/auth/signup', { method: 'POST', base, token: '', body: { code, username, answers, presented_order: presentedOrder } });

// Search for a place by name (public, rate-limited): the starting-area question's way in for
// someone who cannot or will not share a location. `base` is given before there is a connection.
export const searchPlaces = (text, base) =>
  request(`/places/search?q=${encodeURIComponent(text)}`, { base, token: '' });

export const attributions = () => request('/attributions');

export const mapLabels = () => request('/map/spots/labels');

// Beta (server flag FISHDEX_SPECIES_AT): which fish are on record on the water at a tapped point.
export const speciesAt = (lat, lng) =>
  request(`/map/species-at?${new URLSearchParams({ lat, lng })}`);

export function mapSections({ bbox, tier = 2, signal } = {}) {
  const q = new URLSearchParams({ tier });
  if (bbox) q.set('bbox', bbox.join(','));
  return request(`/map/sections?${q}`, { signal });
}

export const mapSection = (id, tier = 3) =>
  request(`/map/sections/${encodeURIComponent(id)}?tier=${tier}`);

export function mapSpots({ bbox, tier = 2, kinds, newToMe = false, signal } = {}) {
  const q = new URLSearchParams({ tier });
  if (bbox) q.set('bbox', bbox.join(','));
  if (kinds && kinds.length) q.set('kind', kinds.join(','));
  if (newToMe) q.set('new_to_me', 'true');
  return request(`/map/spots?${q}`, { signal });
}

export const mapSpot = (id) => request(`/map/spots/${encodeURIComponent(id)}`);

export const chat = (message, history, sessionId) =>
  request('/chat', {
    method: 'POST',
    body: { message, conversation_history: history, session_id: sessionId },
  });

export const sendFeedback = (text, page, requestId = null) =>
  request('/feedback', { method: 'POST', body: { text, page, request_id: requestId } });

export const logout = () => request('/auth/logout', { method: 'POST' });
export const profile = () => request('/profile');
export const setDeclaredStyle = (key, value) => request(`/profile/declared/${encodeURIComponent(key)}`, {
  method: 'PUT', body: { value, override: true },
});
// The signup questions, answered again from Account. The save takes every answer (Not sure counts).
export const questionnaire = () => request('/profile/questionnaire');
export const saveQuestionnaire = (answers, presentedOrder) =>
  request('/profile/questionnaire', { method: 'PUT', body: { answers, presented_order: presentedOrder } });
export const clearDeclaredStyle = (key) => request(`/profile/declared/${encodeURIComponent(key)}`, { method: 'DELETE' });
// Collection and owner-only catch images. Tokens stay in headers, never image URLs.
export const fishdex = () => request('/fishdex');

export function photo(path) {
  if (!/^\/photos\/[A-Za-z0-9_.-]+$/.test(path)) throw new Error('Invalid catch photo path.');
  return request(path, { blob: true });
}

export function speciesImage(path) {
  if (!/^\/static\/species\/[A-Za-z0-9_.-]+$/.test(path)) return null;
  return conn.base + path;
}

export const logTrip = (trip) => request('/log-trip', { method: 'POST', body: trip });

// With a photo the same fields travel as a multipart form; the browser sets the boundary.
export async function logTripPhoto(trip, photo) {
  const form = new FormData();
  for (const [k, v] of Object.entries(trip)) form.append(k, String(v));
  form.append('photo', photo, photo.name || 'photo.jpg');
  return request('/log-trip/photo', { method: 'POST', form });
}

// ── Personal map (pins). All of these need a token; the demo has no pins. ──
export const myPins = (signal) => request('/pins', { signal });
export const pinDetail = (id) => request(`/pins/${id}`);
export const createPin = (body) => request('/pins', { method: 'POST', body });
export const pinConditions = (id) => request(`/pins/${id}/conditions`);
export const pinMatch = (id) => request(`/pins/${id}/match`);
export const linkStop = (pinId, stopId) =>
  request(`/pins/${pinId}/links`, { method: 'POST', body: { stop_id: stopId } });
export const unlinkStop = (pinId, stopId) =>
  request(`/pins/${pinId}/links/${stopId}`, { method: 'DELETE' });

// ── Start a collection from photos the person chose. One photo per request. ──
export const startPhotoImport = ({ useAi, useLocation }) =>
  request('/photo-import/batches', { method: 'POST', body: { agreed: true, use_ai: !!useAi, use_location: !!useLocation } });

export function uploadImportPhoto(batchId, file, signal) {
  const form = new FormData();
  form.append('photo', file, file.name || 'photo.jpg');
  return request(`/photo-import/batches/${encodeURIComponent(batchId)}/photos`, { method: 'POST', form, signal });
}

export const photoImport = (batchId) => request(`/photo-import/batches/${encodeURIComponent(batchId)}`);
export const commitPhotoImport = (batchId, decisions) =>
  request(`/photo-import/batches/${encodeURIComponent(batchId)}/commit`, { method: 'POST', body: { decisions } });
export const cancelPhotoImport = (batchId, { keepalive = false } = {}) =>
  request(`/photo-import/batches/${encodeURIComponent(batchId)}/cancel`, { method: 'POST', keepalive });
