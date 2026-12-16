// A shared header action: capture the screen at opening, never the URL's token or query.
import * as api from './api.js';
import { h } from './util.js';

export function initFeedback(header, { signIn }) {
  let page = 'map';
  window.addEventListener('fishdex:screen', (event) => { page = event.detail; });
  const dialog = h('dialog', { 'aria-labelledby': 'feedback-title' });
  document.body.append(dialog);
  const open = () => {
    if (api.isDemo()) { signIn(); return; }
    const submittedPage = page;
    const text = h('textarea', { required: true, maxlength: 4000, rows: 4 });
    const requestId = h('input', { maxlength: 200, autocomplete: 'off' });
    const status = h('p', { role: 'status', 'aria-live': 'polite' });
    const send = h('button', { type: 'submit', class: 'btn primary' }, 'Send feedback');
    const close = h('button', { type: 'button', class: 'btn', onclick: () => dialog.close() }, 'Cancel');
    let sending = false;
    let sent = false;
    dialog.replaceChildren(h('form', { class: 'connect-form feedback-form', onsubmit: async (event) => {
      event.preventDefault();
      if (sending || sent) return;
      if (!text.value.trim()) { status.textContent = 'Please enter your feedback.'; text.focus(); return; }
      sending = true;
      send.disabled = true;
      close.disabled = true;
      status.textContent = 'Sending…';
      try {
        await api.sendFeedback(text.value.trim(), submittedPage, requestId.value.trim() || null);
        sent = true;
        text.disabled = true;
        requestId.disabled = true;
        send.hidden = true;
        close.textContent = 'Done';
        status.textContent = 'Thanks — your feedback was sent.';
      } catch (error) {
        status.textContent = error.message;
        send.disabled = false;
      } finally {
        sending = false;
        close.disabled = false;
      }
    } }, h('h2', { id: 'feedback-title' }, 'Send feedback'),
    h('p', { class: 'muted' }, `About: ${submittedPage}`),
    h('label', null, 'What happened or what could be better?', text),
    h('label', null, 'Request ID (optional)', requestId), status, send, close));
    dialog.showModal();
    text.focus();
  };
  const button = h('button', { type: 'button', class: 'feedback-button', onclick: open }, 'Feedback');
  // The account screen asks for the same form; cancelling the event tells it the form took over.
  window.addEventListener('fishdex:feedback', (event) => { event.preventDefault(); open(); });
  header.prepend(button);
}
