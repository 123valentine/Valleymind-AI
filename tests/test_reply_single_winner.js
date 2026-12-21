// Focused regressions: one final assistant reply per turn, pending feedback UI
// hidden until that winner is rendered, and Regenerate cleanly replacing text.
// Runs in Node against the real inline source in index.html.
const fs = require('fs');

let ok = 0, fail = 0;
function assert(name, cond, detail) {
  if (cond) { console.log('OK: ' + name); ok++; }
  else { console.log('FAIL: ' + name + (detail ? ' :: ' + String(detail).slice(0, 200) : '')); fail++; }
}

const html = fs.readFileSync('index.html', 'utf8');
const settingsSrc = fs.readFileSync('static/settings.js', 'utf8');

function extractFunction(name) {
  const start = html.indexOf('function ' + name + '(');
  if (start < 0) return null;
  const close = /\r?\n\}\r?\n/.exec(html.slice(start));
  return close ? html.slice(start, start + close.index + close[0].length) : null;
}

assert('pending hides toolbar and disclaimer in CSS',
  /\.assistant-message\[data-vm-pending="1"\]\s+\.msg-toolbar,\s*\.assistant-message\[data-vm-pending="1"\]\s+\.vm-ai-disclaimer\{\s*display:none\s*!important;\s*\}/.test(html));
assert('live bubble has no premature toolbar',
  /function VMEnsureLiveAssistantBubble\([\s\S]*?VMSetAssistantWrapperPending\(wrapper, true\);[\s\S]*?\n\}/.test(html) &&
  !/function VMEnsureLiveAssistantBubble\([\s\S]*?try \{ VMEnsureAssistantToolbar\(wrapper, messageStore\.length\); \} catch \(e\) \{\}[\s\S]*?\n\}/.test(html));
assert('finalizer publishes a single final reply',
  html.includes('wrapper.dataset.vmFinalReply = String(text || "");') &&
  html.includes("wrapper.dataset._turnFinalized === \"1\""));
assert('stale SSE frames carry request/turn/attempt identity',
  html.includes('body.request_id = _vmTurnGuard.requestId') &&
  html.includes('body.turn_id = _vmTurnGuard.turnId') &&
  html.includes('body.attempt_id = _vmTurnGuard.attemptId') &&
  html.includes('!window.VMTurnGuard.accepts(_vmTurnGuard, evt)'));
assert('double submit remains synchronously guarded',
  html.includes('if (_isSending) return;') && html.includes('_isSending = true;'));

const pendingSrc = extractFunction('VMSetAssistantWrapperPending');
const resetSrc = extractFunction('VMResetAssistantWrapperForTurn');
assert('pending/reset helpers exist', !!pendingSrc && !!resetSrc);

if (pendingSrc && resetSrc) {
  const messageStore = [{}, {}, {}, { role: 'assistant', content: 'old', reaction: 'up' }];
  const api = new Function('messageStore', pendingSrc + '\n' + resetSrc +
    '\nreturn { set: VMSetAssistantWrapperPending, reset: VMResetAssistantWrapperForTurn };')(messageStore);

  const activity = {
    nodeType: 1, className: 'vm-activity', parentNode: null,
    getAttribute() { return null; },
  };
  const oldReply = {
    nodeType: 1, className: 'vm-stream-text', parentNode: null,
    getAttribute() { return null; },
  };
  const textNode = { nodeType: 3, parentNode: null };
  const bubble = {
    childNodes: [textNode, oldReply, activity],
    removeChild(node) {
      const i = this.childNodes.indexOf(node);
      if (i >= 0) this.childNodes.splice(i, 1);
      node.parentNode = null;
    },
  };
  const upBtn = { classList: { remove(...names) { this.removed = names; } }, dataset: { reaction: 'up' } };
  const downBtn = { classList: { remove(...names) { this.removed = names; } }, dataset: { reaction: 'down' } };
  const toolbar = { querySelectorAll() { return [upBtn, downBtn]; } };
  const wrapper = {
    dataset: {
      vmMsgIndex: '3', vmPending: '1', _turnFinalized: '1',
      vmFinalized: '1', vmToolbarDone: '1', vmEnriched: '1', vmTurnId: 'turn_1',
    },
    querySelector(sel) {
      if (sel === '.bubble') return bubble;
      if (sel === '.msg-toolbar') return toolbar;
      return null;
    },
  };
  [textNode, oldReply, activity].forEach(n => { n.parentNode = bubble; });

  assert('Regenerate clears old reply text but keeps the activity rail',
    api.reset(wrapper) === wrapper &&
    !bubble.childNodes.includes(oldReply) &&
    !bubble.childNodes.includes(textNode) &&
    bubble.childNodes.includes(activity));
  assert('Regenerate clears thumbs up/down visual state',
    !!upBtn.classList.removed && !!downBtn.classList.removed &&
    Array.from(upBtn.classList.removed).includes('up-active') &&
    messageStore[3].reaction === null);
  assert('Regenerate resets completion flags and marks wrapper pending',
    wrapper.dataset._turnFinalized === undefined &&
    wrapper.dataset.vmFinalized === undefined &&
    wrapper.dataset.vmToolbarDone === undefined &&
    wrapper.dataset.vmEnriched === undefined &&
    wrapper.dataset.vmPending === '1' &&
    wrapper.dataset.vmTurnId === 'turn_1');
}

