// Start a collection from photos the person chooses. Offered once, after signup and the
// questionnaire, and again from Account. It never blocks anything: "Later" is one click and
// every failure ends in a way out. A web page cannot browse a camera roll, so the person
// picks the photos; nothing here promises more than that.
//
// The suggestions are only suggestions. Nothing is saved until the person has said, photo by
// photo, "this was my catch", and pressed the save button. Cancelling or closing saves nothing.

import { h, clear, fill } from './util.js';

export const PHOTO_LIMIT = 20;

export const OFFER_TEXT = {
  heading: 'Start your collection with past catches?',
  intro: 'Choose fishing photos from your phone and FishDex will suggest which show a fish and which species. You check each one before anything is saved. It is optional, and you can do it later from Account.',
  chooses: 'You choose the photos yourself. FishDex does not look through your camera roll.',
  sends: 'The photos you choose are sent to the FishDex server. If you want species suggestions, they are also sent to an AI service, which can see whatever is in the picture.',
  limit: `Up to ${PHOTO_LIMIT} photos at a time. You can do more later.`,
  saved: 'Saved catches are history. They start your collection, but they do not count as today’s fishing and they do not change your fishing style.',
};

const CONFIDENCE = { high: 'likely', medium: 'possible', low: 'unsure' };

// The browser's own file picker; the person chooses, the page receives only those files.
export function pickPhotos() {
  return new Promise((resolve) => {
    const input = document.createElement('input');
    input.setAttribute('type', 'file');
    input.setAttribute('accept', 'image/*');
    input.setAttribute('multiple', '');
    input.addEventListener('change', () => resolve([...(input.files || [])]));
    input.addEventListener('cancel', () => resolve([]));
    input.click();
  });
}

const speciesLabel = (c) => `${c.species} — suggested, ${CONFIDENCE[c.confidence] || 'unsure'}`;

