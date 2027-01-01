// Account settings use the same API boundary and text-only DOM helpers as the map.
import * as api from './api.js';
import { h, clear } from './util.js';
import { renderQuestionnaire, describeAnswer, isAnswered } from './onboard.js';
import { renderPhotoImport, OFFER_TEXT } from './photoimport.js';

const DIALS = [
  ['orientation', 'Fishing style', 'Specialist', 'Lifelist'],
  ['size_focus', 'Recording catch sizes', 'Less emphasis', 'More emphasis'],
  ['micro_focus', 'Small-species focus', 'Less emphasis', 'More emphasis'],
  ['signal:explore', 'Explore', 'Familiar water', 'New water'],
];

// What saving the answers did to the declared style values, in plain words.
export function savedMessage(declared) {
  const label = Object.fromEntries(DIALS.map(([key, name]) => [key, name]));
  const named = (status) => Object.entries(declared || {}).filter(([, d]) => d.status === status).map(([k]) => label[k] || k);
  const parts = ['Answers saved.'];
  const set = named('set');
  const cleared = named('cleared');
  const kept = named('kept_override');
  if (set.length) parts.push(`Starting values updated: ${set.join(', ')}.`);
  if (cleared.length) parts.push(`Starting values removed because you are not sure: ${cleared.join(', ')}.`);
  if (kept.length) parts.push(`Your own slider setting is kept for ${kept.join(', ')}. Use “Use logged behaviour” below to let your answer apply.`);
  return parts.join(' ');
}