const finalizeSrc = extractFunction('VMFinalizeStreamedAssistant');
const escSrc = extractFunction('_vmEscHtml');
const frameSrc = extractFunction('_vmFindFrameByTs');
assert('finalizer source available', !!finalizeSrc && !!escSrc && !!frameSrc);

if (pendingSrc && finalizeSrc && escSrc && frameSrc) {
  let toolbarCalls = 0;
  const doc = {
    createElement() {
      const node = { className: '', innerHTML: '', children: [] };
      Object.defineProperty(node, 'textContent', {
        get() { return String(this.innerHTML || this._text || ''); },
        set(value) { this._text = String(value); },
      });
      return node;
    },
  };
  const fakeWindow = {};
  let activeBubble = null;
  const api = new Function('document', 'window', '_setPending', '_ensureToolbar', '_activeTurnBubbleRef', '_messageStoreRef',
    escSrc + '\n' + frameSrc + '\n' + pendingSrc + '\n' + finalizeSrc +
    '\nvar VMSetAssistantWrapperPending = _setPending;' +
    '\nvar VMEnsureAssistantToolbar = _ensureToolbar;' +
    '\nvar _activeTurnBubble = _activeTurnBubbleRef;' +
    '\nvar messageStore = _messageStoreRef;' +
    '\nreturn VMFinalizeStreamedAssistant;')(doc, fakeWindow,
      (wrapper, pending) => {
        if (pending) wrapper.dataset.vmPending = '1';
        else delete wrapper.dataset.vmPending;
      },
      () => { toolbarCalls++; return {}; },
      activeBubble,
      []);

  const span = { className: '', innerHTML: '', textContent: 'old stream' };
  const finalBubble = {
    children: [span],
    get firstChild() { return this.children[0] || null; },
    get textContent() { return this.children.map(c => c.textContent || '').join(''); },
    removeChild(child) {
      const i = this.children.indexOf(child);
      if (i >= 0) this.children.splice(i, 1);
    },
    appendChild(child) { this.children.push(child); },
    insertBefore(child) { this.children.unshift(child); },
    querySelector() { return null; },
  };
  const finalWrapper = {
    dataset: { vmPending: '1', vmStreamAssistant: 'true', vmTurnId: 'turn_2' },
    children: [finalBubble],
    querySelector(sel) { return sel === '.bubble' ? finalBubble : null; },
    insertBefore(child) { this.children.unshift(child); },
    appendChild(child) { this.children.push(child); },
  };

  const result = api(finalWrapper, 'I am doing well, thanks! Anything on your mind today?');
  assert('final reply replaces stream buffer exactly once',
    !!result && result.wrapper === finalWrapper && finalBubble.children.length === 1 &&
    finalBubble.children[0].className === 'vm-stream-text');
  assert('final reply clears pending so feedback UI is revealed',
    finalWrapper.dataset.vmPending === undefined && toolbarCalls === 1);
  const staleResult = api(finalWrapper, 'A different stale reply');
  assert('second completion cannot append another winner',
    staleResult && staleResult.wrapper === finalWrapper &&
    finalBubble.children.length === 1 &&
    finalWrapper.dataset.vmFinalReply === 'I am doing well, thanks! Anything on your mind today?');
}

assert('settings turn guard rejects stale request identity',
  settingsSrc.includes('window.VMTurnGuard') &&
  settingsSrc.includes('String(evt.request_id)') &&
  settingsSrc.includes('String(evt.turn_id)') &&
  settingsSrc.includes('String(evt.attempt_id)'));

console.log('\nREPLY_SINGLE_WINNER_TESTS: ' + ok + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
