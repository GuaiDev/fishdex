import test from 'node:test';
import assert from 'node:assert/strict';

class El {
  constructor(tag) { this.tag = tag; this.kids = []; this.attrs = {}; this.on = {}; this.value = ''; this.classList = { add() {} }; }
  setAttribute(k, v) { this.attrs[k] = v; if (k === 'value') this.value = String(v); if (k === 'disabled') this.disabled = true; }
  addEventListener(t, fn) { this.on[t] = fn; }
  append(...k) { this.kids.push(...k); }
  removeChild(k) { this.kids.splice(this.kids.indexOf(k), 1); }
  get firstChild() { return this.kids[0]; }
  get nodeType() { return 1; }
  get textContent() { return this.content ?? this.kids.map((k) => k.textContent ?? k.text ?? k).join(''); }
  set textContent(v) { this.content = v; this.kids = []; }
  all(pred, out = []) { if (pred(this)) out.push(this); this.kids.forEach((k) => k.all && k.all(pred, out)); return out; }
  fire(t) { return this.on[t]?.(); }
}
const storage = new Map();
globalThis.localStorage = { getItem: (k) => storage.get(k), setItem: (k, v) => storage.set(k, v) };
const events = new Map();
globalThis.window = { addEventListener: (t, f) => events.set(t, f), dispatchEvent: () => true };
globalThis.CustomEvent = class { constructor(type, options) { this.type = type; Object.assign(this, options); } };
globalThis.document = { createElement: (t) => new El(t), createTextNode: (s) => ({ nodeType: 3, text: s }) };
const api = await import('../../app/js/api.js');
const { initAccount } = await import('../../app/js/account.js');
const base = 'https://fishdex.example';
const profile = () => ({
  orientation: { value: 0.4, declared: { value: 0.7 } },
  size_focus: { value: 0.2, inferred: { value: 0.2, weight: 3 } },
  micro_focus: { value: 0.5, inferred: { value: 0.5, weight: 0 } },
  signals: { explore: { value: 0.8, declared: { value: 0.8 } } },
});
function setup(handler) {
  api.saveConn({ base, token: 'secret' });
  const calls = [], connections = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ path: url.slice(base.length), ...options });
    const result = handler?.(calls.at(-1));
    const data = result?.data ?? (url.endsWith('/auth/me') ? { username: '<b>Ann</b>', usage_today: 3, daily_limit: 50 } : profile());
    return { ok: !result?.status, status: result?.status ?? 200, json: async () => data };
  };
  const root = new El('section');
  const account = initAccount(root, { connect: (message) => connections.push({ message, token: api.getConn().token }) });
  return { root, account, calls, connections };
}
const button = (root, label) => root.all((e) => e.tag === 'button' && e.textContent === label)[0];

test('shows loading, identity, usage, declared labels, explore and dependency links as text', async () => {
  const { root, account } = setup();
  const pending = account.refresh();
  assert.match(root.textContent, /Loading account/);
  await pending;
  assert.match(root.textContent, /<b>Ann<\/b>/);
  assert.equal(root.all((e) => e.tag === 'b')[0].textContent, '<b>Ann</b>');
  assert.match(root.textContent, /3 of 50 usage units/);
  assert.match(root.textContent, /INFERENCE/);
  const fieldsets = root.all((e) => e.tag === 'fieldset');
  assert.match(fieldsets[3].textContent, /ExploreSet by you/);
  assert.equal(root.all((e) => e.tag === 'input')[3].value, '0.8');
  assert.deepEqual(root.all((e) => e.tag === 'a').map((e) => e.attrs.href), [`${base}/privacy`, '#/attributions']);
});

test('save and clear explore choice use API contract and re-fetch persisted profile', async () => {
  const { root, account, calls } = setup();
  await account.refresh();
  const explore = root.all((e) => e.tag === 'fieldset')[3];
  explore.all((e) => e.tag === 'input')[0].value = '0.3';
  await button(explore, 'Save my choice').fire('click');
  const write = calls.find((c) => c.method === 'PUT');
  assert.equal(write.path, '/profile/declared/signal%3Aexplore');
  assert.deepEqual(JSON.parse(write.body), { value: 0.3, override: true });
  await button(root.all((e) => e.tag === 'fieldset')[3], 'Use logged behaviour').fire('click');
  assert.ok(calls.some((c) => c.method === 'DELETE' && c.path === write.path));
  assert.equal(calls.filter((c) => c.path === '/profile').length, 3);
});

test('sign out posts authenticated logout before clearing persistent token and opening connect', async () => {
  const { root, account, calls, connections } = setup((c) => {
    if (c.path === '/auth/logout') assert.equal(api.getConn().token, 'secret');
  });
  await account.refresh();
  await button(root, 'Sign out').fire('click');
  const logout = calls.find((c) => c.path === '/auth/logout');
  assert.equal(logout.method, 'POST');
  assert.equal(logout.headers.Authorization, 'Bearer secret');
  assert.equal(api.loadConn().token, '');
  assert.equal(connections[0].token, '');
  assert.match(root.textContent, /Sign in to see/);
});

test('revoked token is forgotten before requesting connect; explicit sign-in attempts preserve saved token', async () => {
  setup(() => ({ status: 401, data: { detail: 'Revoked' } }));
  const seen = [];
  api.onAuthNeeded(() => seen.push(api.loadConn().token));
  await assert.rejects(api.me(), { status: 401 });
  assert.deepEqual(seen, ['']);
  api.saveConn({ base, token: 'saved' });
  await assert.rejects(api.me({ token: 'invalid' }), { status: 401 });
  assert.equal(api.getConn().token, 'saved');
  assert.equal(seen.length, 1);
});

test('failed account/profile loads offer retry and preserve sign out; failed logout preserves token', async () => {
  const { root, account, connections } = setup(() => ({ status: 503, data: { detail: 'Unavailable' } }));
  await account.refresh();
  assert.equal(root.all((e) => e.tag === 'button' && e.textContent === 'Try again').length, 2);
  await button(root, 'Sign out').fire('click');
  assert.equal(api.getConn().token, 'secret');
  assert.equal(connections.length, 0);
  assert.match(root.textContent, /Unavailable/);
});

test('demo account does not request private APIs and feedback has an explicit pending state', async () => {
  const { root, account, calls } = setup();
  api.forgetToken();
  await account.refresh();
  assert.equal(calls.length, 0);
  await button(root, 'Send feedback').fire('click');
  assert.match(root.textContent, /Feedback is not available yet/);
});

test('profile with no saved preferences shows empty states and failed saves can be retried', async () => {
  const { root, account } = setup((c) => c.path === '/profile' ? { data: {} } :
    c.method === 'PUT' ? { status: 503, data: { detail: 'Try later' } } : undefined);
  await account.refresh();
  assert.match(root.textContent, /No preference recorded yet/);
  assert.ok(button(root, 'Use logged behaviour').disabled);
  const save = button(root, 'Save my choice');
  await save.fire('click');
  assert.equal(save.disabled, false);
  assert.match(root.textContent, /Try later/);
});
