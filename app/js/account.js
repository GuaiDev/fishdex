// Account settings use the same API boundary and text-only DOM helpers as the map.
import * as api from './api.js';
import { h, clear } from './util.js';

const DIALS = [
  ['orientation', 'Fishing style', 'Specialist', 'Lifelist'],
  ['size_focus', 'Recording catch sizes', 'Less emphasis', 'More emphasis'],
  ['micro_focus', 'Small-species focus', 'Less emphasis', 'More emphasis'],
  ['signal:explore', 'Explore', 'Familiar water', 'New water'],
];

export function initAccount(root, { connect }) {
  root.classList.add('account');
  let generation = 0;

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
    body.append(identity, h('h3', null, 'Your fishing style'), style, signout);
    // One failed section must not hide the sign-out button or the other section.
    await Promise.all([
      api.me().then((user) => {
        if (current !== generation || api.isDemo()) return;
        clear(identity).append(h('p', null, 'Username: ', h('b', null, user.username)),
          h('p', null, `${user.usage_today} of ${user.daily_limit} usage units used today`));
      }).catch((e) => failed(identity, e)),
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
