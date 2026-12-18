import test from 'node:test';
import assert from 'node:assert/strict';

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

test('reply keeps provenance labels, caveats, and distinct empty reasons in headings, lists, and paragraphs', () => {
  const lines = [
    ['### **RECORD**', 'RECORD'],
    ['- [RECORD] Creek chub — survey, 2024.', '[RECORD] Creek chub — survey, 2024.'],
    ['- **WEB** (web, unverified): a community report.', 'WEB (web, unverified): a community report.'],
    ['1. *INFERENCE*: reasoning, no source.', 'INFERENCE: reasoning, no source.'],
    ['(none — nothing recorded within the search radius)', '(none — nothing recorded within the search radius)'],
    ['(none — a web search turned up nothing)', '(none — a web search turned up nothing)'],
    ['(none — this data source does not cover this area)', '(none — this data source does not cover this area)'],
    ['(none — the live conditions lookup could not be reached just now — try again)', '(none — the live conditions lookup could not be reached just now — try again)'],
    ['(none — we hold records here, but this field is not populated in them)', '(none — we hold records here, but this field is not populated in them)'],
    ['(none — no live source exists for this, and no dated sample is on record nearby)', '(none — no live source exists for this, and no dated sample is on record nearby)'],
    ['(none — measured, but unremarkable enough that the number would not change your plan)', '(none — measured, but unremarkable enough that the number would not change your plan)'],
    ['(none — withheld while this species may be listed — not missing, deliberately not shown)', '(none — withheld while this species may be listed — not missing, deliberately not shown)'],
    ['(none — you have not logged a trip here)', '(none — you have not logged a trip here)'],
  ];
  const rendered = renderMarkdown(lines.map(([md]) => md).join('\n'));
  assert.equal(rendered.textContent, lines.map(([, text]) => text).join(''));
  assert.deepEqual(rendered.all(el => el.className?.startsWith('provenance ')).map(el => [el.className, el.textContent]), [
    ['provenance record', 'RECORD'], ['provenance record', 'RECORD'],
    ['provenance web', 'WEB'], ['provenance inference', 'INFERENCE'],
  ]);
});

test('ordinary words and inline code stay plain; server HTML stays inert text', () => {
  const text = 'RECORDS WEB_SEARCH record inference `WEB` <img src=x onerror=alert(1)> & text';
  const rendered = renderMarkdown(text);
  assert.equal(rendered.textContent, text.replaceAll('`', ''));
  assert.equal(rendered.all(el => el.className?.startsWith('provenance ')).length, 0);
  assert.equal(rendered.all(el => el.tagName === 'img').length, 0);
  assert.equal(rendered.all(el => el.tagName === 'code')[0].textContent, 'WEB');
});
