// The data-sources page: every source FishDex uses, with its licence and a link.
// Reads GET /attributions; shows a loading line, the list, or the error with a retry.

import * as api from './api.js';
import { h, fill } from './util.js';

// The API serves some links as paths on itself (the image credits page).
const absolute = (url) => (url && url.startsWith('/') ? api.getConn().base + url : url);

export function sourceItem(s) {
  const url = absolute(s.url);
  return h('li', { class: 'source' },
    h('h3', null, url ? h('a', { href: url, target: '_blank', rel: 'noopener noreferrer' }, s.name) : s.name),
    h('p', { class: 'small' }, s.used_for),
    h('p', { class: 'small muted' }, 'Licence: ', s.licence),
    s.credit ? h('p', { class: 'small muted' }, s.credit) : null);
}

export function initAttributions(root) {
  const body = h('div', { class: 'attr-body', 'aria-live': 'polite' });
  root.append(h('div', { class: 'attr-page' },
    h('p', { class: 'kicker' }, 'Data sources'),
    h('h2', null, 'Where the data comes from'),
    h('p', { class: 'muted' }, 'FishDex only shows what these sources publish. Each is listed with its licence.'),
    body));

  let loaded = false;
  async function load() {
    fill(body, h('p', { class: 'muted' }, 'Loading the list of sources…'));
    try {
      const { sources } = await api.attributions();
      loaded = true;
      fill(body, sources.length
        ? h('ul', { class: 'sources' }, sources.map(sourceItem))
        : h('p', { class: 'muted' }, 'No data sources are listed yet.'));
    } catch (e) {
      fill(body, h('p', { class: 'form-err', role: 'alert' }, e.message),
        h('button', { class: 'btn', type: 'button', onclick: load }, 'Try again'));
    }
  }
  window.addEventListener('fishdex:screen', (e) => { if (e.detail === 'attributions' && !loaded) load(); });
}