export function initAccount(root, { connect }) {
  root.classList.add('account');
  let generation = 0;
  let pendingNotice = '';

  async function refresh() {
    const current = ++generation;
    const body = h('div', { class: 'account-body' });
    const notice = h('p', { role: 'status', 'aria-live': 'polite' });
    clear(root).append(h('h2', null, 'Account'), body,
      h('div', { class: 'account-links' },
        h('a', { href: `${api.getConn().base}/privacy`, target: '_blank', rel: 'noopener noreferrer' }, 'Privacy note'),
        h('a', { href: '#/attributions' }, 'Attributions'),
        h('button', { type: 'button', class: 'btn', onclick: () => {
          const event = new CustomEvent('fishdex:feedback', { cancelable: true, detail: { page: 'account' } });
          if (window.dispatchEvent(event)) notice.textContent = 'Feedback is not available yet.';
        } }, 'Send feedback')), notice);
    if (api.isDemo()) {
      body.append(h('p', null, 'Sign in to see your account and fishing style.'),
        h('button', { type: 'button', class: 'btn primary', onclick: () => connect() }, 'Sign in'));
      return;
    }
    const identity = h('div', null, h('p', { role: 'status' }, 'Loading account…'));
    const style = h('div', null, h('p', { role: 'status' }, 'Loading fishing style…'));
    const answers = h('div', null, h('p', { role: 'status' }, 'Loading your answers…'));
    const signout = h('button', { type: 'button', class: 'btn', onclick: async () => {
      signout.disabled = true;
      notice.textContent = 'Signing out…';
      try {
        await api.logout();
        api.forgetToken();
        connect('You have signed out.');
        refresh();
      } catch (e) {
        if (e.status !== 401) notice.textContent = e.message;
      } finally { signout.disabled = false; }
    } }, 'Sign out');
    const past = h('div', null);
    const startImport = () => {
      const flow = renderPhotoImport(api, { onDone: ({ saved }) => { if (saved) pendingNotice = `Saved ${saved} past ${saved === 1 ? 'catch' : 'catches'} to your collection.`; refresh(); } });
      clear(past).append(flow.el);
    };
    past.append(h('p', { class: 'muted small' }, OFFER_TEXT.chooses),
      h('button', { type: 'button', class: 'btn', onclick: startImport }, 'Add past catches from photos'));
    body.append(identity, h('h3', null, 'Your answers'), answers, h('h3', null, 'Past catches'), past,
      h('h3', null, 'Your fishing style'), style, signout);
    if (pendingNotice) { notice.textContent = pendingNotice; pendingNotice = ''; }
    // One failed section must not hide the sign-out button or the other section.
    await Promise.all([
      api.me().then((user) => {
        if (current !== generation || api.isDemo()) return;
        clear(identity).append(h('p', null, 'Username: ', h('b', null, user.username)),
          h('p', null, `${user.usage_today} of ${user.daily_limit} usage units used today`));
      }).catch((e) => failed(identity, e)),
      api.questionnaire().then((data) => {
        if (current !== generation || api.isDemo()) return;
        const unanswered = data.questions.filter((q) => !isAnswered(q, data.answers[q.id]));
        const list = h('ul', { class: 'qsummary' });
        for (const q of data.questions) {
          list.append(h('li', null, h('span', { class: 'qs-title' }, q.title),
            h('span', { class: 'qs-answer' }, describeAnswer(q, data.answers[q.id]) || 'Not answered yet')));
        }
        const edit = () => {
          const flow = renderQuestionnaire(data.questions, {
            initial: data.answers, submitLabel: 'Save answers', exitLabel: 'Cancel',
            searchPlaces: (text) => api.searchPlaces(text),
            onExit: () => refresh(),
            onSubmit: async (a, { presented_order }) => {
              const saved = await api.saveQuestionnaire(a, presented_order);
              pendingNotice = savedMessage(saved.declared);
              await refresh();
            },
          });
          clear(answers).append(flow.el);
        };
        clear(answers).append(
          h('p', { class: 'muted small' }, 'Your answers start your map and the coach off. They fade as your own trips show what you do. Change them any time; “Not sure” is always fine.'),
          list,
          h('button', { type: 'button', class: 'btn', onclick: edit }, unanswered.length ? 'Answer the questions' : 'Review or change your answers'));
      }).catch((e) => failed(answers, e)),
      api.profile().then((profile) => {
        if (current !== generation || api.isDemo()) return;
        clear(style);
        if (!profile) { style.append(h('p', null, 'No fishing style yet.')); return; }
        for (const [key, label, low, high] of DIALS) {
          const reading = key === 'signal:explore' ? profile.signals?.explore : profile[key];
          const declared = reading?.declared;
          const source = h('p', { class: 'muted small' }, declared ? 'Set by you' :
            reading?.inferred?.weight > 0 ? 'INFERENCE — from your logged trips' : 'No preference recorded yet');
          const input = h('input', { type: 'range', min: 0, max: 1, step: 0.01,
            value: declared?.value ?? reading?.value ?? 0.5, 'aria-label': label });
          const value = h('output', null, `${Math.round(Number(input.value) * 100)}%`);
          input.addEventListener('input', () => { value.textContent = `${Math.round(Number(input.value) * 100)}%`; });
          const error = h('p', { role: 'status', 'aria-live': 'polite' });
          const save = h('button', { type: 'button', class: 'btn', onclick: () => change(false) }, 'Save my choice');
          const reset = h('button', { type: 'button', class: 'btn', disabled: !declared, onclick: () => change(true) }, 'Use logged behaviour');
          async function change(remove) {
            save.disabled = reset.disabled = input.disabled = true;
            error.textContent = 'Saving…';
            try {
              if (remove) await api.clearDeclaredStyle(key);
              else await api.setDeclaredStyle(key, Number(input.value));
              await refresh();
            } catch (e) {
              error.textContent = e.message;
              save.disabled = input.disabled = false;
              reset.disabled = !declared;
            }
          }
          style.append(h('fieldset', null, h('legend', null, label), source,
            h('div', { class: 'account-scale' }, h('span', null, low), h('span', null, high)),
            input, value, h('div', { class: 'account-actions' }, save, reset), error));
        }
      }).catch((e) => failed(style, e)),
    ]);
    function failed(section, e) {
      if (current !== generation || api.isDemo() || e.status === 401) return;
      clear(section).append(h('p', { role: 'alert' }, e.message),
        h('button', { type: 'button', class: 'btn', onclick: refresh }, 'Try again'));
    }
  }
  window.addEventListener('fishdex:screen', (e) => { if (e.detail === 'account') refresh(); });
  api.onAuthNeeded(() => refresh());
  return { refresh };
}
