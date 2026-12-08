// Run with: node --test tests/js
// An observer credit names the observer as text, links only over https, and is absent without one.
import test from 'node:test';
import assert from 'node:assert/strict';

class El {
  constructor(tag) { this.tag = tag; this.kids = []; this.attrs = {}; }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener() {}
  append(...k) { this.kids.push(...k); }
  get nodeType() { return 1; }
  all(pred, out = []) { if (pred(this)) out.push(this); this.kids.forEach((k) => k.all && k.all(pred, out)); return out; }
}
globalThis.document = { createElement: (t) => new El(t), createTextNode: (s) => ({ nodeType: 3, text: s }) };
globalThis.window = { FISHDEX_CONFIG: { api: 'http://api.test' } };
const { observerCredit } = await import('../../app/js/util.js');

test('no observer: no credit', () => {
  assert.equal(observerCredit({ name: 'Creek Chub' }), null);
});

test('observer with a profile link: named and linked', () => {
  const el = observerCredit({ observer: 'fishy jo', observer_url: 'https://www.inaturalist.org/people/fishy%20jo' });
  const [a] = el.all((e) => e.tag === 'a');
  assert.equal(a.attrs.href, 'https://www.inaturalist.org/people/fishy%20jo');
  assert.equal(a.kids[0].text, 'fishy jo');
});

test('a non-https link is never made into an href', () => {
  const el = observerCredit({ observer: 'x', observer_url: 'javascript:alert(1)' });
  assert.equal(el.all((e) => e.tag === 'a').length, 0);
});
