// Pure helpers for the Log screen: no DOM, no network, so node can test them.

// The picker's pool: every species the angler has caught plus the regional pool, one row per
// species, caught ones first. `GET /fishdex` returns both lists.
export function speciesPool(fishdex) {
  const seen = new Map();
  const add = (s, caught) => {
    const name = (s.commonName || '').trim();
    if (!name) return;
    const key = name.toLowerCase();
    if (!seen.has(key)) seen.set(key, { name, scientific: s.scientificName || '', caught });
  };
  for (const s of (fishdex && fishdex.caughtSpecies) || []) add(s, true);
  for (const s of (fishdex && fishdex.regionSpeciesPool) || []) add(s, false);
  return [...seen.values()].sort((a, b) => (b.caught - a.caught) || a.name.localeCompare(b.name));
}

// Search by common name. Names that start with the query come first; an empty query shows nothing
// (the pool is hundreds of species, a list with no query is noise).
export function searchSpecies(pool, query, limit = 8) {
  const q = (query || '').trim().toLowerCase();
  if (!q) return [];
  const starts = [], within = [];
  for (const s of pool) {
    const n = s.name.toLowerCase();
    if (n.startsWith(q)) starts.push(s);
    else if (n.includes(q)) within.push(s);
  }
  return [...starts, ...within].slice(0, limit);
}

// The server reads a sentence and takes the structured part from catches_json. The place name is left
// out of the sentence on purpose: the server would try to look it up and could put the stop somewhere
// other than the coordinates the angler chose. Those travel as photo_lat / photo_lng.
export function tripText({ catches, notes }) {
  const parts = [];
  if (!catches.length) {
    parts.push('Went fishing and caught no fish (a blank trip).');
  } else {
    const bits = catches.map((c) => {
      const size = c.sizeCm != null ? ` (biggest ${c.sizeCm} cm)` : '';
      return `${c.count} ${c.species}${size}`;
    });
    parts.push(`Went fishing and caught ${bits.join(', ')}.`);
  }
  const n = (notes || '').trim();
  if (n) parts.push(n);
  return parts.join(' ');
}

// Returns the fields POST /log-trip (or /log-trip/photo) takes.
export function buildTrip({ place, catches, notes, startedAt, endedAt }) {
  const trip = {
    text: tripText({ catches, notes }),
    catches_json: JSON.stringify(catches.map((c) => {
      const e = { species: c.species, count: c.count, source: 'detailed' };
      if (c.sizeCm != null) e.biggest_size_cm = c.sizeCm;
      return e;
    })),
  };
  if (place && Number.isFinite(place.lat) && Number.isFinite(place.lng)) {
    trip.photo_lat = place.lat;
    trip.photo_lng = place.lng;
  }
  if (startedAt) trip.started_at = startedAt;
  if (endedAt) trip.ended_at = endedAt;
  return trip;
}

// A size box holds text. Empty means "not measured"; anything that is not a positive number is an error
// the screen shows, never a silent zero.
export function parseSize(raw) {
  const s = String(raw == null ? '' : raw).trim();
  if (!s) return { value: null };
  const n = Number(s);
  if (!Number.isFinite(n) || n <= 0 || n > 400) return { error: 'Size is in centimetres, like 32.' };
  return { value: Math.round(n * 10) / 10 };
}

export function formatElapsed(ms) {
  const total = Math.max(0, Math.floor(ms / 1000));
  const p = (n) => String(n).padStart(2, '0');
  return `${Math.floor(total / 3600)}:${p(Math.floor(total / 60) % 60)}:${p(total % 60)}`;
}
