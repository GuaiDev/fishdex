import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';

// Small DOM double with fragment and textContent semantics used by the renderer.
class El {
  constructor(tag, nodeType = 1) { this.tagName = tag; this.nodeType = nodeType; this.children = []; }
  setAttribute() {}
  append(...kids) {
    for (const kid of kids) {
      if (kid.nodeType === 11) this.children.push(...kid.children);
      else this.children.push(kid.nodeType ? kid : { nodeType: 3, textContent: String(kid) });
    }
  }
  get textContent() { return this.children.map(k => k.textContent).join(''); }
  all(pred) { return [...(pred(this) ? [this] : []), ...this.children.flatMap(k => k.all ? k.all(pred) : [])]; }
}
globalThis.document = {
  createElement: tag => new El(tag),
  createTextNode: textContent => ({ nodeType: 3, textContent }),
  createDocumentFragment: () => new El('#fragment', 11),
};
const { renderMarkdown } = await import('../../app/js/util.js');

const server = JSON.parse(execFileSync('uv', ['run', 'python', 'tests/js/render_server_text.py'], { encoding: 'utf8' }));

test('real server output keeps every character and styles only the unverified markers', () => {
  const text = [server.records, server.empty_reasons, ...server.none_reasons].join('\n');
  const rendered = renderMarkdown(text);
  const bare = text.split('\n').map(l => l.replace(/^(#{1,4}|[-*])\s+/, '')).join('');
  assert.equal(rendered.textContent, bare);
  assert.deepEqual(rendered.all(el => el.className?.startsWith('provenance ')).map(el => [el.className, el.textContent]), [
    ['provenance web', '(web, unverified)'],
    ['provenance inference', '(reasoning, no source)'],
  ]);
});

test('every empty reason the server can emit survives as its own sentence', () => {
  assert.ok(server.none_reasons.length >= 9);
  assert.equal(new Set(server.none_reasons).size, server.none_reasons.length);
  for (const sentence of server.none_reasons) {
    assert.equal(renderMarkdown(`- x: ${sentence}`).textContent, `x: ${sentence}`);
  }
});

test('ordinary words and inline code stay plain; server HTML stays inert text', () => {
  const text = 'RECORDS WEB WEB_SEARCH RECORD INFERENCE `(web, unverified)` <img src=x onerror=alert(1)> & text';
  const rendered = renderMarkdown(text);
  assert.equal(rendered.textContent, text.replaceAll('`', ''));
  assert.equal(rendered.all(el => el.className?.startsWith('provenance ')).length, 0);
  assert.equal(rendered.all(el => el.tagName === 'img').length, 0);
  assert.equal(rendered.all(el => el.tagName === 'code')[0].textContent, '(web, unverified)');
});
