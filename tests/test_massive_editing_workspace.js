// Conversational video editing in the main chat.
// Executes settings.js + massive_editing.js in a stub DOM and verifies the
// chat-side asset picker, pending-edit state, real /api/editing/run submission,
// job polling and MP4 result card. Also locks removal of the old manual timeline.
const fs = require('fs');
const vm = require('vm');

let ok = 0, fail = 0;
function check(name, cond, detail) {
  if (cond) { console.log('OK: ' + name); ok++; }
  else { console.log('FAIL: ' + name + (detail ? ' :: ' + String(detail).slice(0, 240) : '')); fail++; }
}
function decode(s) {
  return String(s || '')
    .replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"').replace(/&#039;/g, "'");
}

const html = fs.readFileSync('index.html', 'utf8');
const settingsSrc = fs.readFileSync('static/settings.js', 'utf8');
const meSrc = fs.readFileSync('static/massive_editing.js', 'utf8');

function makeElement(tag) {
  return {
    tagName: String(tag || '').toUpperCase(),
    children: [], className: '', textContent: '', innerHTML: '', value: '',
    checked: false, disabled: false, title: '', download: '', href: '',
    dataset: {}, style: {}, attrs: {}, parentNode: null,
    classList: {
      flags: {},
      add(n) { this.flags[n] = true; },
      remove(n) { delete this.flags[n]; },
      toggle(n, on) { if (on) this.flags[n] = true; else delete this.flags[n]; },
      contains(n) { return !!this.flags[n]; }
    },
    appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
    removeChild(child) {
      const i = this.children.indexOf(child);
      if (i >= 0) this.children.splice(i, 1);
      return child;
    },
    setAttribute(name, value) { this.attrs[name] = String(value); },
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : ''; },
    contains() { return false; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener() {}, focus() {}, click() {}, scrollIntoView() {}
  };
}

const cache = {};
function byId(id) {
  if (!cache[id]) cache[id] = makeElement('div');
  return cache[id];
}
byId('vmStickerPicker').style.display = 'none';
byId('plusBtn');
byId('chatStickerInput');
byId('messages');

