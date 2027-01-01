// The collection: confirmed catches fill silhouettes; nearby records stay live.

import * as api from './api.js';
import * as store from './store.js';
import { h, clear } from './util.js';

export function initDex(root, { goto }) {
  const strip = h('section', { class: 'guide-strip', 'aria-live': 'polite' });
  const collection = h('div', { class: 'dex-collection', 'aria-live': 'polite' });
  root.append(strip, collection);
  let generation = 0;
  let objectUrls = [];
  function releasePhotos() {
    objectUrls.forEach((url) => URL.revokeObjectURL(url));
    objectUrls = [];
  }
  window.addEventListener('pagehide', releasePhotos);

  async function loadCollection() {
    const current = ++generation;
    releasePhotos();
    clear(collection);
    if (api.isDemo()) {
      collection.append(h('h2', null, 'Your Dex'),
        h('p', { class: 'muted' }, 'Sign in to see your collection. Each species you log fills a silhouette.'));
      return;
    }
    collection.append(h('p', { role: 'status' }, 'Loading your Dex…'));
    let data;
    try { data = await api.fishdex(); }
    catch (e) {
      if (current !== generation) return;
      clear(collection).append(h('p', { role: 'alert' }, e.message),
        h('button', { type: 'button', class: 'btn', onclick: loadCollection }, 'Retry collection'));
      return;
    }
    if (current !== generation) return;
    const caught = new Map(data.caughtSpecies.map((s) => [s.id, s]));
    const species = new Map(data.regionSpeciesPool.map((s) => [s.id, s]));
    caught.forEach((s, id) => species.set(id, s));
    clear(collection).append(h('h2', null, 'Your Dex'),
      h('p', { class: 'muted' }, `${caught.size} species caught · ${species.size} in your collection`),
      h('p', { class: 'small muted' }, 'Silhouettes are species you have not caught yet. Log a confirmed catch to fill one in.'));
    if (!caught.size) collection.append(h('p', null, 'No species caught yet. Your first confirmed catch starts your collection.'));
    if (!species.size) {
      collection.append(h('p', { class: 'muted' }, 'No species are available in your regional pool yet.'));
      return;
    }
    const families = new Map();
    for (const s of species.values()) {
      const key = s.family || 'Unclassified';
      if (!families.has(key)) families.set(key, []);
      families.get(key).push(s);
    }
    for (const [family, members] of [...families].sort(([a], [b]) => a.localeCompare(b))) {
      const list = h('ul', { class: 'dex-grid' });
      const totalCaught = members.filter((s) => caught.has(s.id)).length;
      collection.append(h('section', { class: 'dex-family' },
        h('h3', null, `${members[0].familyCommonName || family} (${family}) · ${totalCaught}/${members.length}`), list));
      for (const s of members.sort((a, b) => a.commonName.localeCompare(b.commonName))) {
        const isCaught = caught.has(s.id);
        const silhouette = api.speciesImage('/static/species/silhouette.svg');
        const art = isCaught && s.image?.status === 'approved'
          ? api.speciesImage(s.image.thumbUrl || s.image.url) : null;
        const img = h('img', { src: art || silhouette, alt: isCaught ? s.commonName : `${s.commonName} — not caught yet`,
          loading: 'lazy', width: 240, height: 150 });
        const credit = h('p', { class: 'small muted' }, art
          ? [s.image.creator, s.image.licence].filter(Boolean).join(' · ') : 'Silhouette');
        img.addEventListener('error', () => {
          const src = img.getAttribute('src');
          if (src === silhouette) return;
          const fallback = src.startsWith('blob:') && art ? art : silhouette;
          img.setAttribute('src', fallback);
          credit.textContent = fallback === art
            ? [s.image.creator, s.image.licence].filter(Boolean).join(' · ') : 'Silhouette';
        });
        list.append(h('li', { class: `dex-card ${isCaught ? 'caught' : 'uncaught'}` }, img,
          h('h4', null, s.commonName), h('p', { class: 'sci small' }, s.scientificName || ''),
          h('p', { class: 'small' }, isCaught ? `Caught · ${s.count} logged catches` : 'Not caught yet'),
          // Imported photos are history: say so, and never call one a first-ever catch.
          isCaught && s.firstPhotographedInImport && h('p', { class: 'small' },
            `First photographed in your imported records${s.firstImportedDate ? ` · ${s.firstImportedDate}` : ''}`),
          isCaught && !s.firstPhotographedInImport && s.importedCount > 0 && h('p', { class: 'small muted' },
            `${s.importedCount} from imported photos`),
          isCaught && h('p', { class: 'small' }, s.personalBestLength != null
            ? `Personal best: ${Number((s.personalBestLength * 2.54).toFixed(1))} cm`
            : 'Personal best: no length recorded'), credit));
        if (isCaught && s.representativePhotoUrl) {
          // Owner-only routes need a bearer header; an <img> URL cannot supply it.
          (async () => {
            try {
              const blob = await api.photo(s.representativePhotoUrl);
              if (current !== generation) return;
              const url = URL.createObjectURL(blob);
              objectUrls.push(url);
              img.setAttribute('src', url);
              credit.textContent = 'Your catch photo';
            } catch (e) {
              if (current === generation) credit.append(h('span', null, ' · Catch photo unavailable'));
            }
          })();
        }
      }
    }
  }

  let drawnFor = null;
  let stripGeneration = 0;

  async function draw() {
    const place = store.get().place;
    const key = place ? `${place.kind}:${place.id}` : null;
    if (key === drawnFor && strip.dataset.ready) return;
    const current = ++stripGeneration;
    drawnFor = key;
    strip.dataset.ready = '1';
    clear(strip);
    if (!place) {
      strip.append(h('div', null, h('p', { class: 'kicker' }, 'Near you'),
        h('p', { class: 'muted' }, 'Pick a spot on the map and the species on record around it show here.')),
        h('button', { class: 'btn', type: 'button', onclick: () => goto('map') }, 'Open the map'));
      return;
    }
    strip.append(h('div', null, h('p', { class: 'kicker' }, 'Near'), h('h3', null, place.name),
      h('p', { class: 'muted small' }, 'Loading species on record…')));
    if (place.kind !== 'spot') {
      clear(strip).append(h('div', null, h('p', { class: 'kicker' }, 'Near'), h('h3', null, place.name),
        h('p', { class: 'muted' }, 'Species records are looked up per spot. Pick a spot on this water to see them.')),
        h('button', { class: 'btn', type: 'button', onclick: () => goto('map') }, 'Pick a spot'));
      return;
    }
    let d;
    try {
      d = await api.mapSpot(place.id);
    } catch (e) {
      if (current === stripGeneration) clear(strip).append(h('p', { role: 'alert' }, e.message),
        h('button', { class: 'btn', type: 'button', onclick: () => { strip.dataset.ready = ''; draw(); } }, 'Retry nearby species'));
      return;
    }
    if (current !== stripGeneration) return;
    const mf = d.card.might_find;
    clear(strip).append(
      h('div', { class: 'strip-main' },
        h('p', { class: 'kicker' }, 'Species on record near'), h('h3', null, place.name),
        mf.species.length
          ? h('div', { class: 'chips wrap' }, mf.species.map((s) => h('span', { class: 'chip static', title: `${s.cite}` },
            s.name, h('span', { class: 'tag' }, s.evidence))))
          : h('p', { class: 'muted' }, mf.empty_text || 'No species on record here.'),
        h('p', { class: 'caveat' }, mf.caveat)),
      h('div', { class: 'actions' },
        h('button', { class: 'btn primary', type: 'button', onclick: () => goto('coach') }, 'Ask the coach'),
        h('button', { class: 'btn', type: 'button', onclick: () => goto('map') }, 'Show on map')));
  }

  store.subscribe(() => draw());
  window.addEventListener('fishdex:screen', (e) => { if (e.detail === 'dex') { strip.dataset.ready = ''; draw(); loadCollection(); } });
  draw();
  loadCollection();
}
