import test from 'node:test';
import assert from 'node:assert/strict';

class El {
  constructor(tag) { this.tag = tag; this.kids = []; this.on = {}; this.attrs = {}; this.value = ''; }
  get nodeType() { return 1; }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(k, fn) { this.on[k] = fn; }
  append(...kids) { this.kids.push(...kids); }
  prepend(kid) { this.kids.unshift(kid); }
  replaceChildren(...kids) { this.kids = kids; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  focus() { this.focused = true; }
  all(tag) { return [...(this.tag === tag ? [this] : []), ...this.kids.flatMap(k => k.all ? k.all(tag) : [])]; }
}
const events = {};
globalThis.window = { addEventListener: (type, fn) => { events[type] = fn; } };
globalThis.localStorage = { getItem: () => null, setItem: () => {} };
globalThis.document = {
  body: new El('body'), createElement: t => new El(t), createTextNode: text => ({ nodeType: 3, text }),
};
const api = await import('../../app/js/api.js');
const { initFeedback } = await import('../../app/js/feedback.js');

test('feedback signs in demo users, preserves page and draft on failure, prevents duplicate sends', async () => {
  const header = new El('header');
  let signedIn = false;
  initFeedback(header, { signIn: () => { signedIn = true; } });
  header.kids[0].on.click();
  assert.equal(signedIn, true);
  api.saveConn({ base: 'http://localhost:8000', token: 'test-token' });
  events['fishdex:screen']({ detail: 'coach' });
  header.kids[0].on.click();
  const dialog = document.body.kids[0];
  const form = dialog.all('form')[0];
  const text = form.all('textarea')[0];
  const requestId = form.all('input')[0];
  const [send, close] = form.all('button');
  const status = form.all('p').find(el => el.attrs.role === 'status');
  const submit = () => form.on.submit({ preventDefault() {} });
  await submit();
  assert.match(status.textContent, /enter your feedback/);
  text.value = '<b>Something broke</b>';
  requestId.value = 'request-4';
  events['fishdex:screen']({ detail: 'map' });
  let calls = 0, release, payload;
  globalThis.fetch = async (url, options) => {
    calls++;
    payload = JSON.parse(options.body);
    assert.equal(url, 'http://localhost:8000/feedback');
    assert.equal(options.headers.Authorization, 'Bearer test-token');
    await new Promise(resolve => { release = resolve; });
    return { ok: false, status: 500, json: async () => ({ detail: 'Try again' }) };
  };
  const pending = submit();
  assert.equal(send.disabled, true);
  assert.equal(status.textContent, 'Sending…');
  await submit();
  assert.equal(calls, 1);
  release();
  await pending;
  assert.equal(text.value, '<b>Something broke</b>');
  assert.equal(status.textContent, 'Try again');
  assert.equal(send.disabled, false);
  assert.deepEqual(payload, { text: '<b>Something broke</b>', page: 'coach', request_id: 'request-4' });
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ id: 1 }) });
  await submit();
  assert.equal(send.hidden, true);
  assert.equal(close.textContent, 'Done');
  assert.match(status.textContent, /feedback was sent/);
  globalThis.fetch = () => { throw new Error('Already sent'); };
  await submit();
  assert.match(status.textContent, /feedback was sent/);
  close.on.click();
  assert.equal(dialog.open, false);
});