let domReady = false;
const documentListeners = {};
const documentStub = {
  readyState: 'complete',
  hidden: false,
  createElement: makeElement,
  body: makeElement('body'),
  documentElement: makeElement('html'),
  getElementById(id) { return domReady ? byId(id) : null; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  addEventListener(name, fn) {
    if (!documentListeners[name]) documentListeners[name] = [];
    documentListeners[name].push(fn);
  }
};

const captured = { api: [] };
function FakeFormData() { this.entries = []; }
FakeFormData.prototype.append = function (key, value, name) {
  this.entries.push({ key: String(key), value: value, name: name });
};

let jobPolls = 0;
function fakeApiFetch(url, opts) {
  captured.api.push({ url: String(url), method: opts && opts.method, body: opts && opts.body });
  const u = String(url);
  let data = { status: 'success' };
  if (u.indexOf('/api/editing/stickers') >= 0) {
    data.stickers = u.indexOf('type=gifs') >= 0
      ? [{ name: 'Dance GIF', kind: 'gif', url: '/static/assets/gifs/dance.gif' }]
      : [{ name: 'Fire Sticker', kind: 'sticker', url: '/static/assets/stickers/fire.png' }];
  }
  if (u.indexOf('/api/editing/assets') >= 0) {
    data.assets = [{
      name: 'My Upload.png', kind: 'image', category: 'sticker',
      local_path: '/static/media/users/u/images/mine.png'
    }];
  }
  if (u.indexOf('/api/crew/classify') >= 0) {
    data = {
      status: 'success', intent: 'modify', confidence: 0.91, brief: 'polish this photo',
      crew: { angelina: { persona: 'Angelina' }, marcus: { persona: 'Marcus' }, elena: { persona: 'Elena' } }
    };
  }
  if (u.indexOf('/api/editing/photo') >= 0) {
    data = {
      status: 'success', intent: 'modify', route: 'photo_composite',
      job: {
        job_id: '', status: 'done',
        final_image: '/static/media/users/u/images/photo-final.png',
        operations: ['caption']
      }
    };
  }
  if (u.indexOf('/api/editing/run') >= 0) {
    data = { status: 'success', job: { job_id: 'job-chat-1', status: 'queued' } };
  }
  if (u.indexOf('/api/studio/job/') >= 0) {
    jobPolls += 1;
    data = {
      status: 'success',
      job: {
        job_id: 'job-chat-1',
        status: jobPolls === 1 ? 'done' : 'queued',
        final_video: '/static/media/users/u/edits/finished.mp4',
        edit_plan: [{ status: 'done' }]
      }
    };
  }
  return Promise.resolve({ ok: true, json() { return Promise.resolve(data); } });
}

const store = {};
const win = {
  document: documentStub,
  navigator: {},
  AbortController: function () { this.signal = {}; this.abort = function () {}; },
  URL: { createObjectURL() { return 'blob:vm-test'; }, revokeObjectURL() {} },
  localStorage: {
    getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem(k, v) { store[k] = String(v); },
    removeItem(k) { delete store[k]; }
  },
  console, Promise, Object, Date, Blob: function () {}, FormData: FakeFormData,
  // Immediate timers keep the poll test synchronous without changing the module.
  setTimeout(fn) { if (typeof fn === 'function') fn(); return 0; },
  clearTimeout() {}, setInterval() { return 0; }, clearInterval() {},
  fetch: fakeApiFetch, apiFetch: fakeApiFetch,
  open() {}
};
const ctx = {
  window: win,
  document: documentStub,
  navigator: win.navigator,
  URL: win.URL,
  console, Promise, Object, Date, AbortController: win.AbortController,
  FormData: FakeFormData,
  setTimeout: win.setTimeout, clearTimeout() {}, setInterval() { return 0; }, clearInterval() {},
  fetch: fakeApiFetch, apiFetch: fakeApiFetch
};
vm.createContext(ctx);

let settingsError = null, moduleError = null;
try { vm.runInContext(settingsSrc, ctx); } catch (e) { settingsError = e; }
domReady = true;
try { vm.runInContext(meSrc, ctx); } catch (e) { moduleError = e; }

check('settings.js evaluates cleanly', !settingsError, settingsError && settingsError.message);
check('massive_editing.js initializes cleanly', !moduleError, moduleError && moduleError.message);
if (settingsError || moduleError) {
  console.log('VM_CHAT_EDIT_TESTS: ' + ok + ' passed, ' + fail + ' failed');
  process.exitCode = 1;
  return;
}

async function runTests() {
  const API = win.VMChatEdit;
  check('chat edit bridge exposes the expected API',
    !!API && ['VERSION', 'PLACEMENTS', 'init', 'prepare', 'marker', 'isAutoEdit',
      'isNaturalEdit', 'NATURAL_EDIT_PHRASES', 'NATURAL_EDIT_PATTERN',
      'isConfirmation', 'isDetailed', 'isConcrete', 'autoEdit', 'normalizePlacement',
      'setPlacement', 'selectSticker', 'refreshStickers', 'uploadStickers',
      'openStickerPicker', 'buildFormData', 'resultCardHtml', 'start', 'poll',
      'classify', 'startPhoto',
      'download', 'regenerate', 'reset']
      .every(function (k) { return typeof API[k] !== 'undefined'; }));

  // ── Removed manual workspace ────────────────────────────────────────────────
  const forbidden = [
    'data-ws="editing"', 'vmWsPanelEditing', 'id="meRoot"', '.me-root',
    'me-timeline', 'me-playhead', 'Properties - Velocity', 'Beat Sync',
    'VIDEO/AUDIO/FX/STICKERS', 'me-sidebar', 'me-composer-dock',
    'massive_editing.js?v=7', 'settings.js?v=23',
    'massive_editing.js?v=8', 'settings.js?v=24'
  ];
  forbidden.forEach(function (marker) {
    check('manual workspace marker removed: ' + marker, html.indexOf(marker) < 0);
  });
  check('script versions are bumped',
    html.indexOf('settings.js?v=25') >= 0 && html.indexOf('massive_editing.js?v=9') >= 0);

  // ── Unified Studio crew workspace ────────────────────────────────────────────
  const crew = win.VM_CREW_MEMBERS || [];
  check('settings shares one crew vocabulary across both surfaces',
    crew.length === 3 &&
    ['angelina', 'marcus', 'elena'].every(function (key) {
      return crew.some(function (member) { return member.key === key; });
    }) &&
    win.VM_CREW_HOLD_SECONDS === 5 &&
    Array.isArray(win.VM_CREW_INTENTS) &&
    ['create', 'modify', 'full_replace'].every(function (intent) {
      return win.VM_CREW_INTENTS.indexOf(intent) >= 0;
    }), crew);
  check('Studio restores the full Angelina/Marcus/Elena crew header',
    html.indexOf('id="studioCrewHeader"') >= 0 &&
    html.indexOf('Your Studio crew') >= 0 &&
    html.indexOf('Angelina writes the beat, Marcus maps the camera, Elena holds and stitches') >= 0);
  const stageBlock = html.slice(html.indexOf('var STUDIO_STAGES'),
    html.indexOf('var studioState'));
  check('Studio still renders three stage cards',
    ['Angelina', 'Marcus', 'Elena'].every(function (name) { return stageBlock.indexOf(name) >= 0; }) &&
    stageBlock.indexOf('five-second holds, stitch, pacing') >= 0, stageBlock);
  check('Studio supports new creation and photo/video upload',
    html.indexOf('id="studioVideoInput"') >= 0 &&
    html.indexOf('id="studioPhotoInput"') >= 0 &&
    html.indexOf('id="studioJoinInput"') >= 0 &&
    html.indexOf('Upload photo') >= 0 &&
    html.indexOf('function initStudioPhotoUpload()') >= 0);
  check('Studio uploads use the semantic crew bridge',
    html.indexOf('function studioCrewRun()') >= 0 &&
    html.indexOf('apiFetch("/api/crew/run"') >= 0 &&
    html.indexOf('studioUploads.length') >= 0 &&
    meSrc.indexOf('/api/crew/classify') >= 0);
  check('Studio crew copy has no mojibake',
    !/€”|€¦|â”€|â†’|€¢|â–¶|ðŸŽ¬|ðŸŽžï¸/.test(html));

  check('openEditing returns the user to chat',
    /function openEditing\(\)\s*\{[^}]*closeStudio\(\);[^}]*focusChatInput\(\);/s.test(html));
  check('legacy VMEditing shim is a no-op',
    /win\(\)\.VMEditing\s*=\s*\{/.test(meSrc) && /hide:\s*function\s*\(\)\s*\{\}/.test(meSrc));

  // ── Composer contract ───────────────────────────────────────────────────────
  const avatarBlock = /#personaBtnAvatar\s*\{([\s\S]*?)\}/.exec(html);
  const avatarCss = avatarBlock ? avatarBlock[1].replace(/\s+/g, ' ') : '';
  check('composer persona avatar is locked to a 24px circle',
    ['width: 24px', 'height: 24px', 'max-width: 24px', 'max-height: 24px',
      'border-radius: 9999px', 'object-fit: cover', 'flex-shrink: 0']
      .every(function (decl) { return avatarCss.indexOf(decl) >= 0; }), avatarCss);
  ['chatVideoInput', 'chatImageInput', 'chatAudioInput', 'chatStickerInput'].forEach(function (id) {
    check('composer has hidden ' + id,
      new RegExp('id="' + id + '"[^>]*class="vm-file-input"').test(html));
  });
  check('+ menu attaches video, reference pictures and funny audio',
    html.indexOf("vmPlusMenuPick('chatVideoInput')") >= 0 &&
    html.indexOf("vmPlusMenuPick('chatImageInput')") >= 0 &&
    html.indexOf("vmPlusMenuPick('chatAudioInput')") >= 0);
  check('+ menu opens the Studio Asset Stickers picker',
    html.indexOf('VMChatEdit.openStickerPicker()') >= 0 &&
    html.indexOf('Studio Asset Stickers') >= 0);
  check('video preview carries a one-tap Auto Edit chip',
    html.indexOf('.vm-composer-auto-edit{') >= 0 &&
    html.indexOf("className = 'vm-composer-auto-edit'") >= 0 &&
    html.indexOf("autoBtn.textContent = 'Auto Edit'") >= 0 &&
    html.indexOf('vmAutoEditAttachment(a.id)') >= 0);
  check('one-tap chip calls the shared edit bridge',
    html.indexOf('function vmAutoEditAttachment(id)') >= 0 &&
    html.indexOf('window.VMChatEdit.autoEdit(target.id, live)') >= 0 &&
    html.indexOf('a.kind !== \'video\' && a.kind !== \'audio\'') >= 0);
  check('picker DOM and placement controls are styled',
    html.indexOf('#vmStickerPicker{') >= 0 && html.indexOf('.vm-sticker-places{') >= 0 &&
    html.indexOf('.vm-sticker-place.active') >= 0);
  check('result card buttons are circular and icon-only',
    html.indexOf('.vm-edit-icon-btn{') >= 0 &&
    /width:36px;\s*height:36px;/.test((html.match(/\.vm-edit-icon-btn\{[\s\S]*?\}/) || [''])[0]) &&
    /border-radius:50%/.test((html.match(/\.vm-edit-icon-btn\{[\s\S]*?\}/) || [''])[0]));
  check('send flow prepares the edit before cleanup',
    html.indexOf('_vmEditPlan = window.VMChatEdit.prepare(text, vmChatAttachments)') >= 0 &&
    html.indexOf('textToSend += "\\n" + _vmEditPlan.marker') >= 0);
  check('send flow shows clean visible text while marker stays outbound',
    html.indexOf('addMessage(_vmDisplayMessage, "user", sentImage') >= 0 &&
    html.indexOf('text = textToSend;') >= 0);
  check('confirmed edit launches after the stream finishes',
    html.indexOf('window.VMChatEdit.start().catch(') >= 0 &&
    html.indexOf('_vmEditPlan.shouldRun') >= 0);
  check('audio attachments are mirrored as File objects',
    html.indexOf('var pendingAudioFiles = []') >= 0 &&
    html.indexOf("a.kind==='audio'") >= 0 && html.indexOf("kind: 'audio'") >= 0);

  // ── Shared placement vocabulary ────────────────────────────────────────────
  const placements = win.VM_MASSIVE_STICKER_PLACEMENTS || [];
  check('settings shares the five requested placement labels',
    placements.map(function (p) { return p.label; }).join('|') ===
    'Top Left|Upper Right|Lower Left|Lower Right|Center', placements);
  check('placement values are render-engine codes',
    placements.map(function (p) { return p.value; }).join('|') === 'tl|tr|bl|br|center', placements);
  const entryPoints = win.VM_VIDEO_EDIT_ENTRY_POINTS || [];
  const autoBrief = String(win.VM_AUTO_EDIT_BRIEF || '');
  check('settings exports both main-chat edit entry points',
    entryPoints.map(function (p) { return p.id; }).join('|') === 'auto|custom' &&
    entryPoints.map(function (p) { return p.label; }).join('|') === 'Auto Edit|Custom Prompt',
    entryPoints);
  check('shared Auto Edit brief describes the full hands-off cut',
    ['dead air', 'beat-synced speed ramps', 'word-by-word captions',
      'reaction cutaways', 'stickers', 'ducked under my voice', 'original video and voice']
      .every(function (part) { return autoBrief.indexOf(part) >= 0; }), autoBrief);
  check('bridge exposes the same entry vocabulary',
    API.ENTRY_POINTS.length === 2 && API.AUTO_EDIT_BRIEF === autoBrief);
  const naturalPhrases = win.VM_NATURAL_EDIT_PHRASES || [];
  const naturalPattern = String(win.VM_NATURAL_EDIT_PATTERN || '');
  check('settings shares natural edit phrases for photos and videos',
    ['edit this', 'fix this', 'make it pop', 'polish this', 'add vibes',
      'enhance this', 'make this look better', 'fix this up']
      .every(function (p) { return naturalPhrases.indexOf(p) >= 0; }), naturalPhrases);
  check('natural edit pattern is shared with the bridge',
    !!naturalPattern && API.NATURAL_EDIT_PATTERN === naturalPattern &&
    API.NATURAL_EDIT_PHRASES.join('|') === naturalPhrases.join('|'));
  check('picker normalises human placement labels',
    ['Top Left', 'upper right', 'Lower-Left', 'bottom right', 'centre']
      .map(API.normalizePlacement).join('|') === 'tl|tr|bl|br|center');

  // ── Pending edit state ──────────────────────────────────────────────────────
  API.reset();
  const video = { name: 'clip 2026.mp4' };
  const image = { name: 'ref.png' };
  const audio = { name: 'funny.mp3' };
  const atts = [
    { kind: 'video', name: 'clip 2026.mp4', file: video, status: 'ready' },
    { kind: 'image', name: 'ref.png', file: image, status: 'ready' },
    { kind: 'audio', name: 'funny.mp3', file: audio, status: 'ready' }
  ];
  let plan = API.prepare('make this viral', atts);
  check('first vague turn stores the video without rendering',
    plan.active && !plan.shouldRun && plan.marker === '[VIDEO_ATTACHED: clip 2026.mp4]', plan);
  check('pending state keeps all companion media',
    API.state.video === video && API.state.media.length === 2, API.state.media);
  check('first turn instruction is preserved verbatim',
    API.state.instruction === 'make this viral', API.state.instruction);

  plan = API.prepare('hype reel, sticker Upper Right, zoom punches', []);
  check('a detailed answer arms the real render', plan.shouldRun && !plan.active === false, plan);
  check('answers extend the brief instead of replacing it',
    /Additional direction from the user: hype reel/.test(API.state.instruction), API.state.instruction);

  API.reset();
  plan = API.prepare('edit it now', [{ kind: 'video', name: 'team.mp4', file: { name: 'team.mp4' }, status: 'ready' }]);
  check('explicit confirmation arms the render immediately', plan.shouldRun, plan);
  check('confirmation text is recognised', API.isConfirmation('make it viral now'));
  check('detailed brief is recognised', API.isDetailed('cinematic reel with lower left sticker and slow motion captions'));

  API.reset();
  plan = API.prepare('auto edit', [
    { kind: 'video', name: 'raw.mp4', file: { name: 'raw.mp4' }, status: 'ready' }
  ]);
  check('typed Auto Edit prompt arms the full AutoCut immediately',
    plan.shouldRun && plan.autoEdit && plan.instruction === autoBrief, plan);
  check('typed prompt variants are recognised as one-tap requests',
    ['auto edit', 'AutoCut', 'auto-cut', 'one tap edit'].every(API.isAutoEdit));
  check('concrete single-category prompt runs without clarification',
    (function () {
      const concrete = API.prepare('add captions', [
        { kind: 'video', name: 'cap.mp4', file: { name: 'cap.mp4' }, status: 'ready' }
      ]);
      return concrete.shouldRun && !concrete.autoEdit && API.state.instruction === 'add captions';
    })());
  check('a bare vibe request still waits for direction', (function () {
    API.reset();
    return !API.prepare('make this viral', [
      { kind: 'video', name: 'raw.mp4', file: { name: 'raw.mp4' }, status: 'ready' }
    ]).shouldRun;
  })());

  // ── Natural, attachment-aware edit intent (no command words) ───────────────
  const naturalRequests = [
    'edit this', 'fix this', 'make it pop', 'polish this', 'add vibes',
    'enhance this', 'make this look better', 'fix this up'
  ];
  naturalRequests.forEach(function (phrase) {
    API.reset();
    const plan = API.prepare(phrase, [
      { kind: 'video', name: 'natural.mp4', file: { name: 'natural.mp4' }, status: 'ready' }
    ]);
    check('natural video phrase runs the edit bridge: ' + phrase,
      plan.shouldRun && plan.active && plan.kind === 'video' &&
      !plan.autoEdit && plan.instruction === phrase &&
      plan.marker === '[VIDEO_ATTACHED: natural.mp4]', plan);
  });
  check('a vague non-edit vibe is still not an edit request',
    !API.isNaturalEdit('make this viral'));

  const imageOnly = [
    { kind: 'image', name: 'portrait.png', file: { name: 'portrait.png' }, status: 'ready' }
  ];
  naturalRequests.forEach(function (phrase) {
    API.reset();
    const plan = API.prepare(phrase, imageOnly);
    check('natural photo phrase selects the photo editor: ' + phrase,
      plan.photoEdit && plan.kind === 'photo' && !plan.active && !plan.shouldRun &&
      !plan.marker && API.state.photoEdit && API.state.video === null, plan);
  });
  API.reset();
  check('a photo question is not treated as an edit', (function () {
    const plan = API.prepare('what is in this photo?', imageOnly);
    return !plan.photoEdit && plan.kind === 'photo' && !plan.shouldRun;
  })());

  API.reset();
  plan = API.prepare('just this', [{ kind: 'video', name: 'clip [1]\n.mp4', file: { name: 'x' }, status: 'ready' }]);
  check('attachment marker is safe for the log and line protocol',
    !/\[[^\]]*\]/.test(plan.marker.slice(13, -1)) && !/[\r\n]/.test(plan.marker), plan.marker);

  // ── Invalid/expired attachment sources never become multipart bytes ────────
  API.reset();
  plan = API.prepare('edit it now', [
    { kind: 'video', name: 'clip.mp4', file: 'blob:https://chat/uuid', status: 'ready' }
  ]);
  check('a blob URL string cannot arm the video editor',
    !plan.active && !!plan.error && API.state.video === null, plan);
  API.state.video = 'blob:https://chat/uuid';
  let buildError = null;
  try { API.buildFormData(); } catch (e) { buildError = e; }
  check('buildFormData refuses a stale video source with an actionable error',
    !!buildError && /no longer available/i.test(String(buildError.message)), buildError);

  API.reset();
  plan = API.prepare('edit this', [
    { kind: 'image', name: 'ref.png', file: 'data:image/png;base64,AAAA', status: 'ready' }
  ]);
  check('a data URL string is not treated as an uploaded photo',
    !plan.photoEdit && !plan.kind && !plan.error, plan);

  API.reset();
  API.prepare('auto edit', [
    { kind: 'video', name: 'main.mp4', file: { name: 'main.mp4' }, status: 'ready' },
    { kind: 'image', name: 'expired.png', file: 'blob:https://chat/old', status: 'ready' }
  ]);
  const guardedFd = API.buildFormData();
  check('invalid companion media is excluded from the upload',
    !guardedFd.entries.some(function (e) { return e.key === 'media'; }), guardedFd.entries);
  check('guarded payload still posts the real video file',
    guardedFd.entries.some(function (e) { return e.key === 'video' && e.value && e.value.name === 'main.mp4'; }),
    guardedFd.entries);

  // ── Sticker picker ──────────────────────────────────────────────────────────
  API.reset();
  await API.refreshStickers();
  check('picker merges built-ins, GIFs and uploads',
    API.state.stickers.length === 3 &&
    API.state.stickers.map(function (s) { return s.name; }).join('|') ===
    'Fire Sticker|Dance GIF|My Upload.png', API.state.stickers);
  API.setPlacement('Upper Right');
  API.selectSticker(0);
  const pickerHtml = decode(byId('vmStickerPicker').innerHTML);
  check('picker renders all placement labels and current selection',
    ['Top Left', 'Upper Right', 'Lower Left', 'Lower Right', 'Center']
      .every(function (label) { return pickerHtml.indexOf(label) >= 0; }) &&
    /vm-sticker-place active[^>]*>Upper Right</.test(pickerHtml), pickerHtml);
  check('picker exposes custom upload control',
    pickerHtml.indexOf('chatStickerInput') >= 0 && pickerHtml.indexOf('+ Custom') >= 0, pickerHtml);

  // ── Real pipeline payload ───────────────────────────────────────────────────
  API.reset();
  API.prepare('make a widescreen hype reel', [
    { kind: 'video', name: 'game.mp4', file: { name: 'game.mp4' }, status: 'ready' },
    { kind: 'image', name: 'ref.png', file: image, status: 'ready' },
    { kind: 'audio', name: 'funny.mp3', file: audio, status: 'ready' }
  ]);
  API.selectSticker(0);
  API.setPlacement('Lower Left');
  const fd = API.buildFormData();
  const entries = fd.entries;
  const values = function (key) {
    return entries.filter(function (e) { return e.key === key; }).map(function (e) { return e.value; });
  };
  check('payload posts the real source video and companion media',
    values('video').length === 1 && values('media').length === 2, entries);
  check('payload carries the user brief with no voiceover request',
    values('instruction')[0] === 'make a widescreen hype reel' &&
    !entries.some(function (e) { return /tts|voiceover|voice_over/i.test(e.key); }), entries);
  check('payload carries the chosen sticker and mapped placement',
    values('sticker_url')[0] === '/static/assets/stickers/fire.png' &&
    values('sticker_name')[0] === 'Fire Sticker' && values('sticker_pos')[0] === 'bl', entries);
  check('widescreen brief maps to the real canvas override',
    (function () {
      try { return JSON.parse(values('manual')[0] || '{}').canvas.aspect === '16:9'; }
      catch (e) { return false; }
    })(), values('manual')[0]);

  // ── Render start, poll and MP4 card ─────────────────────────────────────────
  const beforeApi = captured.api.length;
  const job = await API.start();
  const newCalls = captured.api.slice(beforeApi);
  check('start submits to /api/editing/run',
    newCalls.some(function (c) { return c.url.indexOf('/api/editing/run') >= 0 && c.method === 'POST'; }) ||
    newCalls.some(function (c) { return c.url.indexOf('/api/editing/run') >= 0; }), newCalls.map(function (c) { return c.url; }));
  check('start polls the real studio job endpoint',
    newCalls.some(function (c) { return c.url.indexOf('/api/studio/job/job-chat-1') >= 0; }),
    newCalls.map(function (c) { return c.url; }));
  check('finished job resolves with the MP4 URL',
    !!job && job.final_video === '/static/media/users/u/edits/finished.mp4', job);
  const cards = byId('messages').children;
  const finalCard = cards[cards.length - 1];
  const cardHtml = decode(finalCard ? finalCard.innerHTML : '');
  check('finished edit renders an MP4 card in chat',
    cardHtml.indexOf('/static/media/users/u/edits/finished.mp4') >= 0 &&
    /<video[^>]*controls/.test(cardHtml), cardHtml);
  check('MP4 card has icon-only Download and Regenerate controls',
    (cardHtml.match(/vm-edit-icon-btn/g) || []).length === 2 &&
    cardHtml.indexOf('VMChatEdit.download(this)') >= 0 &&
    cardHtml.indexOf('VMChatEdit.regenerate(this)') >= 0 &&
    cardHtml.indexOf('>Download<') < 0 && cardHtml.indexOf('>Regenerate<') < 0, cardHtml);

  // ── Both entry points reach /api/editing/run ───────────────────────────────
  API.reset();
  const beforeAuto = captured.api.length;
  const autoJob = await API.autoEdit('tap-video', [
    { id: 'tap-video', kind: 'video', name: 'tap.mp4', file: { name: 'tap.mp4' }, status: 'ready' },
    { id: 'tap-audio', kind: 'audio', name: 'funny.mp3', file: audio, status: 'ready' }
  ]);
  const autoCalls = captured.api.slice(beforeAuto);
  const autoCall = autoCalls.find(function (c) { return c.url.indexOf('/api/editing/run') >= 0; });
  const autoEntries = autoCall && autoCall.body && autoCall.body.entries ? autoCall.body.entries : [];
  const autoValues = function (key) {
    return autoEntries.filter(function (e) { return e.key === key; }).map(function (e) { return e.value; });
  };
  let autoJit = null;
  try { autoJit = JSON.parse(autoValues('jit')[0] || 'null'); } catch (e) {}
  check('one-tap chip submits to /api/editing/run',
    !!autoCall && (autoCall.method === 'POST' || autoCall.method === undefined), autoCalls.map(function (c) { return c.url; }));
  check('one-tap payload carries the shared AutoCut brief and companion media',
    autoValues('instruction')[0] === autoBrief &&
    autoValues('video').length === 1 && autoValues('media').length === 1, autoEntries);
  check('one-tap payload opts into the unified JIT configuration',
    !!autoJit && autoJit.autocut === true && autoJit.semantic === true &&
    autoJit.reactions === true && autoJit.music === 'auto', autoJit);
  check('one-tap render returns the finished MP4',
    !!autoJob && autoJob.final_video === '/static/media/users/u/edits/finished.mp4' &&
    API.state.autoEdit === true, autoJob);

  API.reset();
  const customBrief = 'Put a laughing sticker in the upper right, slow-mo the dribble, ' +
    'and splice a Nigerian reaction meme at the pause';
  const customPlan = API.prepare(customBrief, [
    { id: 'custom-video', kind: 'video', name: 'dribble.mp4', file: { name: 'dribble.mp4' }, status: 'ready' }
  ]);
  const customFd = API.buildFormData();
  const beforeCustom = captured.api.length;
  const customJob = await API.start();
  const customCalls = captured.api.slice(beforeCustom);
  check('custom text prompt is an immediate, distinct entry point',
    customPlan.shouldRun && !customPlan.autoEdit && API.state.instruction === customBrief, customPlan);
  check('custom prompt keeps the user brief and does not force the AutoCut config',
    customFd.entries.some(function (e) { return e.key === 'instruction' && e.value === customBrief; }) &&
    !customFd.entries.some(function (e) { return e.key === 'jit'; }), customFd.entries);
  check('custom prompt submits to /api/editing/run',
    customCalls.some(function (c) { return c.url.indexOf('/api/editing/run') >= 0; }) &&
    !!customJob && !!customJob.final_video, customCalls.map(function (c) { return c.url; }));
  check('no provider names leak into user-facing copy',
    !/cloudflare|\br2\b|\bs3\b|boto/i.test(cardHtml + pickerHtml + autoBrief + customBrief),
    cardHtml + pickerHtml);

  // ── Semantic classification and Studio result host ──────────────────────────
  const beforeClassify = captured.api.length;
  const classified = await API.classify('polish this photo',
    [{ kind: 'image', name: 'portrait.png' }], { useLlm: false });
  const classifyCall = captured.api.slice(beforeClassify)
    .find(function (c) { return c.url.indexOf('/api/crew/classify') >= 0; });
  let classifyPayload = null;
  try { classifyPayload = JSON.parse(classifyCall && classifyCall.body ? classifyCall.body : 'null'); }
  catch (e) {}
  check('chat bridge classifies intent from attachment presence and meaning',
    !!classified && classified.intent === 'modify' &&
    classifyPayload && classifyPayload.has_image === true &&
    classifyPayload.has_video === false && classifyPayload.use_llm === false,
    classifyPayload);

  API.reset();
  const host = byId('studioResults');
  const hostBefore = host.children.length;
  const photoPlan = API.prepare('make it pop', [
    { id: 'crew-photo', kind: 'image', name: 'portrait.png',
      file: { name: 'portrait.png' }, status: 'ready' }
  ]);
  check('natural photo wording arms the local compositor',
    photoPlan.kind === 'photo' && photoPlan.photoEdit === true, photoPlan);
  const beforePhoto = captured.api.length;
  const photoJob = await API.start({ hostId: 'studioResults' });
  const photoCalls = captured.api.slice(beforePhoto);
  const photoCall = photoCalls.find(function (c) { return c.url.indexOf('/api/editing/photo') >= 0; });
  const photoEntries = photoCall && photoCall.body && photoCall.body.entries
    ? photoCall.body.entries : [];
  const photoValues = function (key) {
    return photoEntries.filter(function (e) { return e.key === key; }).map(function (e) { return e.value; });
  };
  check('photo edits post to the deterministic compositor with the Studio host',
    !!photoCall && photoValues('photo').length === 1 &&
    photoValues('result_host')[0] === 'studioResults' &&
    photoValues('instruction')[0] === 'make it pop', photoEntries);
  const photoCard = host.children[host.children.length - 1];
  const photoCardHtml = decode(photoCard ? photoCard.innerHTML : '');
  check('photo results reuse the Studio host instead of main chat',
    !!photoJob && photoJob.final_image === '/static/media/users/u/images/photo-final.png' &&
    host.children.length === hostBefore + 1 &&
    photoCardHtml.indexOf('photo-final.png') >= 0, photoCardHtml);

  console.log('VM_CHAT_EDIT_TESTS: ' + ok + ' passed, ' + fail + ' failed');
  if (fail) process.exitCode = 1;
}
runTests().catch(function (e) {
  console.log('FAIL: chat edit test runner :: ' + (e && e.stack ? e.stack : e));
  process.exitCode = 1;
});
