// Clean chat payloads, out-of-band choice-chip context, attachment reload and
// compact circular media controls. Runs against the real source files.
const fs = require('fs');

let ok = 0, fail = 0;
function assert(name, cond, detail) {
  if (cond) { console.log('OK: ' + name); ok++; }
  else { console.log('FAIL: ' + name + (detail ? ' :: ' + String(detail).slice(0, 240) : '')); fail++; }
}

const html = fs.readFileSync('index.html', 'utf8');
const settingsSrc = fs.readFileSync('static/settings.js', 'utf8');

// ── Choice chips carry context out-of-band, never in the visible text ───────
const choiceStart = html.indexOf('function _vmSubmitChoice(value, label, el) {');
const choiceClose = choiceStart >= 0 ? /\r?\n\}\r?\n/.exec(html.slice(choiceStart)) : null;
const choiceEnd = choiceClose ? choiceStart + choiceClose.index + choiceClose[0].length - 1 : -1;
assert('_vmSubmitChoice exists in index.html', choiceStart >= 0 && choiceEnd > choiceStart);

if (choiceStart >= 0 && choiceEnd > choiceStart) {
  let payload = null;
  const stubWindow = {
    _vmChoiceSubmitting: false,
    send(opts) { payload = opts; }
  };
  const submitChoice = new Function(
    'window', 'setTimeout',
    html.slice(choiceStart, choiceEnd) + '\nreturn _vmSubmitChoice;'
  )(stubWindow, function (fn) { fn(); });

  const chip = {
    getAttribute(name) {
      return name === 'data-context'
        ? 'Original brief: front-facing portrait in a red dress'
        : (name === 'data-confirm-generation' ? 'true' : '');
    }
  };
  submitChoice('create', 'Create it now', chip);

  assert('chip sends only its visible label', payload && payload.message === 'Create it now', payload);
  assert('chip display message is identical to the label',
    payload && payload.displayMessage === 'Create it now', payload);
  assert('chip keeps the original brief out-of-band',
    payload && payload.context.indexOf('front-facing portrait') >= 0, payload);
  assert('chip sends an explicit confirmation flag',
    payload && payload.confirmGeneration === true, payload);
  assert('visible chip text is not prefixed with the brief',
    payload && payload.message.indexOf('Original brief') < 0, payload);
}

// ── Browser payload and history rendering contracts ─────────────────────────
assert('send accepts structured send options without changing its public signature',
  html.indexOf('window.send = async function ()') >= 0 &&
  html.indexOf('arguments[0] && typeof arguments[0] === "object"') >= 0);
for (const field of [
  'display_message: _vmDisplayMessage',
  'attachments: _vmStructuredAttachments',
  'context: _vmChoiceContext',
  'confirm_generation: _vmConfirmGeneration',
]) {
  assert('outbound chat body carries ' + field, html.indexOf(field) >= 0);
}
assert('vision errors are never appended to the outbound prompt',
  html.indexOf('textToSend += "\\n\\n[Media Analysis Notes]') < 0);
assert('edit turns skip multi-image vision analysis',
  html.indexOf('_vmSkipVisionForEdit') >= 0 &&
  html.indexOf('(_vmEditPlan.active || _vmEditPlan.photoEdit)') >= 0);
assert('real File validation gates the video data URL reader',
  html.indexOf('function _vmIsRealFile(value)') >= 0 &&
  html.indexOf('_vmIsRealFile(att.file)') >= 0 &&
  html.indexOf('reader.readAsDataURL(att.file)') >= 0);
assert('saved history replays structured attachment thumbnails',
  html.indexOf('function addMessage(text, type = "ai", imageData, mediaUrl, videoUrl, images, sourceMetadata, files, attachments)') >= 0 &&
  html.indexOf('message.attachments || null,') >= 0 &&
  html.indexOf('vm-chat-attach-thumb') >= 0);

// ── Follow-up chip renderer keeps out-of-band data through sanitization ─────
assert('choice renderer emits context and confirmation attributes',
  /data-context="' \+ escapeHtml\(context\)/.test(settingsSrc) &&
  settingsSrc.indexOf('data-confirm-generation="true"') >= 0);
assert('sanitizer allows choice context attributes',
  settingsSrc.indexOf('"data-context":1, "data-confirm-generation":1') >= 0);

// ── One render per response with 36px circular icon-only controls ───────────
const cardBlock = (html.match(/\.vm-edit-icon-btn\{[\s\S]*?\}/) || [''])[0];
const downloadBlock = (html.match(/\.vm-icon-download \{[\s\S]*?\}/) || [''])[0];
assert('edit result controls are 36px circles',
  /width:36px;\s*height:36px;/.test(cardBlock) && /border-radius:50%/.test(cardBlock), cardBlock);
assert('shared download control is a 36px circle',
  /width:36px; height:36px; min-width:36px;/.test(downloadBlock) &&
  /border-radius:50%/.test(downloadBlock), downloadBlock);
assert('standalone SSE media is deduplicated against rich cards',
  html.indexOf('function _vmFlushPendingStreamMedia(') >= 0 &&
  html.indexOf('_vmHasRichMediaCard(finalText, media.url)') >= 0);

console.log('\nVM_CLEAN_CHAT_FRONTEND_TESTS: ' + ok + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