// api: { startPhotoImport, uploadImportPhoto, commitPhotoImport, cancelPhotoImport, photo }
// onDone({ saved }) is called when the person leaves, whatever happened.
export function renderPhotoImport(api, { onDone, pickFiles = pickPhotos } = {}) {
  const el = h('div', { class: 'photo-import' });
  const finish = (saved = 0) => { if (onDone) onDone({ saved }); };
  let batch = null;
  let batchSpecies = [];
  let controller = null;
  let cancelled = false;
  let open = false;
  const urls = [];

  function message(title, body, actions) {
    clear(el).append(h('h3', { class: 'qprompt', tabindex: -1 }, title), h('p', { class: 'muted' }, body), h('div', { class: 'qnav' }, ...actions));
  }
  const leave = (label = 'Continue', saved = 0) => h('button', { type: 'button', class: 'btn primary', onclick: () => finish(saved) }, label);

  function offer() {
    let useAi = null;
    const location = h('input', { type: 'checkbox', name: 'import-location' });
    const radio = (value, label) => {
      const input = h('input', { type: 'radio', name: 'import-mode', value });
      input.addEventListener('change', () => { useAi = value === 'ai'; choose.disabled = false; });
      return h('label', { class: 'q-opt' }, input, h('span', null, label));
    };
    const error = h('p', { class: 'form-err', role: 'alert' });
    const choose = h('button', { type: 'button', class: 'btn primary' }, 'Choose photos');
    choose.disabled = true;
    choose.addEventListener('click', async () => {
      if (useAi === null) return;
      error.textContent = '';
      let files;
      try { files = await pickFiles(); } catch (e) { files = []; }
      if (!files.length) return;
      run(files, { useAi, useLocation: !!location.checked });
    });
    clear(el).append(
      h('h3', { class: 'qprompt', tabindex: -1 }, OFFER_TEXT.heading),
      h('p', null, OFFER_TEXT.intro),
      h('p', { class: 'muted' }, OFFER_TEXT.chooses),
      h('p', { class: 'muted' }, OFFER_TEXT.sends),
      h('div', { class: 'q-opts', role: 'radiogroup', 'aria-label': 'How should FishDex handle your photos?' },
        radio('ai', 'Suggest species for me (photos go to the server and an AI service)'),
        radio('manual', 'I will name the species myself (photos go to the server only)')),
      h('label', { class: 'q-opt' }, location, h('span', null, 'Also read where each photo was taken, when the photo has it. Off unless you turn it on.')),
      h('p', { class: 'muted small' }, OFFER_TEXT.limit), error,
      h('div', { class: 'qnav' }, h('button', { type: 'button', class: 'btn', onclick: () => finish(0) }, 'Later'), choose));
  }

  async function run(files, opts) {
    const chosen = files.slice(0, PHOTO_LIMIT);
    const status = h('p', { role: 'status', 'aria-live': 'polite' }, 'Getting ready…');
    const stop = h('button', { type: 'button', class: 'btn' }, 'Cancel');
    stop.addEventListener('click', () => cancel());
    fill(el, h('h3', { class: 'qprompt', tabindex: -1 }, 'Adding your photos'),
      files.length > PHOTO_LIMIT ? h('p', { class: 'muted' }, `Using the first ${PHOTO_LIMIT} of ${files.length}. You can do the rest later.`) : null,
      status, h('div', { class: 'qnav' }, stop));
    controller = typeof AbortController === 'function' ? new AbortController() : null;
    const items = [];
    let failed = 0;
    try {
      batch = (await api.startPhotoImport(opts)).batch_id;
      open = true;
      for (let i = 0; i < chosen.length && !cancelled; i += 1) {
        status.textContent = `Adding photo ${i + 1} of ${chosen.length}…`;
        try {
          items.push(await api.uploadImportPhoto(batch, chosen[i], controller && controller.signal));
        } catch (e) {
          if (cancelled) break;
          failed += 1; // one photo that cannot be read does not stop the others
        }
      }
    } catch (e) {
      if (!cancelled) { message('Photos could not be added', `${e.message} You can try again later from Account.`, [leave('Continue')]); return; }
    }
    if (cancelled) return;
    if (!items.length) { message('No photos were added', failed ? 'None of those photos could be read. You can try again later from Account.' : 'Nothing was chosen.', [leave('Continue')]); return; }
    // The server's view of the batch is the truth: it carries the species list for the
    // picker and is what a reload would show. If it cannot be read, the uploads' own
    // answers still work and the picker offers suggestions and "Keep unidentified".
    let shown = items;
    try {
      const data = await api.photoImport(batch);
      shown = data.items;
      batchSpecies = data.species_options || [];
    } catch (e) { /* use what the uploads returned */ }
    review(shown, { ...opts, failed });
  }

  // Leaving by any route (Escape, Close, a closing tab) asks the server to remove this
  // batch's copies. It is best effort: if the browser cannot send it, the copies stay on the
  // server until the operator removes them.
  function abandon() {
    if (!open) return;
    open = false;
    cancelled = true;
    if (controller) controller.abort();
    if (batch == null) return;
    try { Promise.resolve(api.cancelPhotoImport(batch, { keepalive: true })).catch(() => {}); } catch (e) { /* best effort */ }
  }
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') window.addEventListener('pagehide', abandon);

  async function cancel() {
    cancelled = true;
    if (controller) controller.abort();
    try { if (batch != null) await api.cancelPhotoImport(batch); } catch (e) { /* the server keeps nothing saved; a copy it could not remove stays until the operator removes it */ }
    open = false;
    message('Nothing was saved', 'The photos you chose were removed from FishDex.', [leave()]);
  }

  function thumb(item) {
    const img = h('img', { class: 'import-thumb', alt: 'A photo you chose', width: 120, height: 90 });
    if (item.photo_url && api.photo) {
      Promise.resolve().then(() => api.photo(item.photo_url)).then((blob) => {
        const url = URL.createObjectURL(blob);
        urls.push(url);
        img.setAttribute('src', url);
      }).catch(() => {});
    }
    return img;
  }

  function review(items, opts) {
    const duplicates = items.filter((i) => i.state === 'duplicate');
    const cards = items.filter((i) => i.state === 'review').map((item) => card(item, opts));
    const hidden = cards.filter((c) => c.item.suggestion_state === 'no_fish');
    let showAll = false;
    const list = h('div', { class: 'import-list' });
    const showButton = h('button', { type: 'button', class: 'btn' }, 'Show all selected photos');
    const error = h('p', { class: 'form-err', role: 'alert' });
    const save = h('button', { type: 'button', class: 'btn primary' }, 'Save 0 catches');
    const drawList = () => {
      clear(list).append(...cards.filter((c) => showAll || c.item.suggestion_state !== 'no_fish').map((c) => c.el));
      showButton.hidden = showAll || !hidden.length;
      showButton.textContent = `Show all selected photos (${hidden.length} that do not look like fish)`;
    };
    const sync = () => {
      const n = cards.filter((c) => c.mine()).length;
      save.textContent = `Save ${n} ${n === 1 ? 'catch' : 'catches'}`;
      save.disabled = n === 0;
    };
    cards.forEach((c) => c.onChange(sync));
    showButton.addEventListener('click', () => { showAll = true; drawList(); });
    save.addEventListener('click', async () => {
      if (!cards.some((c) => c.mine())) return; // disabled in a browser; the handler refuses too
      const decisions = cards.map((c) => c.decision());
      save.disabled = true; error.textContent = '';
      try {
        const r = await api.commitPhotoImport(batch, decisions);
        open = false;
        done(r);
      } catch (e) { error.textContent = e.message; sync(); }
    });
    const notes = [];
    if (duplicates.length) notes.push(`${duplicates.length} ${duplicates.length === 1 ? 'photo was' : 'photos were'} already added and skipped.`);
    if (opts.failed) notes.push(`${opts.failed} ${opts.failed === 1 ? 'photo' : 'photos'} could not be read.`);
    fill(el,
      h('h3', { class: 'qprompt', tabindex: -1 }, 'Was each one your catch?'),
      h('p', { class: 'muted' }, 'Say yes only for fish you caught. Check or correct the species. Nothing is saved until you press Save. A photo you do not answer is not kept. Cancelling or closing this window removes the photos you chose.'),
      notes.length ? h('p', { class: 'muted small' }, notes.join(' ')) : null,
      list, showButton, error,
      h('div', { class: 'qnav' }, h('button', { type: 'button', class: 'btn', onclick: () => cancel() }, 'Cancel import'), save));
    drawList(); sync();
  }

  function card(item, opts) {
    const options = (batchSpecies || []);
    const mineYes = h('input', { type: 'radio', name: `mine-${item.id}`, value: 'yes' });
    const mineNo = h('input', { type: 'radio', name: `mine-${item.id}`, value: 'no' });
    const species = h('select', { 'aria-label': 'Species' });
    const suggested = item.candidates || [];
    for (const c of suggested) species.append(h('option', { value: c.species }, speciesLabel(c)));
    for (const name of options) if (!suggested.some((c) => c.species === name)) species.append(h('option', { value: name }, name));
    species.append(h('option', { value: '' }, 'Keep unidentified'));
    species.value = suggested.length ? suggested[0].species : '';
    const date = h('input', { type: 'text', 'aria-label': 'When (year, month or day)', placeholder: 'e.g. 2019-06-14, 2019-06 or 2019', maxlength: 10 });
    date.value = item.taken_date || '';
    const where = item.has_location ? h('input', { type: 'checkbox', name: `loc-${item.id}` }) : null;
    const detail = h('div', { class: 'import-detail' },
      h('label', null, 'Species', species),
      h('label', null, 'When (leave blank if you do not know)', date),
      where && h('label', { class: 'q-opt' }, where, h('span', null, 'Keep where this was taken (private to you)')));
    detail.hidden = true;
    const listeners = [];
    const changed = () => { detail.hidden = !mineYes.checked; listeners.forEach((f) => f()); };
    mineYes.addEventListener('change', changed);
    mineNo.addEventListener('change', changed);
    const note = item.suggestion_state === 'unavailable' ? item.note
      : item.suggestion_state === 'no_fish' ? 'This does not look like a fish.'
        : item.suggestion_state === 'unclear' ? 'No species could be suggested for this one.' : null;
    const node = h('div', { class: 'import-card' }, thumb(item),
      h('div', null,
        h('fieldset', null, h('legend', null, 'Was this your catch?'),
          h('label', { class: 'q-opt' }, mineYes, h('span', null, 'Yes, I caught this')),
          h('label', { class: 'q-opt' }, mineNo, h('span', null, 'No'))),
        note && h('p', { class: 'muted small' }, note),
        item.handling_note && h('p', { class: 'small' }, item.handling_note),
        detail));
    return {
      item,
      el: node,
      mine: () => !!mineYes.checked,
      onChange: (f) => listeners.push(f),
      decision: () => ({
        item_id: item.id,
        mine: !!mineYes.checked,
        species: species.value || null,
        date: date.value.trim() || null,
        keep_location: !!(where && where.checked),
      }),
    };
  }

  function done(r) {
    urls.forEach((u) => { try { URL.revokeObjectURL(u); } catch (e) { /* not a browser */ } });
    const named = r.species && r.species.length ? ` Species added: ${r.species.join(', ')}.` : '';
    const blank = r.unidentified ? ` ${r.unidentified} kept unidentified.` : '';
    message(r.saved ? `Saved ${r.saved} ${r.saved === 1 ? 'catch' : 'catches'}` : 'Nothing was saved',
      r.saved ? `${named}${blank} In your Dex, a species first seen here reads “first photographed in your imported records”. ${OFFER_TEXT.saved}` : 'You did not say any of them was your catch.',
      [leave('Continue', r.saved)]);
  }

  offer();
  return { el, abandon };
}
