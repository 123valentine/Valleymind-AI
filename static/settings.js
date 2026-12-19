// ΓöÇΓöÇ Settings System ΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇ

// Shared icon-only download controls. The same SVG/spinner pair is used by the
// media library, the image viewer, generated image cards and FILE_CARD buttons
// so every download looks identical in the PWA and Android WebView.
var VM_DOWNLOAD_ICON_SVG = '<svg class="vm-download-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';
var VM_DOWNLOAD_SPINNER_SVG = '<svg class="vm-download-spinner" width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle class="vm-spinner-track" cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2.5"/><circle class="vm-spinner-arc" cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2.5" stroke-dasharray="28 28" stroke-linecap="round"/></svg>';
var VM_REGENERATE_ICON_SVG = '<svg class="vm-regenerate-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 11-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>';
var VM_EDIT_ICON_SVG = '<svg class="vm-edit-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 013 3L7 19l-4 1 1-4z"/></svg>';

function VMDownloadIconSvg() { return VM_DOWNLOAD_ICON_SVG; }
function VMDownloadSpinnerSvg() { return VM_DOWNLOAD_SPINNER_SVG; }
function VMRegenerateIconSvg() { return VM_REGENERATE_ICON_SVG; }
function VMEditIconSvg() { return VM_EDIT_ICON_SVG; }
function VMStatusSpinner() {
  return '<span class="vm-inline-spinner" aria-hidden="true">' + VM_DOWNLOAD_SPINNER_SVG + '</span>';
}

// Chat-side editing vocabulary shared by the picker and the render bridge.
// These are labels only — no sticker packs, reaction clips or other heavy
// assets are bundled.
var VM_MASSIVE_MODES = [
  "Auto AI Director",
  "Skit & Meme Cutaways",
  "Sports / Beat-Sync",
  "Tutorial Pop-Ups",
  "Character Fusion"
];
var VM_MASSIVE_EFFECT_GROUPS = [
  { name: "Velocity & Beat", items: ["Beat Flash", "Zoom Punch", "Velocity Slow-Mo", "Camera Shake"] },
  { name: "Color & Vibe", items: ["Phonk Contrast", "Cinematic Warm"] },
  { name: "Framing", items: ["Vignette"] }
];
// Sticker library is asset-first: uploaded/bundled image stickers lead, while
// the existing emoji set stays available as a secondary scrolling shelf.
var VM_MASSIVE_STICKER_GROUPS = ["Asset Stickers", "Emojis"];
var VM_MASSIVE_STICKER_LIST_OPTIONS = ["All", "Uploaded", "Animated"];
// Placement labels shared by the chat sticker picker and the render backend.
var VM_MASSIVE_STICKER_PLACEMENTS = [
  { value: "tl", label: "Top Left" },
  { value: "tr", label: "Upper Right" },
  { value: "bl", label: "Lower Left" },
  { value: "br", label: "Lower Right" },
  { value: "center", label: "Center" }
];
// The two main-chat video editing entry points share one brief vocabulary. The
// one-tap chip uses AUTO below; typed prompts run the same engine with the
// user's own words instead of the canned AutoCut brief.
var VM_VIDEO_EDIT_ENTRY_POINTS = [
  { id: "auto", label: "Auto Edit", prompt: "Auto Edit" },
  { id: "custom", label: "Custom Prompt", prompt: "" }
];
var VM_AUTO_EDIT_BRIEF = "Auto Edit: tighten dead air, add beat-synced speed ramps, " +
  "bold word-by-word captions, context-matched reaction cutaways and stickers, " +
  "and royalty-free music ducked under my voice when needed. Keep my original video and voice.";
// Natural edit requests never have to name a command. The attached media type
// decides the pipeline; these words only describe what the user wants changed.
// VM_NATURAL_EDIT_PATTERN is mirrored in core/brain.py so the client and the
// server gate agree on the same intent before any render starts.
var VM_NATURAL_EDIT_PHRASES = [
  "edit this", "fix this", "fix this up", "make it pop", "make this look better",
  "polish this", "add vibes", "enhance this", "clean this up", "touch this up"
];
var VM_NATURAL_EDIT_PATTERN = "(?:" +
  "\\b(?:edit|fix|enhance|polish|retouch|refine|improve|beautify|brighten|sharpen|" +
  "clean|tidy|touch|clean\\s+up|tidy\\s+up|touch\\s+up)\\b[\\s\\S]{0,48}?" +
  "\\b(?:this|it|that|here|video|clip|footage|photo|picture|image|selfie|shot)\\b|" +
  "\\bmake\\s+(?:it|this|that|everything|my\\s+(?:video|clip|photo|picture|image|selfie))\\s+" +
  "(?:pop|better|look\\s+better|stand\\s+out|shine|sparkle|slap)\\b|" +
  "\\badd\\s+(?:some\\s+)?(?:vibes?|pizzazz|sparkle|life|energy|flair)\\b|" +
  "\\bgive\\s+(?:it|this|that)\\s+(?:a\\s+)?(?:glow|pop|life|vibe)\\b)";
/* Shared Studio crew metadata. Studio and Main Chat use the same names, roles
   and semantic intent vocabulary; no provider/model names appear in UI copy. */
var VM_CREW_MEMBERS = [
  { key: "angelina", label: "Angelina", role: "Writer — production brief", stage: "writing" },
  { key: "marcus", label: "Marcus", role: "Director — camera and scene continuations", stage: "directing" },
  { key: "elena", label: "Elena", role: "Editor — five-second holds and stitch", stage: "storyboard" }
];
var VM_CREW_INTENTS = ["create", "modify", "full_replace"];
var VM_CREW_HOLD_SECONDS = 5;
var VM_MASSIVE_CAPTION_STYLES = ["Word-by-Word Pop", "Clean Subtitle", "Off"];
var VM_MASSIVE_AUDIO_MODES = ["Keep Original Audio", "Add Background Track"];
var VM_MASSIVE_TOOLS = [
  { id: "stickers", label: "Stickers" },
  { id: "overlays", label: "Overlays" },
  { id: "transitions", label: "Transitions" },
  { id: "fx", label: "FX" }
];
// Lightweight, text/CSS-only previews. No sticker packs or media files ship
// with the app; user uploads come from their own editing asset library.
var VM_MASSIVE_MEME_TEMPLATES = [
  { label: "YES!", emoji: "🔥", tone: "hot" },
  { label: "NO WAY", emoji: "😳", tone: "shock" },
  { label: "TOO REAL", emoji: "💀", tone: "dark" },
  { label: "GOAT", emoji: "🐐", tone: "gold" }
];
var VM_MASSIVE_EMOJI_STICKERS = ["🔥", "😂", "😭", "💀", "🏆", "⚽", "✨", "🥲"];
var VM_MASSIVE_OVERLAY_PRESETS = [
  { name: "Clean Border", kind: "border" },
  { name: "Neon Frame", kind: "border" },
  { name: "Picture Card", kind: "picture" },
  { name: "PIP Window", kind: "pip" }
];
var VM_MASSIVE_TRANSITIONS = ["Cut", "Zoom Punch", "Whip Pan", "Fade", "Glitch"];
var VM_MASSIVE_SPEED_CURVES = ["Linear", "Ease In", "Ease Out", "S-Curve"];

// Follow-up chips shown under a generated image card. Kept here (next to the
// shared download chrome) so the chat UI and any WebView mirror use one list.
var VM_IMAGE_FOLLOWUP_SUGGESTIONS = [
  { label: "Change the outfit", prompt: "Change the outfit in this image while keeping my exact face and identity." },
  { label: "Change the background", prompt: "Change the background in this image while keeping me looking exactly the same." },
  { label: "Adjust the lighting", prompt: "Adjust the lighting in this image, preserving my natural skin texture and likeness." },
  { label: "Try an aspect ratio", prompt: "Recreate this image in a different aspect ratio (9:16) without changing my identity." },
];
function VMEscapeHtmlAttr(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#039;");
}

function VMSetAttribute(el, name, value) {
  if (!el) return;
  if (typeof el.setAttribute === "function") el.setAttribute(name, value);
  else el[name] = value;
}

// Show the circular spinner for the whole fetch/blob/native handoff plus a short
// settle, then restore the original icon. Safe for buttons and anchors.
function VMWithDownloadSpinner(button, action) {
  if (!button || button.__vmDownloadActive) return Promise.resolve(false);
  var originalHtml = button.innerHTML;
  var originalPointerEvents = button.style ? button.style.pointerEvents : "";
  button.__vmDownloadActive = true;
  button.innerHTML = VM_DOWNLOAD_SPINNER_SVG;
  if (button.classList && typeof button.classList.add === "function") button.classList.add("vm-downloading");
  if (button.style) button.style.pointerEvents = "none";
  VMSetAttribute(button, "aria-busy", "true");

  var settle = new Promise(function (resolve) { setTimeout(resolve, 450); });
  function restore(result) {
    button.innerHTML = originalHtml;
    if (button.style) button.style.pointerEvents = originalPointerEvents;
    if (button.classList && typeof button.classList.remove === "function") button.classList.remove("vm-downloading");
    VMSetAttribute(button, "aria-busy", "false");
    button.__vmDownloadActive = false;
    return result;
  }
  return Promise.resolve()
    .then(function () { return typeof action === "function" ? action() : true; })
    .catch(function () { return false; })
    .then(function (result) { return settle.then(function () { return restore(result); }); },
          function () { return restore(false); });
}

if (typeof window !== "undefined") {
  window.VMDownloadIconSvg = VMDownloadIconSvg;
  window.VMDownloadSpinnerSvg = VMDownloadSpinnerSvg;
  window.VMRegenerateIconSvg = VMRegenerateIconSvg;
  window.VMEditIconSvg = VMEditIconSvg;
  window.VMStatusSpinner = VMStatusSpinner;
  window.VM_IMAGE_FOLLOWUP_SUGGESTIONS = VM_IMAGE_FOLLOWUP_SUGGESTIONS;
  window.VMWithDownloadSpinner = VMWithDownloadSpinner;
  window.VMEscapeHtmlAttr = VMEscapeHtmlAttr;
  window.VM_MASSIVE_MODES = VM_MASSIVE_MODES;
  window.VM_MASSIVE_EFFECT_GROUPS = VM_MASSIVE_EFFECT_GROUPS;
  window.VM_MASSIVE_STICKER_GROUPS = VM_MASSIVE_STICKER_GROUPS;
  window.VM_MASSIVE_STICKER_LIST_OPTIONS = VM_MASSIVE_STICKER_LIST_OPTIONS;
  window.VM_MASSIVE_STICKER_PLACEMENTS = VM_MASSIVE_STICKER_PLACEMENTS;
  window.VM_VIDEO_EDIT_ENTRY_POINTS = VM_VIDEO_EDIT_ENTRY_POINTS;
  window.VM_AUTO_EDIT_BRIEF = VM_AUTO_EDIT_BRIEF;
  window.VM_NATURAL_EDIT_PHRASES = VM_NATURAL_EDIT_PHRASES;
  window.VM_NATURAL_EDIT_PATTERN = VM_NATURAL_EDIT_PATTERN;
  window.VM_CREW_MEMBERS = VM_CREW_MEMBERS;
  window.VM_CREW_INTENTS = VM_CREW_INTENTS;
  window.VM_CREW_HOLD_SECONDS = VM_CREW_HOLD_SECONDS;
  window.VM_MASSIVE_CAPTION_STYLES = VM_MASSIVE_CAPTION_STYLES;
  window.VM_MASSIVE_AUDIO_MODES = VM_MASSIVE_AUDIO_MODES;
  window.VM_MASSIVE_TOOLS = VM_MASSIVE_TOOLS;
  window.VM_MASSIVE_MEME_TEMPLATES = VM_MASSIVE_MEME_TEMPLATES;
  window.VM_MASSIVE_EMOJI_STICKERS = VM_MASSIVE_EMOJI_STICKERS;
  window.VM_MASSIVE_OVERLAY_PRESETS = VM_MASSIVE_OVERLAY_PRESETS;
  window.VM_MASSIVE_TRANSITIONS = VM_MASSIVE_TRANSITIONS;
  window.VM_MASSIVE_SPEED_CURVES = VM_MASSIVE_SPEED_CURVES;
}

/* ── Per-turn SSE guard ─────────────────────────────────────────────────────
   The browser owns the authoritative attempt token. The server echoes the same
   request/turn/attempt IDs on every SSE frame; a frame from an aborted attempt
   (or an older user turn) is dropped before it can touch a newer bubble. */
(function () {
  if (typeof window === "undefined") return;
  var counter = 0;
  function newId(prefix) {
    counter += 1;
    return String(prefix || "vm") + "_" + Date.now().toString(36) +
      "_" + counter.toString(36) + "_" + Math.random().toString(36).slice(2, 8);
  }
  function begin(ids) {
    if (window._vmActiveTurnGuard && window._vmActiveTurnGuard.active) {
      window._vmActiveTurnGuard.active = false;
    }
    var guard = {
      requestId: String((ids && ids.requestId) || newId("req")),
      turnId: String((ids && ids.turnId) || newId("turn")),
      attemptId: String((ids && ids.attemptId) || newId("attempt")),
      active: true,
    };
    window._vmActiveTurnGuard = guard;
    return guard;
  }
  function retry(guard) {
    if (!guard || !guard.active || window._vmActiveTurnGuard !== guard) return null;
    return begin({ requestId: guard.requestId, turnId: guard.turnId });
  }
  function accepts(guard, evt) {
    if (!guard || !guard.active || window._vmActiveTurnGuard !== guard) return false;
    if (!evt || typeof evt !== "object") return false;
    var hasRequest = Object.prototype.hasOwnProperty.call(evt, "request_id");
    var hasTurn = Object.prototype.hasOwnProperty.call(evt, "turn_id");
    var hasAttempt = Object.prototype.hasOwnProperty.call(evt, "attempt_id");
    // Untagged legacy frames are accepted; any tagged frame must match all of
    // the IDs it carries. A stale attempt can never pass this check.
    if (!hasRequest && !hasTurn && !hasAttempt) return true;
    if (hasRequest && String(evt.request_id) !== String(guard.requestId)) return false;
    if (hasTurn && String(evt.turn_id) !== String(guard.turnId)) return false;
    if (hasAttempt && String(evt.attempt_id) !== String(guard.attemptId)) return false;
    return true;
  }
  window.VMTurnGuard = { newId: newId, begin: begin, retry: retry, accepts: accepts };
})();

/* Research replies sometimes begin with a bare source domain line. Strip only
   that echo (never interior words or spacing) so the answer starts cleanly. */
function VMCleanDomainEcho(text, sourceMetadata) {
  var s = String(text == null ? "" : text);
  var domains = [];
  (Array.isArray(sourceMetadata) ? sourceMetadata : []).forEach(function (item) {
    var d = String((item && (item.domain || item.site_name)) || "").trim().toLowerCase();
    if (d) domains.push(d.replace(/^www\./, ""));
  });
  domains.sort(function (a, b) { return b.length - a.length; });
  domains.forEach(function (domain) {
    if (!s) return;
    var escaped = domain.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    var re = new RegExp("^\\s*" + escaped + "\\s*(?:[|·•\\-–—]\\s*)?(?:\\r?\\n)+", "i");
    if (re.test(s)) s = s.replace(re, "");
  });
  var generic = /^\s*((?:[a-z0-9-]+\.)+(?:com|org|net|io|ai|co|tv|me|dev|app|news|info|us|uk))\s*(?:[|·•\-–—]\s*)?(?:\r?\n)+/i;
  if (generic.test(s)) s = s.replace(generic, "");
  return s;
}

if (typeof window !== "undefined") window.VMCleanDomainEcho = VMCleanDomainEcho;

var SETTINGS_SECTIONS = [
  { id: "account",       label: "Account" },
  { id: "interests",     label: "Interests & Goals" },
  { id: "preferences",   label: "AI Preferences" },
  { id: "memory",        label: "Memory" },
  { id: "accessibility", label: "Accessibility" },
  { id: "appearance",    label: "Appearance" },
  { id: "companion",     label: "Companion" },
  { id: "voice",         label: "Voice" },
  { id: "language",      label: "Language & Region" },
  { id: "culture",       label: "Culture" },
  { id: "notifications", label: "Notifications" },
  { id: "privacy",       label: "Privacy & Data" },
  { id: "security",      label: "Security" },
  { id: "connected",     label: "Connected Accounts" },
  { id: "creator",       label: "Creator Profile" },
  { id: "projects",      label: "Projects" },
  { id: "knowledge",     label: "Knowledge Base" },
  { id: "media",         label: "Media Library" },
  { id: "storage",       label: "Data & Storage" },
  { id: "billing",       label: "Subscription" },
  { id: "integrations",  label: "Integrations" },
  { id: "extensions",    label: "Extensions" },
  { id: "tutorials",     label: "Tutorials & Help" },
  { id: "usage",         label: "Usage" },
];

function buildSettingsNav() {
  var nav = document.getElementById("settingsNav");
  nav.innerHTML = SETTINGS_SECTIONS.map(function (s) {
    return '<div class="settings-nav-item" data-section="' + s.id + '" onclick="switchSettingsSection(\'' + s.id + '\')" style="display:flex;align-items:center;gap:10px;padding:10px 14px;cursor:pointer;color:#64748b;font-size:13px;font-family:\'Inter\',sans-serif;transition:all 0.15s;border-left:3px solid transparent;" onmouseover="if(!this.classList.contains(\'active\')){this.style.background=\'rgba(255,255,255,0.03)\';this.style.color=\'#e2e8f0\'}" onmouseout="if(!this.classList.contains(\'active\')){this.style.background=\'transparent\';this.style.color=\'#64748b\'}">' +
      '<span>' + s.label + '</span>' +
      '</div>';
  }).join("");
  // Advanced / Developer Mode is founder-only (egbujievalentine@gmail.com).
  // Hidden for every other account — server-side enforces the same 403.
  if (typeof _vmIsCreator !== "undefined" && _vmIsCreator) {
    nav.innerHTML += '<div onclick="openDeveloperMode();closeSettings()" style="display:flex;align-items:center;gap:10px;padding:10px 14px;cursor:pointer;color:rgba(100,116,139,0.4);font-size:11px;font-family:\'Inter\',sans-serif;margin-top:12px;transition:color 0.2s;border-left:3px solid transparent;" onmouseover="this.style.color=\'rgba(100,116,139,0.7)\'" onmouseout="this.style.color=\'rgba(100,116,139,0.4)\'"><span>Advanced</span></div>';
  }
}

var _settingsCurrentSection = "account";

function switchSettingsSection(id) {
  _settingsCurrentSection = id;
  document.querySelectorAll(".settings-nav-item").forEach(function (el) {
    el.classList.remove("active");
    el.style.background = "transparent";
    el.style.color = "#64748b";
    el.style.borderLeftColor = "transparent";
  });
  var active = document.querySelector('.settings-nav-item[data-section="' + id + '"]');
  if (active) {
    active.classList.add("active");
    active.style.background = "rgba(0,212,255,0.08)";
    active.style.color = "#00d4ff";
    active.style.borderLeftColor = "#00d4ff";
  }
  renderSettingsContent(id);
}

function renderSettingsContent(id) {
  var container = document.getElementById("settingsContent");
  container.innerHTML = "";
  switch (id) {
    case "account":       renderAccountSection(container);       break;
    case "interests":     renderInterestsSection(container);     break;
    case "memory":        renderMemorySection(container);        break;
    case "projects":      renderProjectsSection(container);      break;
    case "creator":       renderCreatorSection(container);       break;
    case "preferences":   renderPreferencesSection(container);   break;
    case "appearance":    renderAppearanceSection(container);    break;
    case "companion":     renderCompanionSection(container);     break;
    case "voice":         renderVoiceSection(container);         break;
    case "notifications": renderNotificationsSection(container); break;
    case "knowledge":     renderKnowledgeSection(container);     break;
    case "media":         renderMediaSection(container);         break;
    case "storage":       renderStorageSection(container);       break;
    case "billing":       renderBillingSection(container);       break;
    case "privacy":       renderPrivacySection(container);       break;
    case "security":      renderSecuritySection(container);      break;
    case "connected":     renderConnectedSection(container);     break;
    case "accessibility": renderAccessibilitySection(container); break;
    case "language":      renderLanguageSection(container);      break;
    case "culture":       renderCultureSection(container);       break;
    case "integrations":  renderIntegrationsSection(container);  break;
    case "extensions":    renderExtensionsSection(container);    break;
    case "tutorials":     renderTutorialsSection(container);     break;
    case "usage":         renderUsageSection(container);         break;
  }
}

function _showSaved() {
  var el = document.getElementById("settingsSaveIndicator");
  if (el) { el.style.opacity = "1"; setTimeout(function () { el.style.opacity = "0"; }, 2000); }
}

function settingsApiSave(section, data, opts) {
  // opts.merge: send a PARTIAL section save that the server merges into the
  // existing section instead of replacing it. Used by saves that only touch one
  // key (e.g. persona_voices) and must not wipe unrelated keys such as accent,
  // personality_style, and voice_preference. Default is unchanged: existing
  // callers keep exact-replacement semantics.
  var url = "/api/settings/" + section + (opts && opts.merge ? "?merge=1" : "");
  return apiFetch(url, {
    method: "PUT",
    credentials: "include",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(data)
  }).then(function (r) { return r.json(); });
}

function settingsApiGet(section) {
  return apiFetch("/api/settings/" + section, {
    credentials: "include",
    headers: authHeaders()
  }).then(function (r) { return r.json(); });
}

var _SH = {
  sectionHeader: function (title, subtitle) {
    return '<div style="margin-bottom:24px;"><h2 style="color:#f1f5f9;font-size:18px;font-weight:700;font-family:\'Inter\',sans-serif;margin:0 0 4px;">' + title + '</h2>' +
      (subtitle ? '<p style="color:#64748b;font-size:12px;margin:0;font-family:\'Inter\',sans-serif;">' + subtitle + '</p>' : '') + '</div>';
  },
  card: function (title, html) {
    return '<div style="background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.06);border-radius:12px;padding:20px;margin-bottom:16px;transition:border-color 0.2s;" onmouseover="this.style.borderColor=\'rgba(255,255,255,0.1)\'" onmouseout="this.style.borderColor=\'rgba(255,255,255,0.06)\'">' +
      (title ? '<div style="display:flex;align-items:center;gap:8px;margin-bottom:14px;"><span style="color:#94a3b8;font-size:10px;text-transform:uppercase;letter-spacing:0.15em;font-family:\'Space Grotesk\',sans-serif;font-weight:600;">' + title + '</span></div>' : '') +
      html +
      '</div>';
  },
  input: function (placeholder, id, type, value, opts) {
    opts = opts || {};
    var extraStyle = opts.style || "";
    return '<input id="' + id + '" type="' + (type || "text") + '" placeholder="' + placeholder + '" value="' + (value || "") + '" autocomplete="off" style="width:100%;background:rgba(15,23,42,0.85);border:1px solid rgba(255,255,255,0.08);border-radius:8px;padding:10px 12px;color:#e2e8f0;font-size:13px;outline:none;font-family:\'Inter\',sans-serif;box-sizing:border-box;transition:border-color 0.2s;' + extraStyle + '" onfocus="this.style.borderColor=\'rgba(0,212,255,0.4)\'" onblur="this.style.borderColor=\'rgba(255,255,255,0.08)\'">';
  },
  textarea: function (placeholder, id, value) {
    return '<textarea id="' + id + '" placeholder="' + placeholder + '" style="width:100%;background:rgba(15,23,42,0.85);border:1px solid rgba(255,255,255,0.08);border-radius:8px;padding:10px 12px;color:#e2e8f0;font-size:13px;outline:none;font-family:\'Inter\',sans-serif;box-sizing:border-box;min-height:72px;resize:vertical;transition:border-color 0.2s;" onfocus="this.style.borderColor=\'rgba(0,212,255,0.4)\'" onblur="this.style.borderColor=\'rgba(255,255,255,0.08)\'">' + (value || "") + '</textarea>';
  },
  btn: function (text, onclick, color, opts) {
    opts = opts || {};
    var extra = opts.style || "";
    var bg = color || "rgba(0,212,255,0.12)";
    var txtColor = color ? "#fff" : "#00d4ff";
    return '<button onclick="' + onclick + '" style="border:none;border-radius:8px;background:' + bg + ';color:' + txtColor + ';font-weight:600;padding:9px 16px;cursor:pointer;font-size:12px;font-family:\'Inter\',sans-serif;transition:all 0.2s;' + extra + '" onmouseover="this.style.opacity=\'0.85\'" onmouseout="this.style.opacity=\'1\'">' + text + '</button>';
  },
  select: function (options, id, selected, onchange) {
    var opts = options.map(function (o) {
      var val = typeof o === "object" ? o.value : o;
      var label = typeof o === "object" ? o.label : o;
      var sel = val === selected ? " selected" : "";
      return '<option value="' + val + '"' + sel + '>' + label + '</option>';
    }).join("");
    var oc = onchange ? ' onchange="' + onchange.replace(/"/g, "&quot;") + '"' : "";
    return '<select id="' + id + '"' + oc + ' style="width:100%;background:rgba(15,23,42,0.85);border:1px solid rgba(255,255,255,0.08);border-radius:8px;padding:10px 12px;color:#e2e8f0;font-size:13px;outline:none;font-family:\'Inter\',sans-serif;cursor:pointer;">' + opts + '</select>';
  },
  toggle: function (id, checked, onChange) {
    // The switch's appearance is driven by CSS from the checkbox's :checked
    // state (see the .vm-switch rules). Nothing here paints the on/off look, so
    // the switch can never drift out of sync with the checkbox: setting
    // el.checked (from a click or from JS) is enough to update the visuals.
    var cb = onChange ? ' onchange="' + onChange + '"' : '';
    return '<label class="vm-switch">' +
      '<input id="' + id + '" type="checkbox" ' + (checked ? "checked" : "") + cb + '>' +
      '<span class="vm-switch-track"></span>' +
      '<span class="vm-switch-knob"></span>' +
      '</label>';
  },
  row: function (label, control, desc) {
    return '<div style="display:flex;align-items:center;justify-content:space-between;padding:10px 0;border-bottom:1px solid rgba(255,255,255,0.04);"><div style="flex:1;"><span style="color:#e2e8f0;font-size:13px;font-family:\'Inter\',sans-serif;">' + label + '</span>' + (desc ? '<p style="color:#64748b;font-size:11px;margin:2px 0 0;font-family:\'Inter\',sans-serif;">' + desc + '</p>' : '') + '</div>' + control + '</div>';
  },
  badge: function (label, color) {
    var c = color || "#00d4ff";
    return '<span style="display:inline-block;background:rgba(' + (c === "#00d4ff" ? "0,212,255" : "100,116,139") + ',0.1);color:' + c + ';border:1px solid rgba(' + (c === "#00d4ff" ? "0,212,255" : "100,116,139") + ',0.2);border-radius:6px;padding:3px 8px;font-size:10px;font-family:\'Inter\',sans-serif;">' + label + '</span>';
  },
  statusSpan: function (id) {
    return '<span style="margin-left:8px;font-size:11px;color:#94a3b8;font-family:\'Inter\',sans-serif;" id="' + id + '"></span>';
  },
  colorPicker: function (id, value) {
    return '<input id="' + id + '" type="color" value="' + (value || "#00d4ff") + '" style="width:36px;height:36px;border:none;border-radius:6px;cursor:pointer;background:transparent;padding:0;">';
  },
};

function _getVal(id) { var el = document.getElementById(id); return el ? el.value : ""; }
function _getChecked(id) { var el = document.getElementById(id); return el ? el.checked : false; }
function _pluralize(n, s) { return n + " " + s + (n !== 1 ? "s" : ""); }

function _saveSettingsAndShow(section, data, statusId) {
  settingsApiSave(section, data).then(function (res) {
    _showSaved();
    var el = statusId ? document.getElementById(statusId) : null;
    if (el) { el.textContent = res.status === "success" ? "Saved!" : "Error saving"; setTimeout(function () { el.textContent = ""; }, 2500); }
  }).catch(function () {
    var el = statusId ? document.getElementById(statusId) : null;
    if (el) { el.textContent = "Connection error"; setTimeout(function () { el.textContent = ""; }, 2500); }
  });
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// ACCOUNT
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderAccountSection(container) {
  container.innerHTML = _SH.sectionHeader("Account", "Manage your ValleyMind identity and security") + '<p style="color:#64748b;font-size:12px;">Loading profile...</p>';
  apiFetch("/api/settings/profile", { credentials: "include", headers: authHeaders() }).then(function (r) { return r.json(); }).then(function (d) {
    if (d.status !== "success") return;
    var p = d.profile || {};
    var email = p.email || "user@valleymind.ai";
    var name = p.username || p.name || email.split("@")[0] || "User";
    var fullName = p.full_name || "";
    var avatar = p.avatar || "";
    var avatarHtml = avatar
      ? '<div style="width:64px;height:64px;border-radius:50%;overflow:hidden;border:2px solid rgba(0,212,255,0.4);flex-shrink:0;background:#0f172a;"><img src="' + avatar + '" alt="" style="width:100%;height:100%;object-fit:cover;display:block;" onerror="this.parentNode.innerHTML=\'<div style=&quot;width:100%;height:100%;display:flex;align-items:center;justify-content:center;color:#00d4ff;font-weight:700;font-size:26px;font-family:Space Grotesk,sans-serif;&quot;>' + (email[0] || "U").toUpperCase() + '</div>\'"></div>'
      : '<div style="width:64px;height:64px;border-radius:50%;background:linear-gradient(135deg,#22d3ee,#0ea5e9);display:flex;align-items:center;justify-content:center;color:#fff;font-weight:700;font-size:26px;font-family:\'Space Grotesk\',sans-serif;flex-shrink:0;">' + (email[0] || "U").toUpperCase() + '</div>';
    container.innerHTML =
      _SH.sectionHeader("Account", "Manage your ValleyMind identity and security") +
      _SH.card("Profile Photo", '<div style="display:flex;align-items:center;gap:18px;">' +
        '<div style="position:relative;" onclick="document.getElementById(\'settingsAvatarInput\').click()" title="Change photo" style="cursor:pointer;">' +
          avatarHtml +
          '<div style="position:absolute;right:-2px;bottom:-2px;width:24px;height:24px;border-radius:50%;background:#00d4ff;color:#003642;display:flex;align-items:center;justify-content:center;font-size:13px;border:2px solid #0f172a;">&#9998;</div>' +
        '</div>' +
        '<input type="file" id="settingsAvatarInput" accept="image/*" style="display:none;" onchange="settingsAvatarUpload(this)">' +
        '<div style="flex:1;"><p style="color:#e2e8f0;font-size:13px;font-weight:600;margin:0 0 2px;font-family:\'Inter\',sans-serif;">' + name + '</p>' +
        '<p style="color:#64748b;font-size:12px;margin:0 0 8px;font-family:\'Inter\',sans-serif;">' + email + '</p>' +
        '<span style="font-size:11px;color:#64748b;">Click the photo to change it.</span><span id="settingsAvatarStatus" style="margin-left:8px;font-size:11px;color:#22c55e;"></span></div></div>') +
      _SH.card("Name & Username", '<p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Full Name</p>' + _SH.input("Your full name", "settingsFullName", "text", fullName) +
        '<div style="height:8px;"></div><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Username</p>' + _SH.input("Choose a display name", "settingsUsername", "text", name) +
        '<div style="margin-top:10px;">' + _SH.btn("Update Profile", "updateProfile()", "rgba(14,165,233,0.8)") + _SH.statusSpan("settingsProfileStatus") + '</div>') +
      _SH.card("Email", '<p style="color:#64748b;font-size:12px;margin:0 0 8px;font-family:\'Inter\',sans-serif;">' + email + '</p><p style="color:#475569;font-size:11px;margin:0;font-family:\'Inter\',sans-serif;">Email cannot be changed at this time.</p>') +
      _SH.card("Password", _SH.input("Current password", "settingsOldPass", "password") + '<div style="height:8px;"></div>' + _SH.input("New password", "settingsNewPass", "password") + '<div style="height:10px;"></div>' + _SH.btn("Update Password", "settingsChangePassword()", "rgba(14,165,233,0.8)") + _SH.statusSpan("settingsPassStatus")) +
      _SH.card("Two-Factor Authentication", '<div style="display:flex;align-items:center;justify-content:space-between;"><div><span style="color:#e2e8f0;font-size:13px;font-family:\'Inter\',sans-serif;">Two-Factor Authentication</span><p style="color:#64748b;font-size:11px;margin:2px 0 0;font-family:\'Inter\',sans-serif;">Add an extra layer of security</p></div>' + _SH.toggle("settings2FA", false) + '</div>') +
      _SH.card("Connected Accounts", '<div style="display:flex;align-items:center;gap:12px;padding:8px 12px;background:rgba(15,23,42,0.5);border-radius:8px;"><div style="width:32px;height:32px;border-radius:50%;background:#4285F4;display:flex;align-items:center;justify-content:center;color:#fff;font-weight:700;font-size:14px;flex-shrink:0;">G</div><div style="flex:1;"><span style="color:#e2e8f0;font-size:13px;font-family:\'Inter\',sans-serif;">Google</span><p style="color:#64748b;font-size:10px;margin:1px 0 0;font-family:\'Inter\',sans-serif;">Connected</p></div><span style="color:#22c55e;font-size:10px;font-family:\'Inter\',sans-serif;">Γ£ô Linked</span></div>') +
      _SH.card("Active Sessions", '<p style="color:#64748b;font-size:12px;margin:0;font-family:\'Inter\',sans-serif;">1 active session (current device)</p>') +
      _SH.card("Login History", '<div style="color:#64748b;font-size:12px;font-family:\'Inter\',sans-serif;"><div style="display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid rgba(255,255,255,0.04);"><span>Current session</span><span style="color:#475569;">Just now</span></div><p style="margin-top:8px;color:#475569;font-size:11px;">Full login history will appear here as you use ValleyMind.</p></div>') +
      _SH.card("Devices", '<div style="display:flex;align-items:center;gap:12px;padding:8px 12px;background:rgba(15,23,42,0.5);border-radius:8px;"><div style="flex:1;"><span style="color:#e2e8f0;font-size:13px;font-family:\'Inter\',sans-serif;">Current Device</span><p style="color:#64748b;font-size:10px;margin:1px 0 0;font-family:\'Inter\',sans-serif;">Active now</p></div><span style="color:#22c55e;font-size:10px;font-family:\'Inter\',sans-serif;">Current</span></div>');
  }).catch(function () {
    container.innerHTML = _SH.sectionHeader("Account") + '<p style="color:#64748b;">Could not load profile.</p>';
  });
}

function settingsAvatarUpload(input) {
  var file = input.files && input.files[0];
  input.value = "";
  if (!file) return;
  var status = document.getElementById("settingsAvatarStatus");
  if (status) status.textContent = "ReadingΓÇª";
  var reader = new FileReader();
  reader.onload = function (e) {
    var img = new Image();
    img.onload = function () {
      var MAX = 256;
      var scale = Math.min(1, MAX / Math.max(img.width, img.height));
      var w = Math.max(1, Math.round(img.width * scale));
      var h = Math.max(1, Math.round(img.height * scale));
      var canvas = document.createElement("canvas");
      canvas.width = w; canvas.height = h;
      canvas.getContext("2d").drawImage(img, 0, 0, w, h);
      var dataUrl = canvas.toDataURL("image/jpeg", 0.85);
      if (status) status.textContent = "UploadingΓÇª";
      apiFetch("/api/settings/profile", {
        method: "PUT", credentials: "include",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ picture: dataUrl })
      }).then(function (r) { return r.json(); }).then(function (d) {
        _showSaved();
        if (status) status.textContent = d.status === "success" ? "Photo updated!" : "Failed";
        setTimeout(function () { if (status) status.textContent = ""; }, 2500);
        var sidebarAvatar = document.getElementById("sidebarAvatarLetter");
        if (sidebarAvatar && dataUrl) sidebarAvatar.style.backgroundImage = "url('" + dataUrl + "')";
      }).catch(function () { if (status) status.textContent = "Connection error"; });
    };
    img.src = e.target.result;
  };
  reader.readAsDataURL(file);
}

function settingsChangePassword() {
  var oldPass = _getVal("settingsOldPass");
  var newPass = _getVal("settingsNewPass");
  var status = document.getElementById("settingsPassStatus");
  if (!oldPass || !newPass) { if (status) status.textContent = "Fill in both fields."; return; }
  if (newPass.length < 4) { if (status) status.textContent = "Password must be 4+ characters."; return; }
  apiFetch("/auth/change-password", {
    method: "POST", credentials: "include",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ current_password: oldPass, new_password: newPass })
  }).then(function (r) { return r.json(); }).then(function (d) {
    if (status) status.textContent = d.status === "success" ? "Password updated!" : d.message || "Failed.";
    if (d.status === "success") { document.getElementById("settingsOldPass").value = ""; document.getElementById("settingsNewPass").value = ""; }
  }).catch(function () { if (status) status.textContent = "Connection error."; });
}

function updateProfile() {
  var username = _getVal("settingsUsername");
  var fullName = _getVal("settingsFullName");
  var payload = {};
  if (username) payload.username = username;
  if (fullName) payload.full_name = fullName;
  apiFetch("/api/settings/profile", {
    method: "PUT", credentials: "include",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(payload)
  }).then(function (r) { return r.json(); }).then(function (d) {
    var el = document.getElementById("settingsProfileStatus");
    if (el) el.textContent = d.status === "success" ? "Profile updated!" : (d.message || "Error");
    if (d.status === "success") {
      _showSaved();
      var sidebarName = document.getElementById("sidebarUserName");
      if (sidebarName) sidebarName.textContent = fullName || username || sidebarName.textContent;
    }
    setTimeout(function () { if (el) el.textContent = ""; }, 2500);
  }).catch(function () { var el = document.getElementById("settingsProfileStatus"); if (el) el.textContent = "Connection error"; });
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// INTERESTS & GOALS
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

var INTEREST_OPTIONS = [
  "Technology", "AI & Machine Learning", "Programming", "Design", "Video Editing", "Photography",
  "Music & Audio", "Gaming", "Business & Startups", "Marketing", "Education", "Science",
  "Health & Fitness", "Travel", "Finance", "News & Politics", "Fashion", "Sports", "Art & Creativity",
  "Movies & TV", "Books & Reading", "Podcasts", "Space", "Psychology",
];

function renderInterestsSection(container) {
  container.innerHTML = _SH.sectionHeader("Interests & Goals", "Tell ValleyMind what you care about ΓÇö it personalizes recommendations, suggestions and answers") + '<p style="color:#64748b;">Loading...</p>';
  settingsApiGet("interests").then(function (d) {
    var data = d.data || {};
    _interestTags = data.tags || [];
    _interestGoals = data.goals || [];
    var tags = data.tags || [];
    var goals = data.goals || [];
    var chips = INTEREST_OPTIONS.map(function (opt) {
      var active = tags.indexOf(opt) !== -1;
      return '<span onclick="toggleInterest(\'' + opt.replace(/'/g, "\\'") + '\')" id="int_' + opt.replace(/[^a-zA-Z0-9]/g, "_") + '" style="display:inline-block;background:' + (active ? "rgba(0,212,255,0.15)" : "rgba(255,255,255,0.04)") + ';color:' + (active ? "#00d4ff" : "#64748b") + ';border:1px solid ' + (active ? "rgba(0,212,255,0.3)" : "rgba(255,255,255,0.08)") + ';border-radius:999px;padding:6px 14px;font-size:12px;cursor:pointer;transition:all 0.15s;font-family:\'Inter\',sans-serif;">' + opt + '</span>';
    }).join("");
    container.innerHTML = _SH.sectionHeader("Interests & Goals", "Tell ValleyMind what you care about ΓÇö it personalizes recommendations, suggestions and answers") +
      _SH.card("Interests", '<div style="display:flex;flex-wrap:wrap;gap:8px;">' + chips + '</div>' +
        '<div style="height:10px;"></div>' + _SH.input("Add another interestΓÇª", "newInterestInput") +
        '<div style="margin-top:8px;">' + _SH.btn("Add Interest", "addInterest()") + '</div>') +
      _SH.card("Goals", '<p style="color:#94a3b8;font-size:10px;margin:0 0 6px;">Your goals</p>' +
        (goals.length ? goals.map(function (g, i) {
          return '<div style="display:flex;align-items:center;gap:8px;padding:8px 10px;background:rgba(15,23,42,0.5);border-radius:8px;margin-bottom:6px;"><span style="color:#00d4ff;">&#9830;</span><span style="color:#e2e8f0;font-size:13px;flex:1;">' + g + '</span><button onclick="removeGoal(' + i + ')" style="background:none;border:none;color:#ef4444;cursor:pointer;font-size:13px;">&times;</button></div>';
        }).join("") : '<p style="color:#475569;font-size:12px;">No goals yet. Add a goal below.</p>') +
        '<div style="height:8px;"></div>' + _SH.input("Add a goalΓÇª", "newGoalInput") +
        '<div style="margin-top:8px;">' + _SH.btn("Add Goal", "addGoal()") + '</div>') +
      '<div style="margin-top:4px;">' + _SH.btn("Save Interests & Goals", "saveInterests()", "rgba(0,212,255,0.8)") + _SH.statusSpan("interestsStatus") + '</div>';
  }).catch(function () { container.innerHTML = _SH.sectionHeader("Interests & Goals") + '<p style="color:#64748b;">Could not load interests.</p>'; });
}

var _interestTags = [];
var _interestGoals = [];

function toggleInterest(opt) {
  var id = "int_" + opt.replace(/[^a-zA-Z0-9]/g, "_");
  var el = document.getElementById(id);
  if (!el) return;
  var idx = _interestTags.indexOf(opt);
  if (idx === -1) {
    _interestTags.push(opt);
    el.style.background = "rgba(0,212,255,0.15)"; el.style.color = "#00d4ff"; el.style.borderColor = "rgba(0,212,255,0.3)";
  } else {
    _interestTags.splice(idx, 1);
    el.style.background = "rgba(255,255,255,0.04)"; el.style.color = "#64748b"; el.style.borderColor = "rgba(255,255,255,0.08)";
  }
}

function addInterest() {
  var val = _getVal("newInterestInput").trim();
  if (!val || _interestTags.indexOf(val) !== -1) return;
  _interestTags.push(val);
  renderSettingsContent("interests");
}

function addGoal() {
  var val = _getVal("newGoalInput").trim();
  if (!val) return;
  _interestGoals.push(val);
  renderSettingsContent("interests");
}

function removeGoal(i) {
  _interestGoals.splice(i, 1);
  renderSettingsContent("interests");
}

function saveInterests() {
  _saveSettingsAndShow("interests", { tags: _interestTags, goals: _interestGoals }, "interestsStatus");
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// ACCESSIBILITY
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderAccessibilitySection(container) {
  container.innerHTML = _SH.sectionHeader("Accessibility", "Make ValleyMind work the way you need it to");
  settingsApiGet("accessibility").then(function (d) {
    var data = d.data || {};
    container.innerHTML = _SH.sectionHeader("Accessibility", "Make ValleyMind work the way you need it to") +
      _SH.card("Display & Motion", '<div style="display:flex;flex-direction:column;">' +
        _SH.row("Reduce Animations", _SH.toggle("accReducedMotion", data.reduced_motion === true), "Minimize motion for focus and comfort") +
        _SH.row("High Contrast", _SH.toggle("accHighContrast", data.high_contrast === true), "Stronger contrast for easier reading") +
        _SH.row("Larger Fonts", _SH.toggle("accLargeFonts", data.large_fonts === true), "Default to a larger font size") +
        _SH.row("Screen Reader Optimized", _SH.toggle("accScreenReader", data.screen_reader === true), "Announce important state changes") + '</div>') +
      _SH.card("Interaction", '<div style="display:flex;flex-direction:column;">' +
        _SH.row("Keyboard Shortcuts", _SH.toggle("accKeyboard", data.keyboard_shortcuts !== false), "Enable all keyboard shortcuts") +
        _SH.row("Sticky Buttons", _SH.toggle("accSticky", data.sticky_buttons === true), "Keep action buttons always visible") + '</div>') +
      _SH.card("Text & Reading", '<div style="display:flex;gap:10px;"><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Line Spacing</p>' + _SH.select(["Tight", "Normal", "Relaxed", "Wide"], "accLineSpacing", data.line_spacing) + '</div><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Contrast Theme</p>' + _SH.select(["Standard", "High", "Amoled", "Sepia"], "accContrastTheme", data.contrast_theme) + '</div></div>') +
      '<div style="margin-top:4px;">' + _SH.btn("Save Accessibility Settings", "saveAccessibility()", "rgba(0,212,255,0.8)") + _SH.statusSpan("accStatus") + '</div>';
  }).catch(function () { container.innerHTML = _SH.sectionHeader("Accessibility") + '<p style="color:#64748b;">Could not load accessibility settings.</p>'; });
}

function saveAccessibility() {
  _saveSettingsAndShow("accessibility", {
    reduced_motion: _getChecked("accReducedMotion"), high_contrast: _getChecked("accHighContrast"),
    large_fonts: _getChecked("accLargeFonts"), screen_reader: _getChecked("accScreenReader"),
    keyboard_shortcuts: _getChecked("accKeyboard"), sticky_buttons: _getChecked("accSticky"),
    line_spacing: _getVal("accLineSpacing"), contrast_theme: _getVal("accContrastTheme"),
  }, "accStatus");
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// SECURITY
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderSecuritySection(container) {
  container.innerHTML = _SH.sectionHeader("Security", "Manage your account security") +
    _SH.card("Change Password", _SH.input("Current password", "secOldPass", "password") + '<div style="height:8px;"></div>' + _SH.input("New password", "secNewPass", "password") + '<div style="height:8px;"></div>' + _SH.input("Confirm new password", "secNewPass2", "password") + '<div style="height:10px;"></div>' + _SH.btn("Update Password", "securityChangePassword()", "rgba(0,212,255,0.8)") + _SH.statusSpan("secPassStatus")) +
    _SH.card("Two-Factor Authentication", '<div style="display:flex;flex-direction:column;">' +
      _SH.row("Two-Factor Authentication", _SH.toggle("sec2FA", false), "Add an extra layer of security to your account") +
      _SH.row("Require Re-login After Inactivity", _SH.toggle("secRelogin", true), "Ask for your password after 30 minutes of inactivity") + '</div>') +
    _SH.card("Sessions", '<div style="display:flex;align-items:center;gap:12px;padding:8px 12px;background:rgba(15,23,42,0.5);border-radius:8px;"><div style="flex:1;"><span style="color:#e2e8f0;font-size:13px;">Current Device</span><p style="color:#64748b;font-size:10px;margin:1px 0 0;">Active now</p></div><span style="color:#22c55e;font-size:10px;">Current</span></div>' +
      '<div style="margin-top:10px;">' + _SH.btn("Sign Out of Other Sessions", "secSignOutOthers()") + _SH.statusSpan("secSessionStatus") + '</div>') +
    _SH.card("Danger Zone", '<p style="color:#ef4444;font-size:11px;margin:0 0 10px;">Permanently delete your account and all data. This cannot be undone.</p>' + _SH.btn("Delete Account", "confirmDeleteAccount()", "rgba(239,68,68,0.9)"));
}

function securityChangePassword() {
  var oldPass = _getVal("secOldPass");
  var newPass = _getVal("secNewPass");
  var confirmPass = _getVal("secNewPass2");
  var status = document.getElementById("secPassStatus");
  if (!oldPass || !newPass) { if (status) status.textContent = "Fill in both fields."; return; }
  if (newPass.length < 4) { if (status) status.textContent = "Password must be 4+ characters."; return; }
  if (newPass !== confirmPass) { if (status) status.textContent = "New passwords do not match."; return; }
  apiFetch("/auth/change-password", {
    method: "POST", credentials: "include",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ current_password: oldPass, new_password: newPass })
  }).then(function (r) { return r.json(); }).then(function (d) {
    if (status) status.textContent = d.status === "success" ? "Password updated!" : d.message || "Failed.";
    if (d.status === "success") {
      _showSaved();
      ["secOldPass", "secNewPass", "secNewPass2"].forEach(function (id) { var el = document.getElementById(id); if (el) el.value = ""; });
    }
  }).catch(function () { if (status) status.textContent = "Connection error."; });
}

function secSignOutOthers() {
  var status = document.getElementById("secSessionStatus");
  if (status) status.textContent = "Signing out other sessionsΓÇª";
  apiFetch("/auth/signout-others", { method: "POST", credentials: "include", headers: authHeaders() })
    .then(function (r) { return r.json(); }).then(function (d) {
      if (status) status.textContent = d.status === "success" ? "Other sessions signed out." : (d.message || "Failed.");
    }).catch(function () { if (status) status.textContent = "Connection error."; });
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// CONNECTED ACCOUNTS
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderConnectedSection(container) {
  container.innerHTML = _SH.sectionHeader("Connected Accounts", "Link accounts to sign in faster and sync content");
  apiFetch("/api/settings/profile", { credentials: "include", headers: authHeaders() }).then(function (r) { return r.json(); }).then(function (d) {
    var p = d.profile || {};
    var authMethod = p.auth_method || "";
    var googleConnected = authMethod === "google";
    var accountRow = function (name, connected, initials, color) {
      return '<div style="display:flex;align-items:center;gap:12px;padding:12px 14px;background:rgba(15,23,42,0.5);border-radius:8px;margin-bottom:6px;">' +
        '<div style="width:34px;height:34px;border-radius:50%;background:' + color + ';display:flex;align-items:center;justify-content:center;color:#fff;font-weight:700;font-size:13px;flex-shrink:0;">' + initials + '</div>' +
        '<div style="flex:1;"><span style="color:#e2e8f0;font-size:13px;font-family:\'Inter\',sans-serif;">' + name + '</span>' +
        '<p style="color:#64748b;font-size:10px;margin:1px 0 0;font-family:\'Inter\',sans-serif;">' + (connected ? "Connected" : "Not connected") + '</p></div>' +
        (connected
          ? '<span style="color:#22c55e;font-size:10px;font-family:\'Inter\',sans-serif;">Γ£ô Linked</span>'
          : _SH.btn("Connect", "showComingSoon('Connect " + name + "')")) + '</div>';
    };
    container.innerHTML = _SH.sectionHeader("Connected Accounts", "Link accounts to sign in faster and sync content") +
      _SH.card("Sign-in Methods", accountRow("Google", googleConnected, "G", "#4285F4") + accountRow("GitHub", false, "GH", "#24292E") + accountRow("Apple", false, "", "#333")) +
      _SH.card("Synced Services", '<p style="color:#64748b;font-size:12px;margin:0;">Google Drive, Dropbox, OneDrive, and more integrations are available under Integrations. Cross-account sync is coming soon.</p>');
  }).catch(function () {
    container.innerHTML = _SH.sectionHeader("Connected Accounts") + '<p style="color:#64748b;">Could not load connected accounts.</p>';
  });
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// TUTORIALS & HELP
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderTutorialsSection(container) {
  var guideList = (window.VM_GUIDES || []).map(function (g) {
    var seen = window.vmGuideSeen ? vmGuideSeen(g.key) : false;
    return '<div style="display:flex;align-items:center;gap:12px;padding:12px 14px;background:rgba(15,23,42,0.5);border:1px solid rgba(255,255,255,0.06);border-radius:10px;margin-bottom:6px;">' +
      '<div style="width:34px;height:34px;border-radius:10px;background:rgba(0,212,255,0.1);display:flex;align-items:center;justify-content:center;color:#00d4ff;flex-shrink:0;"><span class="material-icons" style="font-size:17px;">' + (g.icon || "info") + '</span></div>' +
      '<div style="flex:1;min-width:0;"><span style="color:#e2e8f0;font-size:13px;font-weight:600;display:block;font-family:\'Inter\',sans-serif;">' + g.title + '</span>' +
      '<span style="color:' + (seen ? "#22c55e" : "#64748b") + ';font-size:11px;">' + (seen ? "Completed" : "Not watched yet") + '</span></div>' +
      '<button onclick="vmGuideForce(\'' + g.key + '\');vmHelpCenter.close()" style="border:1px solid rgba(0,212,255,0.35);background:rgba(0,212,255,0.1);color:#00d4ff;border-radius:8px;padding:6px 12px;cursor:pointer;font-size:11px;font-weight:700;font-family:\'Inter\',sans-serif;">Replay</button>' +
      '</div>';
  }).join("");
  container.innerHTML = _SH.sectionHeader("Tutorials & Help", "Replay walkthroughs or open the Help & Learning Center") +
    _SH.card("Feature Walkthroughs", guideList) +
    _SH.card("Actions", '<div style="display:flex;flex-wrap:wrap;gap:8px;">' +
      _SH.btn("Open Help & Learning Center", "vmHelpCenter.open();closeSettings()", "rgba(0,212,255,0.8)") +
      _SH.btn("Replay Chat Guide", "vmGuideForce('chat')", "rgba(0,212,255,0.8)") +
      _SH.btn("Replay Studio Guide", "vmGuideForce('studio')") +
      _SH.btn("Reset All Tutorials", "resetTutorials()", "rgba(239,68,68,0.15)") + _SH.statusSpan("tutorialStatus") + '</div>') +
    _SH.card("How It Works", '<p style="color:#94a3b8;font-size:12px;line-height:1.6;margin:0;font-family:\'Inter\',sans-serif;">Each feature shows a short introduction the first time you open it. Once you\'ve seen a walkthrough it won\'t repeat ΓÇö you can replay any of them here at any time.</p>');
}

function resetTutorials() {
  var status = document.getElementById("tutorialStatus");
  if (!confirm("Reset all tutorials? Every feature walkthrough will show again the next time you open it.")) return;
  if (window.vmGuideReset) vmGuideReset();
  if (status) { status.textContent = "Tutorials reset ΓÇö they'll show again as you explore."; setTimeout(function () { status.textContent = ""; }, 3500); }
  renderSettingsContent("tutorials");
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// MEMORY
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

var MEMORY_FIELDS = [
  { key: "about_me", label: "About Me" },
  { key: "my_goals", label: "My Goals" },
  { key: "current_projects", label: "Current Projects" },
  { key: "long_term_vision", label: "Long-Term Vision" },
  { key: "skills", label: "Skills" },
  { key: "interests", label: "Interests" },
  { key: "preferred_communication_style", label: "Preferred Communication Style" },
  { key: "always_remember", label: "Always Remember" },
  { key: "never_remember", label: "Never Remember" },
];

function renderMemorySection(container) {
  container.innerHTML = _SH.sectionHeader("Memory", "Tell ValleyMind about yourself") + '<p style="color:#64748b;">Loading...</p>';
  apiFetch("/api/settings/memory-fields", { credentials: "include", headers: authHeaders() })
    .then(function (r) { return r.json(); })
    .then(function (d) {
      var data = d.fields || {};
      var fieldsHtml = MEMORY_FIELDS.map(function (f) {
        var val = data[f.key] || "";
        return '<div style="margin-bottom:14px;"><p style="color:#94a3b8;font-size:11px;margin:0 0 6px;font-family:\'Inter\',sans-serif;">' + f.label + '</p>' +
          _SH.textarea("Tell ValleyMind about " + f.label.toLowerCase() + "...", "mem_" + f.key, val) + '</div>';
      }).join("");
      container.innerHTML = _SH.sectionHeader("Memory", "Tell ValleyMind about yourself ΓÇö every update is saved to long-term memory") +
        _SH.card("Your Personal Context", fieldsHtml + '<div style="margin-top:8px;">' + _SH.btn("Save All Memory Fields", "saveAllMemoryFields()", "rgba(0,212,255,0.8)") + _SH.statusSpan("memSaveStatus") + '</div>') +
        _SH.card("Memory Tools", '<div style="display:flex;flex-wrap:wrap;gap:8px;">' +
          _SH.btn("Memory Timeline", "showMemoryTimeline()") +
          _SH.btn("Memory Review", "showMemoryReview()") +
          _SH.btn("Import Memory", "showComingSoon('Memory Import')") +
          _SH.btn("Export Memory", "exportMemory()") +
          '</div><div id="memoryTimelineContainer" style="margin-top:12px;"></div>');
    })
    .catch(function () { container.innerHTML = _SH.sectionHeader("Memory") + '<p style="color:#64748b;">Could not load memory fields.</p>'; });
}

function saveAllMemoryFields() {
  var data = {};
  MEMORY_FIELDS.forEach(function (f) { var val = _getVal("mem_" + f.key); if (val) data[f.key] = val; });
  apiFetch("/api/settings/memory-fields", { method: "PUT", credentials: "include", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(data) })
    .then(function (r) { return r.json(); }).then(function (d) {
      _showSaved();
      var el = document.getElementById("memSaveStatus");
      if (el) { el.textContent = d.status === "success" ? "Memory updated!" : "Error"; setTimeout(function () { el.textContent = ""; }, 3000); }
    }).catch(function () { var el = document.getElementById("memSaveStatus"); if (el) { el.textContent = "Connection error"; setTimeout(function () { el.textContent = ""; }, 2500); } });
}

function showMemoryTimeline() {
  var container = document.getElementById("memoryTimelineContainer");
  if (!container) return;
  container.innerHTML = '<div style="padding:12px;background:rgba(15,23,42,0.5);border-radius:8px;margin-top:8px;"><p style="color:#94a3b8;font-size:11px;">Loading timeline...</p></div>';
  apiFetch("/api/settings/memory-timeline", { credentials: "include", headers: authHeaders() })
    .then(function (r) { return r.json(); }).then(function (d) {
      var entries = d.entries || [];
      if (entries.length === 0) { container.innerHTML = '<div style="padding:12px;background:rgba(15,23,42,0.5);border-radius:8px;margin-top:8px;"><p style="color:#64748b;font-size:11px;">No memory entries yet.</p></div>'; return; }
      var html = '<div style="padding:12px;background:rgba(15,23,42,0.5);border-radius:8px;margin-top:8px;max-height:200px;overflow-y:auto;">';
      entries.forEach(function (e) { html += '<div style="display:flex;gap:8px;padding:6px 0;border-bottom:1px solid rgba(255,255,255,0.04);"><span style="color:#00d4ff;font-size:10px;min-width:60px;">' + e.type + '</span><span style="color:#e2e8f0;font-size:11px;"><strong>' + e.key + '</strong>: ' + e.value + '</span></div>'; });
      html += '</div>';
      container.innerHTML = html;
    }).catch(function () { container.innerHTML = '<div style="padding:12px;background:rgba(15,23,42,0.5);border-radius:8px;margin-top:8px;"><p style="color:#ef4444;font-size:11px;">Failed to load.</p></div>'; });
}

function showMemoryReview() {
  var container = document.getElementById("memoryTimelineContainer");
  if (!container) return;
  apiFetch("/api/settings/memory-fields", { credentials: "include", headers: authHeaders() })
    .then(function (r) { return r.json(); }).then(function (d) {
      var data = d.fields || {};
      var count = Object.keys(data).filter(function (k) { return data[k]; }).length;
      container.innerHTML = '<div style="padding:12px;background:rgba(15,23,42,0.5);border-radius:8px;margin-top:8px;"><p style="color:#94a3b8;font-size:11px;">Memory Review</p><p style="color:#e2e8f0;font-size:13px;">You have ' + _pluralize(count, "memory field") + ' saved.</p><p style="color:#64748b;font-size:11px;">Open the Memory section to review each field.</p></div>';
    }).catch(function () { container.innerHTML = '<div style="padding:12px;background:rgba(15,23,42,0.5);border-radius:8px;margin-top:8px;"><p style="color:#ef4444;font-size:11px;">Failed to load.</p></div>'; });
}

function exportMemory() {
  apiFetch("/api/settings/memory-fields", { credentials: "include", headers: authHeaders() })
    .then(function (r) { return r.json(); }).then(function (d) {
      var blob = new Blob([JSON.stringify(d.fields || {}, null, 2)], { type: "application/json" });
      var url = URL.createObjectURL(blob);
      var a = document.createElement("a"); a.href = url; a.download = "valleymind-memory.json"; a.click();
      URL.revokeObjectURL(url);
    }).catch(function () { alert("Could not export memory."); });
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// PROJECTS
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderProjectsSection(container) {
  container.innerHTML = _SH.sectionHeader("Projects", "Save projects so ValleyMind has context about your work");
  apiFetch("/api/settings/projects", { credentials: "include", headers: authHeaders() })
    .then(function (r) { return r.json(); }).then(function (d) { renderProjectList(container, d.projects || []); })
    .catch(function () { renderProjectList(container, []); });
}

function renderProjectList(container, projects) {
  var listHtml = projects.length > 0 ? projects.map(function (p) {
    var sc = { active: "#22c55e", archived: "#64748b", completed: "#00d4ff" }[p.status] || "#64748b";
    return '<div style="display:flex;align-items:center;justify-content:space-between;padding:12px 14px;background:rgba(15,23,42,0.5);border-radius:8px;margin-bottom:6px;"><div style="flex:1;"><span style="color:#e2e8f0;font-size:13px;font-weight:600;font-family:\'Inter\',sans-serif;">' + (p.name || "Untitled") + '</span>' + (p.description ? '<p style="color:#64748b;font-size:11px;margin:2px 0 0;">' + p.description.slice(0, 80) + '</p>' : '') + '</div><div style="display:flex;align-items:center;gap:8px;"><span style="color:' + sc + ';font-size:10px;text-transform:uppercase;">' + p.status + '</span><button onclick="deleteProject(\'' + p.id + '\')" style="background:none;border:none;color:#ef4444;cursor:pointer;font-size:14px;padding:4px;">&times;</button></div></div>';
  }).join("") : '<p style="color:#475569;font-size:12px;">No projects yet.</p>';

  container.innerHTML = _SH.sectionHeader("Projects", "Save projects so ValleyMind has context about your work") +
    _SH.card("New Project", _SH.input("Project name", "projName") + '<div style="height:8px;"></div>' + _SH.textarea("Description (optional)", "projDesc") + '<div style="height:8px;"></div>' +
      '<div style="display:flex;gap:8px;"><div style="flex:1;">' + _SH.input("Goal", "projGoal") + '</div><div style="flex:1;">' + _SH.input("Deadline (optional)", "projDeadline") + '</div></div>' +
      '<div style="margin-top:10px;display:flex;gap:8px;">' + _SH.btn("Save Project", "saveProject()", "rgba(0,212,255,0.8)") + '<span style="margin:auto 0;font-size:11px;color:#94a3b8;" id="projStatus"></span></div>') +
    _SH.card("Project Library", listHtml);
}

function saveProject() {
  var name = _getVal("projName");
  var status = document.getElementById("projStatus");
  if (!name) { if (status) status.textContent = "Project name required."; return; }
  apiFetch("/api/settings/projects", {
    method: "POST", credentials: "include",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ name: name, description: _getVal("projDesc"), goal: _getVal("projGoal"), deadline: _getVal("projDeadline"), status: "active" })
  }).then(function (r) { return r.json(); }).then(function (d) {
    _showSaved();
    if (status) status.textContent = "Saved!";
    document.getElementById("projName").value = ""; document.getElementById("projDesc").value = "";
    document.getElementById("projGoal").value = ""; document.getElementById("projDeadline").value = "";
    renderSettingsContent("projects");
    setTimeout(function () { if (status) status.textContent = ""; }, 2500);
  }).catch(function () { if (status) status.textContent = "Connection error"; });
}

function deleteProject(pid) {
  if (!confirm("Delete this project?")) return;
  apiFetch("/api/settings/projects/" + pid, { method: "DELETE", credentials: "include", headers: authHeaders() })
    .then(function (r) { return r.json(); }).then(function () { _showSaved(); renderSettingsContent("projects"); })
    .catch(function () { alert("Failed to delete."); });
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// CREATOR PROFILE
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderCreatorSection(container) {
  container.innerHTML = _SH.sectionHeader("Creator Profile", "Configure your creative identity ΓÇö used automatically for content generation");
  settingsApiGet("creator").then(function (d) {
    var data = d.data || {};
    container.innerHTML = _SH.sectionHeader("Creator Profile", "Configure your creative identity") +
      _SH.card("Primary Goal & Niche", '<div style="display:flex;gap:10px;"><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Primary Goal</p>' + _SH.select(["Grow YouTube", "Build a Business", "Learn Programming", "Graphic Design", "Marketing", "Student", "Personal Productivity", "Other"], "creatorGoal", data.goal) + '</div><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Niche</p>' + _SH.input("Your niche", "creatorNiche", "text", data.niche) + '</div></div>') +
      _SH.card("Platforms", '<div style="display:flex;flex-wrap:wrap;gap:6px;" id="creatorPlatformsContainer">' + ["YouTube", "TikTok", "Instagram", "Facebook", "LinkedIn", "X (Twitter)", "Snapchat", "Pinterest"].map(function (p) {
        var active = (data.platforms || []).indexOf(p) !== -1;
        return '<span onclick="toggleCreatorPlatform(\'' + p + '\')" id="cplat_' + p.replace(/[^a-zA-Z0-9]/g, "_") + '" style="display:inline-block;background:' + (active ? "rgba(0,212,255,0.15)" : "rgba(255,255,255,0.04)") + ';color:' + (active ? "#00d4ff" : "#64748b") + ';border:1px solid ' + (active ? "rgba(0,212,255,0.3)" : "rgba(255,255,255,0.08)") + ';border-radius:6px;padding:4px 10px;font-size:11px;cursor:pointer;transition:all 0.15s;">' + p + '</span>';
      }).join("") + '</div>') +
      _SH.card("Content & Editing", '<div style="display:flex;gap:10px;"><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Content Style</p>' + _SH.select(["Educational", "Funny", "Storytelling", "Documentary", "Cinematic", "Gaming", "Tech", "Business", "Lifestyle", "Motivation"], "creatorContentStyle", data.content_style) + '</div><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Editing Style</p>' + _SH.select(["Fast-paced", "Minimal", "Cinematic", "Documentary", "Shorts/Reels", "Podcast", "Vlog"], "creatorEditStyle", data.editing_style) + '</div></div>') +
      _SH.card("Brand Identity", '<div style="display:flex;gap:10px;"><div style="flex:1;">' + _SH.input("Brand Name", "brandName", "text", data.brand_name) + '</div><div style="width:40px;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Color</p>' + _SH.colorPicker("brandColor", data.brand_color || "#00d4ff") + '</div></div>' +
        '<div style="height:8px;"></div><div style="display:flex;gap:10px;"><div style="flex:1;">' + _SH.input("Intro (optional)", "brandIntro", "text", data.intro) + '</div><div style="flex:1;">' + _SH.input("Outro (optional)", "brandOutro", "text", data.outro) + '</div></div>' +
        '<div style="height:8px;"></div><div style="display:flex;gap:10px;"><div style="flex:1;">' + _SH.input("Watermark text", "brandWatermark", "text", data.watermark) + '</div><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Font</p>' + _SH.select(["Inter", "Space Grotesk", "Roboto", "Poppins", "Playfair Display", "Monospace"], "brandFont", data.font) + '</div></div>') +
      _SH.card("Preferred AI Personality", _SH.select(["Professional", "Friendly", "Creative", "Technical", "Funny"], "creatorPersonality", data.personality)) +
      '<div style="margin-top:4px;">' + _SH.btn("Save Creator Profile", "saveCreatorProfile()", "rgba(0,212,255,0.8)") + _SH.statusSpan("creatorStatus") + '</div>';
  }).catch(function () { container.innerHTML = _SH.sectionHeader("Creator Profile") + '<p style="color:#64748b;">Could not load creator settings.</p>'; });
}

var _creatorPlatforms = [];
function toggleCreatorPlatform(platform) {
  var id = "cplat_" + platform.replace(/[^a-zA-Z0-9]/g, "_");
  var el = document.getElementById(id);
  if (!el) return;
  var idx = _creatorPlatforms.indexOf(platform);
  if (idx === -1) {
    _creatorPlatforms.push(platform);
    el.style.background = "rgba(0,212,255,0.15)"; el.style.color = "#00d4ff"; el.style.borderColor = "rgba(0,212,255,0.3)";
  } else {
    _creatorPlatforms.splice(idx, 1);
    el.style.background = "rgba(255,255,255,0.04)"; el.style.color = "#64748b"; el.style.borderColor = "rgba(255,255,255,0.08)";
  }
}

function saveCreatorProfile() {
  _saveSettingsAndShow("creator", {
    goal: _getVal("creatorGoal"), niche: _getVal("creatorNiche"), platforms: _creatorPlatforms,
    content_style: _getVal("creatorContentStyle"), editing_style: _getVal("creatorEditStyle"),
    brand_name: _getVal("brandName"), brand_color: _getVal("brandColor"),
    intro: _getVal("brandIntro"), outro: _getVal("brandOutro"), watermark: _getVal("brandWatermark"),
    font: _getVal("brandFont"), personality: _getVal("creatorPersonality"),
  }, "creatorStatus");
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// AI PREFERENCES
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

// "Complete your ValleyMind preferences" entry card for existing users. It opens
// the SAME wizard component /static/onboarding.js uses for first-run signups, so
// everything reads and writes the one shared Preferences + Language & Region +
// Culture storage. Purely advisory: hidden once a setup field is filled or the
// user taps "Not now" (session-scoped).
function _prefSetupBanner(data) {
  try {
    if (sessionStorage.getItem("vm_pref_setup_dismissed")) return "";
  } catch (_) {}
  var has = data.communication_style || data.communication_note || data.use_cases ||
    data.use_cases_other || data.custom_preference || data.voice_style;
  if (has) return "";
  return '<div style="display:flex;align-items:center;gap:14px;justify-content:space-between;flex-wrap:wrap;background:linear-gradient(135deg,rgba(0,212,255,0.08),rgba(14,165,233,0.04));border:1px solid rgba(0,212,255,0.22);border-radius:12px;padding:16px 18px;margin-bottom:16px;">' +
    '<div style="flex:1;min-width:220px;">' +
      '<div style="color:#f1f5f9;font-size:13.5px;font-weight:700;font-family:\'Inter\',sans-serif;">Complete your ValleyMind preferences</div>' +
      '<p style="color:#94a3b8;font-size:12px;margin:4px 0 0;font-family:\'Inter\',sans-serif;">A short guided setup ΓÇö language, communication style, and how you like to work. Quick and skippable; change anything later.</p>' +
    '</div>' +
    '<div style="display:flex;gap:8px;flex-wrap:wrap;">' +
      '<button onclick="openPreferencesSetup({source:\'settings\'})" style="border:none;border-radius:8px;background:#00d4ff;color:#003642;font-weight:700;padding:9px 16px;cursor:pointer;font-size:12px;font-family:\'Inter\',sans-serif;">Set preferences</button>' +
      '<button onclick="dismissPreferenceSetupBanner()" style="border:1px solid rgba(255,255,255,0.12);border-radius:8px;background:transparent;color:#94a3b8;font-weight:600;padding:9px 14px;cursor:pointer;font-size:12px;font-family:\'Inter\',sans-serif;">Not now</button>' +
    '</div>' +
  '</div>';
}

function dismissPreferenceSetupBanner() {
  try { sessionStorage.setItem("vm_pref_setup_dismissed", "1"); } catch (_) {}
  renderSettingsContent("preferences");
}

function renderPreferencesSection(container) {
  container.innerHTML = _SH.sectionHeader("AI Preferences", "Customize how ValleyMind generates responses");
  settingsApiGet("preferences").then(function (d) {
    var data = d.data || {};
    container.innerHTML = _SH.sectionHeader("AI Preferences", "Customize how ValleyMind generates responses") +
      _prefSetupBanner(data) +
      _SH.card("Response Style", '<div style="display:flex;gap:10px;"><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Response Length</p>' + _SH.select(["Short", "Balanced", "Detailed"], "prefResponseLength", data.response_length) + '</div><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Creativity</p>' + _SH.select(["Conservative", "Moderate", "Creative", "Very Creative"], "prefCreativity", data.creativity) + '</div></div><div style="height:10px;"></div><div style="display:flex;gap:10px;"><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Thinking Style</p>' + _SH.select(["Analytical", "Creative", "Balanced"], "prefThinkingStyle", data.thinking_style) + '</div><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Default Language</p>' + _SH.select(CULTURAL_LANGUAGES, "prefLanguage", _effectiveResponseLang(data)) + '</div></div>') +
      _SH.card("Writing & Coding", '<div style="display:flex;gap:10px;"><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Writing Style</p>' + _SH.select(["Professional", "Conversational", "Academic", "Creative", "Technical"], "prefWritingStyle", data.writing_style) + '</div><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Coding Style</p>' + _SH.select(["Minimal", "Explanatory", "Production-ready"], "prefCodingStyle", data.coding_style) + '</div></div>') +
      _SH.card("Media Preferences", '<div style="display:flex;gap:10px;"><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Image Style</p>' + _SH.select(["Standard", "Cinematic", "Artistic", "Realistic", "Anime", "3D Render"], "prefImageStyle", data.image_style) + '</div><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Video Style</p>' + _SH.select(["Standard", "Cinematic", "Animation", "Documentary"], "prefVideoStyle", data.video_style) + '</div></div><div style="height:10px;"></div><div style="display:flex;gap:10px;"><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Voice Style</p>' + _SH.select(["Natural", "Professional", "Friendly", "Energetic"], "prefVoiceStyle", data.voice_style) + '</div><div style="flex:1;display:flex;align-items:flex-end;gap:8px;padding-bottom:4px;"><span style="color:#94a3b8;font-size:11px;">Auto Suggestions</span>' + _SH.toggle("prefAutoSuggest", data.auto_suggestions !== false) + '</div></div>') +
      '<div style="margin-top:4px;">' + _SH.btn("Save AI Preferences", "saveAIPreferences()", "rgba(0,212,255,0.8)") + _SH.statusSpan("prefStatus") + '</div>';
  }).catch(function () { container.innerHTML = _SH.sectionHeader("AI Preferences") + '<p style="color:#64748b;">Could not load preferences.</p>'; });
}

function saveAIPreferences() {
  _saveSettingsAndShow("preferences", {
    response_length: _getVal("prefResponseLength"), creativity: _getVal("prefCreativity"),
    thinking_style: _getVal("prefThinkingStyle"), language: _getVal("prefLanguage"),
    writing_style: _getVal("prefWritingStyle"), coding_style: _getVal("prefCodingStyle"),
    image_style: _getVal("prefImageStyle"), video_style: _getVal("prefVideoStyle"),
    voice_style: _getVal("prefVoiceStyle"), auto_suggestions: _getChecked("prefAutoSuggest"),
  }, "prefStatus");
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// APPEARANCE
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderAppearanceSection(container) {
  container.innerHTML = _SH.sectionHeader("Appearance", "Customize the look and feel of ValleyMind");
  settingsApiGet("appearance").then(function (d) {
    var data = d.data || {};
    // Sync the saved appearance into the live app on open.
    if (window.applyAppearance) window.applyAppearance(data.theme, data.font_size);
    container.innerHTML = _SH.sectionHeader("Appearance", "Customize the look and feel of ValleyMind") +
      _SH.card("Theme & Colors", '<div style="display:flex;gap:10px;"><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Theme</p>' + _SH.select(["Dark", "Light"], "appTheme", data.theme, "if(window.applyAppearance)window.applyAppearance(this.value)") + '</div><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Font Size</p>' + _SH.select(["Small", "Medium", "Large"], "appFontSize", data.font_size, "if(window.applyAppearance)window.applyAppearance(undefined,this.value)") + '</div></div>' +
        '<div style="margin-top:12px;"><p style="color:#94a3b8;font-size:10px;margin:0 0 8px;">Accent Color</p><div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;">' +
        ["#00d4ff", "#22c55e", "#eab308", "#ef4444", "#a855f7", "#ec4899"].map(function (c) {
          var sel = (data.accent_color || "#00d4ff") === c;
          return '<div onclick="setSettingsAccent(\'' + c + '\')" style="width:32px;height:32px;border-radius:50%;background:' + c + ';cursor:pointer;border:2px solid ' + (sel ? "rgba(255,255,255,0.5)" : "transparent") + ';transition:all 0.15s;" onmouseover="this.style.transform=\'scale(1.15)\'" onmouseout="this.style.transform=\'scale(1)\'" id="saccent-' + c.replace("#", "") + '"></div>';
        }).join("") + _SH.colorPicker("appAccentCustom", data.accent_color || "#00d4ff") + '</div></div>') +
      _SH.card("Layout", '<div style="display:flex;gap:10px;"><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Sidebar Style</p>' + _SH.select(["Full", "Icons Only", "Collapsed"], "appSidebar", data.sidebar_style) + '</div><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Chat Bubble Style</p>' + _SH.select(["Modern", "Minimal", "Classic"], "appChatStyle", data.chat_style) + '</div></div>') +
      _SH.card("Accessibility", '<div style="display:flex;flex-direction:column;gap:10px;">' +
        _SH.row("Enable Animations", _SH.toggle("appAnimations", data.animations !== false), "Smooth transitions and effects") +
        _SH.row("Reduced Motion", _SH.toggle("appReducedMotion", data.reduced_motion === true), "Minimize animations for accessibility") +
        _SH.row("High Contrast", _SH.toggle("appHighContrast", data.high_contrast === true), "Increase contrast for readability") + '</div>') +
      '<div style="margin-top:4px;">' + _SH.btn("Save Appearance", "saveAppearance()", "rgba(0,212,255,0.8)") + _SH.statusSpan("appearStatus") + '</div>';
  }).catch(function () { container.innerHTML = _SH.sectionHeader("Appearance") + '<p style="color:#64748b;">Could not load appearance settings.</p>'; });
}

function saveAppearance() {
  var data = {
    theme: _getVal("appTheme"), font_size: _getVal("appFontSize"), accent_color: _getVal("appAccentCustom") || "#00d4ff",
    sidebar_style: _getVal("appSidebar"), chat_style: _getVal("appChatStyle"),
    animations: _getChecked("appAnimations"), reduced_motion: _getChecked("appReducedMotion"), high_contrast: _getChecked("appHighContrast"),
  };
  if (window.applyAppearance) window.applyAppearance(data.theme, data.font_size);
  _saveSettingsAndShow("appearance", data, "appearStatus");
}

function setSettingsAccent(color) {
  document.querySelectorAll("[id^='saccent-']").forEach(function (el) { el.style.borderColor = "transparent"; });
  var el = document.getElementById("saccent-" + color.replace("#", ""));
  if (el) el.style.borderColor = "rgba(255,255,255,0.5)";
  document.getElementById("appAccentCustom").value = color;
  document.documentElement.style.setProperty("--accent-color", color);
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// COMPANION
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// The standalone VRM character has no attached controls any more; every knob
// lives here. All state is owned by static/vrm_companion.js and reached through
// the window.vmVrmCompanion surface, so this section is a pure view + wire-up.

var VM_COMPANION_PERMS = [
  { id: "vision", label: "See the screen" },
  { id: "scroll", label: "Scroll pages" },
  { id: "navigate", label: "Open workspaces" },
  { id: "click", label: "Click buttons" },
  { id: "type", label: "Type into fields" },
];

// ΓöÇΓöÇ Persona voice catalogue ΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇ
// The four speaking personas of the Round Table / companion. Each keeps its own
// independently selectable voice. v58a defaults: Marcus=Joe (Piper),
// Angelina=Kristin (Piper), Elena=LJSpeech (Piper), Companion=Jenny (Edge).
// All seven choices are FREE and playable through /api/tts with the EXACT id the
// user picked. Piper ids synthesise locally (R2/official model fetched on Render);
// Edge ids use edge-tts. Neither path ever calls a paid provider.
//
// `id` is what gets stored; `label` is what the user reads; `server` is the
// full Edge voice name; `piper` is the local model basename.
var VM_PERSONA_VOICES = {
  personas: [
    { key: "marcus", label: "Marcus", defaultVoice: "joe_piper" },
    { key: "elena", label: "Elena", defaultVoice: "ljspeech_piper" },
    { key: "angelina", label: "Angelina", defaultVoice: "kristin_piper" },
    { key: "companion", label: "Companion", defaultVoice: "jenny" },
  ],
  voices: [
    { id: "guy", label: "Guy", gender: "male", server: "en-US-GuyNeural", default: false, preset: "deep" },
    { id: "aria", label: "Aria", gender: "female", server: "en-US-AriaNeural", default: false, preset: "warm" },
    { id: "jenny", label: "Jenny", gender: "female", server: "en-US-JennyNeural", default: false, preset: "bright" },
    { id: "christopher", label: "Christopher", gender: "male", server: "en-US-ChristopherNeural", default: false, preset: "fresh" },
    { id: "joe_piper", label: "Joe (local)", gender: "male", piper: "en_US-joe-medium", default: true, preset: "deep" },
    { id: "kristin_piper", label: "Kristin (local)", gender: "female", piper: "en_US-kristin-medium", default: true, preset: "warm" },
    { id: "ljspeech_piper", label: "LJSpeech (local)", gender: "female", piper: "en_US-ljspeech-medium", default: true, preset: "fresh" },
  ],
};

var _vmVoiceOrb = null;
var _vmVoiceOrbContainer = null;
var _vmVoiceOrbCurrentVoiceId = null;

function _vmVoiceGender(voiceId) {
  var v = _personaVoiceById(voiceId);
  var g = String((v && v.gender) || "").toLowerCase();
  if (g === "male" || g === "female") return g;
  var id = String(voiceId || "").toLowerCase();
  if (id === "guy" || id === "christopher" || id === "joe_piper") return "male";
  return "female";
}

function _vmPersonaGender(personaKey) {
  var k = String(personaKey || "").toLowerCase();
  return k === "marcus" ? "male" : "female";
}

function _vmAllowedVoicesForPersona(personaKey) {
  var gender = _vmPersonaGender(personaKey);
  return VM_PERSONA_VOICES.voices.filter(function (v) {
    return _vmVoiceGender(v.id) === gender;
  });
}

function _vmVoiceAllowedForPersona(personaKey, voiceId) {
  var v = _personaVoiceById(String(voiceId || "").trim().toLowerCase());
  if (!v) return false;
  return _vmVoiceGender(v.id) === _vmPersonaGender(personaKey);
}

function _vmGetVoicePreset(voiceId) {
  var v = _personaVoiceById(voiceId);
  if (v && v.preset) return v.preset;
  if (voiceId === "guy") return "deep";
  if (voiceId === "aria") return "warm";
  if (voiceId === "jenny") return "bright";
  if (voiceId === "christopher") return "fresh";
  if (voiceId === "kristin_piper") return "warm";
  if (voiceId === "ljspeech_piper") return "fresh";
  return "deep";
}

function _vmApplyOrbVoice(voiceId, opts) {
  try {
    _vmInitVoiceOrb();
    if (!_vmVoiceOrb) return;
    var id = String(voiceId || "");
    if (opts && opts.selectedPulse) {
      if (_vmVoiceOrb.setVoice) _vmVoiceOrb.setVoice(id);
      else if (_vmVoiceOrb.setPreset) _vmVoiceOrb.setPreset(_vmGetVoicePreset(id));
      if (_vmVoiceOrb.setState) _vmVoiceOrb.setState("selected");
      setTimeout(function () {
        try { if (_vmVoiceOrb && _vmVoiceOrb.setState) _vmVoiceOrb.setState("idle"); } catch (e) {}
      }, 800);
      return;
    }
    var state = (opts && opts.state) || "idle";
    if (_vmVoiceOrb.setVoice) _vmVoiceOrb.setVoice(id);
    else if (_vmVoiceOrb.setPreset) _vmVoiceOrb.setPreset(_vmGetVoicePreset(id));
    if (_vmVoiceOrb.setState) _vmVoiceOrb.setState(state);
  } catch (e) {}
}

function _personaVoiceOptions(personaKey) {
  var list = personaKey ? _vmAllowedVoicesForPersona(personaKey) : VM_PERSONA_VOICES.voices;
  return list.map(function (v) {
    var gender = _vmVoiceGender(v.id) === "male" ? "Male" : "Female";
    return { value: v.id, label: v.label + " (" + gender + ")" };
  });
}

function _personaVoiceById(id) {
  var list = VM_PERSONA_VOICES.voices;
  for (var i = 0; i < list.length; i++) { if (list[i].id === id) return list[i]; }
  return null;
}

function _readPersonaVoices() {
  var out = {};
  try { out = JSON.parse(localStorage.getItem("vmPersonaVoices") || "{}") || {}; } catch (e) { out = {}; }
  return out;
}

function _writePersonaVoices(map) {
  try { localStorage.setItem("vmPersonaVoices", JSON.stringify(map)); } catch (e) { /* storage blocked */ }
}

// Default companion = female Edge voice (Jenny, else Aria) only when unset.
// Never override a saved choice. Applied after cloud-hydrated merge.
function _vmDefaultCompanionPersonaVoice() {
  try {
    if (_personaVoiceById("jenny")) return "jenny";
    if (_personaVoiceById("aria")) return "aria";
  } catch (e) {}
  return "jenny";
}

// Every id in the catalog is valid — 3 local Piper + 4 free Edge voices.
function _vmValidVoiceIds() {
  var ids = {};
  for (var i = 0; i < VM_PERSONA_VOICES.voices.length; i++) {
    ids[VM_PERSONA_VOICES.voices[i].id] = true;
  }
  return ids;
}

// Kept for callers that only care about local Piper models (orb styling).
function _vmLocalVoiceIds() {
  var ids = {};
  for (var i = 0; i < VM_PERSONA_VOICES.voices.length; i++) {
    var v = VM_PERSONA_VOICES.voices[i];
    if (v.piper) ids[v.id] = true;
  }
  return ids;
}

function _vmDefaultVoiceFor(personaKey) {
  for (var i = 0; i < VM_PERSONA_VOICES.personas.length; i++) {
    var per = VM_PERSONA_VOICES.personas[i];
    if (per.key === personaKey) return per.defaultVoice || "";
  }
  return "";
}

// v59 migration: preserve only valid, gender-matching free choices.
// Wrong-gender saved voices (e.g. aria on marcus) reset to that persona's
// default. Unknown/paid/stale ids also reset. Never overwrites a valid
// same-gender pick.
function _vmMigratePersonaVoices(map) {
  var valid = _vmValidVoiceIds();
  var changed = false;
  for (var i = 0; i < VM_PERSONA_VOICES.personas.length; i++) {
    var per = VM_PERSONA_VOICES.personas[i];
    var cur = String(map[per.key] || "").trim().toLowerCase();
    var def = _vmDefaultVoiceFor(per.key) || "";
    if (cur && valid[cur] && _vmVoiceAllowedForPersona(per.key, cur)) {
      if (map[per.key] !== cur) { map[per.key] = cur; changed = true; }
      continue;
    }
    if (map[per.key] !== def) { map[per.key] = def; changed = true; }
  }
  if (changed) _writePersonaVoices(map);
  return changed;
}

function _vmNormalizePersonaVoices(map) {
  var out = {};
  if (map && typeof map === "object") {
    try { out = JSON.parse(JSON.stringify(map)); } catch (e) { out = map; }
  }
  _vmMigratePersonaVoices(out);
  if (!out.companion) out.companion = _vmDefaultCompanionPersonaVoice();
  return out;
}

var _vmPersonaVoicesHydrated = false;
var _vmPersonaVoicesHydrating = null;

// Cloud persona_voices wins over stale localStorage; merged result written back.
// Guarded: network failures keep local (normalized) without breaking UI.
function _vmHydratePersonaVoices(opts) {
  opts = opts || {};
  if (_vmPersonaVoicesHydrated && !opts.force) {
    return Promise.resolve(_vmNormalizePersonaVoices(_readPersonaVoices()));
  }
  if (_vmPersonaVoicesHydrating && !opts.force) return _vmPersonaVoicesHydrating;
  _vmPersonaVoicesHydrating = (function () {
    var local = _readPersonaVoices();
    return Promise.resolve().then(function () {
      if (typeof settingsApiGet !== "function") return {};
      return settingsApiGet("cloud").catch(function () { return null; });
    }).then(function (d) {
      var cloudRaw = (d && typeof d === "object" && d.persona_voices && typeof d.persona_voices === "object")
        ? d.persona_voices : {};
      // Cloud wins per present key; keep local keys not overridden by cloud? Merge with cloud winning.
      var merged = {};
      var k;
      for (k in local) { if (Object.prototype.hasOwnProperty.call(local, k) && local[k]) merged[k] = local[k]; }
      for (k in cloudRaw) { if (Object.prototype.hasOwnProperty.call(cloudRaw, k) && cloudRaw[k]) merged[k] = cloudRaw[k]; }
      merged = _vmNormalizePersonaVoices(merged);
      _writePersonaVoices(merged);
      _vmPersonaVoicesHydrated = true;
      try { if (window && window.vmPersonaVoicesSync) window.vmPersonaVoicesSync(merged); } catch (e) {}
      return merged;
    }).catch(function () {
      var fallback = _vmNormalizePersonaVoices(local);
      try { _writePersonaVoices(fallback); } catch (e) {}
      return fallback;
    }).then(function (result) {
      _vmPersonaVoicesHydrating = null;
      return result;
    });
  })();
  return _vmPersonaVoicesHydrating;
}

function _vmCurrentOrbVoiceId() {
  try {
    var saved = _vmNormalizePersonaVoices(_readPersonaVoices());
    // Prefer the persona the user is interacting with; fall back to Marcus.
    var focus = (typeof vmSelectedVoice === "string" && vmSelectedVoice) ? vmSelectedVoice : "";
    if (focus && _personaVoiceById(focus)) return focus;
    return saved.marcus || _vmDefaultVoiceFor("marcus") || "joe_piper";
  } catch (e) { return "joe_piper"; }
}

function _vmSetOrbIdleForPersona(personaKey) {
  try {
    var saved = _vmNormalizePersonaVoices(_readPersonaVoices());
    var key = String(personaKey || "marcus");
    var vid = saved[key] || _vmDefaultVoiceFor(key) || "joe_piper";
    _vmApplyOrbVoice(vid, { state: "idle" });
  } catch (e) {}
}

function _vmInitVoiceOrb() {
  try {
    var c = document.getElementById("vmVoiceOrb");
    if (!c) return;
    if (_vmVoiceOrb && _vmVoiceOrbContainer === c) return;
    if (_vmVoiceOrb && typeof _vmVoiceOrb.destroy === "function") {
      try { _vmVoiceOrb.destroy(); } catch (e) {}
    }
    _vmVoiceOrbContainer = c;
    if (typeof window.VoiceOrb === "undefined") {
      var s = document.createElement("script");
      s.type = "module";
      s.textContent = "import('/static/VoiceOrb.js?v=59').then(m=>{window.VoiceOrb=m.VoiceOrb;window.VOICE_PRESETS=m.VOICE_PRESETS;window.VOICE_ORB_PALETTES=m.VOICE_ORB_PALETTES;window.paletteForVoice=m.paletteForVoice; if(window._vmInitVoiceOrbRetry) window._vmInitVoiceOrbRetry();}).catch(()=>{});";
      document.head.appendChild(s);
      window._vmInitVoiceOrbRetry = function () {
        _vmInitVoiceOrb();
        delete window._vmInitVoiceOrbRetry;
      };
      return;
    }
    var initialVoice = _vmCurrentOrbVoiceId();
    _vmVoiceOrb = new window.VoiceOrb(c, { preset: initialVoice, ariaLabel: "Voice animation" });
    if (_vmVoiceOrb.setVoice) _vmVoiceOrb.setVoice(initialVoice, { immediate: true });
    _vmVoiceOrb.setState("idle");
  } catch (e) {
    console.warn("[VoiceOrb] init failed", e);
  }
}

// Build one catalogue entry for a voice definition from VM_PERSONA_VOICES.
function _vmVoiceCatalogueEntry(v) {
    var isPiper = !!v.piper;
    var engineLabel = isPiper ? "Free Piper voice" : "Free Edge voice";
    var detail = isPiper
      ? ('Free Piper voice · server / R2 · ' + v.piper)
      : ('Online reference voice · ' + v.server + ' · free');
    var gender = _vmVoiceGender(v.id) === "male" ? "Male" : "Female";
    var who = [];
    VM_PERSONA_VOICES.personas.forEach(function (per) {
      if (per.defaultVoice === v.id) who.push(per.label);
    });
    var whoTxt = who.length ? ("Default for " + who.join(", ")) : "Available option";
    return _SH.card(v.label,
      '<div style="display:flex;align-items:flex-start;justify-content:space-between;gap:12px;flex-wrap:wrap;">' +
        '<div style="flex:1;min-width:0;">' +
          '<div style="margin:0 0 6px;display:flex;gap:6px;flex-wrap:wrap;align-items:center;">' +
            _SH.badge(engineLabel, isPiper ? "#00d4ff" : "#64748b") +
            _SH.badge(gender, gender === "Male" ? "#60a5fa" : "#f472b6") +
          '</div>' +
          '<p style="color:#94a3b8;font-size:12px;margin:0 0 4px;line-height:1.45;">' + detail + '</p>' +
          '<p style="color:#64748b;font-size:11px;margin:0;line-height:1.45;">' + whoTxt + '</p>' +
        '</div>' +
        '<div style="display:flex;flex-direction:column;align-items:flex-start;gap:6px;flex:0 0 auto;">' +
          _SH.btn("Preview", "vmVoicePreview('" + v.id + "')") +
          '<p id="vmPvStatus-' + v.id + '" style="color:#94a3b8;font-size:11px;margin:0;line-height:1.35;max-width:220px;min-height:1.2em;white-space:normal;overflow-wrap:anywhere;"></p>' +
        '</div>' +
      '</div>');
  }

// Render the full available-voices catalogue card.
function vmVoiceCatalogueCard() {
    var entries = VM_PERSONA_VOICES.voices.map(_vmVoiceCatalogueEntry).join("");
    return _SH.card("Available voices",
      '<p style="color:#94a3b8;font-size:12px;margin:0 0 12px;line-height:1.5;">These are the voices this build actually has. \u201cPreview\u201d plays a short sample and tells you which engine produced it.</p>' +
      entries);
  }

// Render a single voice card guarded by try/catch so one failing card shows a
// note instead of blanking the whole Voice section.
function _vmRenderVoiceCatalogueSafe() {
  try { return vmVoiceCatalogueCard(); } catch (e) {
    console.warn("[Voice] catalogue card failed", e);
    return '<p style="color:#ef4444;font-size:11px;margin:8px 0;">Could not load voice catalogue.</p>';
  }
}
function _vmRenderVoicePersonasSafe() {
  try { return vmPersonaVoicesCard(); } catch (e) {
    console.warn("[Voice] persona card failed", e);
    return '<p style="color:#ef4444;font-size:11px;margin:8px 0;">Could not load Personal Voices.</p>';
  }
}

function renderVoiceSection(container) {
  container.innerHTML = _SH.sectionHeader("Voice", "Choose how each speaker sounds — and preview before you commit") +
    '<div id="vmVoiceOrbWrap" style="display:flex;justify-content:center;margin:4px 0 18px;"><div id="vmVoiceOrb" style="width:260px;height:260px;max-width:90vw;max-height:90vw;background:transparent;border-radius:50%;overflow:hidden;"></div></div>' +
    _vmRenderVoiceCatalogueSafe() +
    _vmRenderVoicePersonasSafe() +
    '<p style="color:#475569;font-size:11px;margin-top:4px;">Status: <span id="vmVoiceTabStatus"></span></p>';
  // Initialize orb after DOM is ready (guarded so orb failure cannot blank the section).
  setTimeout(function () {
    try { _vmInitVoiceOrb(); } catch (e) { console.warn("[VoiceOrb] init failed", e); }
  }, 0);
  // Cloud hydrate is NON-BLOCKING: section already rendered from local data.
  // Bound by a 3s timeout so a hung fetch cannot stall the page.
  try {
    var _vmHydrateStart = Date.now();
    _vmHydratePersonaVoices().then(function () {
      // Hydrate resolved; cards already rendered locally. No synchronous re-render
      // here so a late cloud result cannot clobber another active section.
    }).catch(function () {});
    var _vmHydrateTimer = setTimeout(function () {
      // 3s timeout reached: hydrate is allowed to settle in the background.
    }, 3000);
  } catch (e) { console.warn("[Voice] hydrate scheduled failed", e); }
}

function renderCompanionSection(container) {
  renderCompanionInto(container);
}

function refreshCompanionSettings() {
  var container = document.getElementById("settingsContent");
  if (container && _settingsCurrentSection === "companion") renderCompanionInto(container);
}

function renderCompanionInto(container) {
  var vm = window.vmVrmCompanion;
  if (!vm || !vm.getProps) {
    container.innerHTML = _SH.sectionHeader("Companion", "Your standalone VRM companion") +
      '<p style="color:#64748b;font-size:13px;">The companion isn\'t available in this view.</p>';
    return;
  }
  var p = vm.getProps();
  var isVrm = p.mode === "vrm";

  // Access / microphone line + action.
  var accessLabel = "Not asked yet";
  var accessBtn = _SH.btn("Allow microphone", "vmCompanionAllowAccess()", "rgba(0,212,255,0.8)") +
    " " + _SH.btn("Not now", "vmCompanionDeclineAccess()");
  if (p.access === "allowed") {
    accessLabel = "Microphone allowed ΓÇö hands-free voice is on";
    accessBtn = _SH.btn("Turn off mic access", "vmCompanionDeclineAccess()");
  } else if (p.access === "declined") {
    accessLabel = "Microphone off";
    accessBtn = _SH.btn("Allow microphone", "vmCompanionAllowAccess()", "rgba(0,212,255,0.8)");
  }

  // Skin swatches (Original + presets).
  var swatches = '<button type="button" class="vmvrm-swatch' + (p.skin === "" ? " on" : "") + '" data-skin="" title="Original" style="background:#a5937f;" onclick="vmCompanionSetSkin(\'\')" aria-label="Original skin"></button>';
  (vm.SKIN_PRESETS || []).forEach(function (sp) {
    swatches += '<button type="button" class="vmvrm-swatch' + (sp.name === p.skin ? " on" : "") + '" data-skin="' + sp.name + '" title="' + sp.name + '" style="background:' + sp.hex + ';" onclick="vmCompanionSetSkin(\'' + sp.name + '\')" aria-label="' + sp.name + ' skin"></button>';
  });

  // Task permission checkboxes.
  var perms = p.taskPermissions || [];
  var permRows = VM_COMPANION_PERMS.map(function (pm) {
    var on = perms.indexOf(pm.id) !== -1;
    return '<label style="display:flex;align-items:center;gap:8px;padding:7px 0;border-bottom:1px solid rgba(255,255,255,0.04);cursor:pointer;">' +
      '<input type="checkbox" data-task-perm="' + pm.id + '"' + (on ? " checked" : "") +
      ' onchange="vmCompanionTogglePerm(this,\'' + pm.id + '\')" style="cursor:pointer;">' +
      '<span style="color:#e2e8f0;font-size:13px;font-family:\'Inter\',sans-serif;">' + pm.label + '</span></label>';
  }).join("");

  var nameInput = '<input id="vmSetName" type="text" maxlength="40" placeholder="Companion name" value="' + escapeCompanionAttr(p.charName) + '" autocomplete="off" onchange="vmCompanionSetName(this.value)" style="width:100%;background:rgba(15,23,42,0.85);border:1px solid rgba(255,255,255,0.08);border-radius:8px;padding:10px 12px;color:#e2e8f0;font-size:13px;outline:none;font-family:\'Inter\',sans-serif;box-sizing:border-box;">';

  // Optional desktop bridge: shows/hides the standalone floating character that
  // lives over your other windows. State is fetched from the desktop app; the
  // toggle here only tells it to show or hide (it never starts a second copy).
  var desktopCard = _SH.card("Desktop app",
    '<p style="color:#94a3b8;font-size:12px;margin:0 0 12px;line-height:1.5;">Show the floating character over your other windows, outside the browser. Turning this on starts it automatically \u2014 no shortcut needed \u2014 and it reuses the same character and account.</p>' +
    _SH.row("Allow Companion Outside App", _SH.toggle("vmSetDesktopVisible", false, "vmCompanionSetDesktopVisible(this.checked)"), "When on, the standalone character appears on top of your other apps (Android overlay / desktop window). When off, it stays only in ValleyMind.") +
    '<p style="color:#475569;font-size:11px;margin:8px 0 0;">Companion outside app: <span id="vmCompanionDesktopStatus">Checking\u2026</span></p>');

  // Camera eyes are advertised only by shells that actually implement them.
  var cameraActive = vmCompanionCameraActive();
  var cameraCard = vmCompanionCameraAvailable()
    ? _SH.card("Camera eyes",
        '<p style="color:#94a3b8;font-size:12px;margin:0 0 12px;line-height:1.5;">Let the companion look through the camera so it can answer \u201cWhat am I wearing?\u201d and \u201cLook at this\u201d from a real frame. The frame is sent only to ValleyMind\u2019s vision endpoint while you ask. Your device shows a camera indicator while it is on.</p>' +
        _SH.row("Camera eyes", _SH.toggle("vmSetCameraEyes", cameraActive, "vmCompanionSetCameraEyes(this.checked)"), cameraActive ? "Camera is live \u2014 the companion can see right now." : "Off \u2014 the camera stays closed until you ask.") +
        (cameraActive ? '<div style="margin-top:10px;">' + _SH.btn("Switch front / back lens", "vmCompanionSwitchCameraLens()") + '</div>' : '') +
        '<p style="color:#475569;font-size:11px;margin:8px 0 0;">Camera: <span id="vmCompanionCameraStatus">' + (cameraActive ? "On" : "Off") + '</span></p>')
    : "";

  // The task plan / controls / input used to be an on-screen dashboard. It now
  // lives here, inline, with the same element ids so the module's existing
  // renderTask()/wireTaskControls() keep working unchanged.
  var taskPanel =
    '<div id="vmVrmCompanionTask">' +
      '<div class="vmvrm-task-status" id="vmVrmCompanionTaskStatus">No active task</div>' +
      '<div class="vmvrm-task-plan" id="vmVrmCompanionTaskList"></div>' +
      '<div class="vmvrm-task-msg" id="vmVrmCompanionTaskMsg"></div>' +
      '<div class="vmvrm-task-controls">' +
        '<button type="button" class="vmvrm-mini-btn primary" id="vmVrmCompanionTaskApprove" title="Approve the proposed step">Approve</button>' +
        '<button type="button" class="vmvrm-mini-btn" id="vmVrmCompanionTaskDeny" title="Deny the proposed step">Deny</button>' +
        '<button type="button" class="vmvrm-mini-btn" id="vmVrmCompanionTaskPause" title="Pause the task">Pause</button>' +
        '<button type="button" class="vmvrm-mini-btn" id="vmVrmCompanionTaskResume" title="Resume the paused task">Resume</button>' +
        '<button type="button" class="vmvrm-mini-btn" id="vmVrmCompanionTaskStop" title="Stop / cancel the task">Stop</button>' +
      '</div>' +
      '<div class="vmvrm-task-row">' +
        '<input type="text" id="vmVrmCompanionTaskInput" placeholder="Describe a taskΓÇª" maxlength="2000" autocomplete="off" aria-label="Describe a task">' +
        '<button type="button" class="vmvrm-mini-btn primary" id="vmVrmCompanionTaskPlan" title="Plan task">Plan</button>' +
      '</div>' +
    '</div>';

  container.innerHTML = _SH.sectionHeader("Companion", "Your standalone VRM character ΓÇö appearance, voice and permissions") +
    _SH.card("Character", '<div style="display:flex;flex-direction:column;gap:14px;">' +
      '<div>' + _SH.row("Show companion", _SH.toggle("vmSetVisible", p.visible, "vmCompanionSetVisible(this.checked)"), "Hide or restore the character. Hiding is always reversible here.") + '</div>' +
      '<div>' + _SH.row("Active character", '<div class="vmvrm-mode"><button type="button" class="vmvrm-mode-btn' + (isVrm ? " on" : "") + '" data-vm-mode="vrm" onclick="vmCompanionSetMode(\'vrm\')">VRM companion</button><button type="button" class="vmvrm-mode-btn' + (!isVrm ? " on" : "") + '" data-vm-mode="cloud" onclick="vmCompanionSetMode(\'cloud\')">Cloud (legacy)</button></div>', "Only one is ever visible.") + '</div>' +
      '<div><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;text-transform:uppercase;letter-spacing:0.12em;font-family:\'Space Grotesk\',sans-serif;">Name</p>' + nameInput + '</div>' +
      '<div><p style="color:#94a3b8;font-size:10px;margin:0 0 6px;text-transform:uppercase;letter-spacing:0.12em;font-family:\'Space Grotesk\',sans-serif;">Skin tone</p><div class="vmvrm-skins" id="vmSetSkins">' + swatches + '</div></div>' +
      '</div>') +
    desktopCard +
    cameraCard +
    _SH.card("Size & Position", '<div style="display:flex;flex-direction:column;gap:16px;">' +
      '<div><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;text-transform:uppercase;letter-spacing:0.12em;font-family:\'Space Grotesk\',sans-serif;">Size <b id="vmSetSizeVal" style="color:#e2e8f0;">' + p.sizePct + '%</b></p><input id="vmSetSize" type="range" min="10" max="100" step="1" value="' + p.sizePct + '" oninput="vmCompanionSetSize(this.value)" style="width:100%;"></div>' +
      '<div><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;text-transform:uppercase;letter-spacing:0.12em;font-family:\'Space Grotesk\',sans-serif;">Docked position</p>' + _SH.select([{ value: "br", label: "Bottom-right" }, { value: "bl", label: "Bottom-left" }, { value: "tr", label: "Top-right" }, { value: "tl", label: "Top-left" }], "vmSetDock", p.dock, "vmCompanionSetDock(this.value)") + '</div>' +
      '<div>' + _SH.btn("Reset position & size", "vmCompanionResetHome()") + '</div>' +
      '</div>') +
    _SH.card("Voice & Microphone", '<div style="display:flex;flex-direction:column;">' +
      _SH.row("Hands-free voice", _SH.toggle("vmSetMuted", !p.muted, "vmCompanionSetMuted(!this.checked)"), "When off, the companion stops listening and stays silent.") +
      _SH.row("Awake & ready", _SH.toggle("vmSetAwake", p.awake, "vmCompanionSetAwake(this.checked)"), "Sleep pauses hands-free listening without turning the character off. Wake re-arms it.") +
      _SH.row("Resume listening after replies", _SH.toggle("vmSetVoiceFirst", p.voiceFirst, "vmCompanionSetVoiceFirst(this.checked)"), "Keep listening for your next sentence without a tap.") +
      _SH.row("Screen context (vision)", _SH.toggle("vmSetVision", p.visionOn, "vmCompanionSetVision(this.checked)"), "Let the companion see your screen when you ask. Asks for permission first.") +
      '<div style="margin-top:12px;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;text-transform:uppercase;letter-spacing:0.12em;font-family:\'Space Grotesk\',sans-serif;">Voice</p>' + _SH.select([{ value: "", label: "Follow account voice" }, { value: "marcus", label: "Marcus" }, { value: "elena", label: "Elena" }, { value: "angelina", label: "Angelina" }, { value: "companion", label: "Companion (default)" }], "vmSetVoice", p.voiceKey, "vmCompanionSetVoiceKey(this.value)") + '</div>' +
      '<div style="margin-top:14px;padding-top:12px;border-top:1px solid rgba(255,255,255,0.05);"><p style="color:#e2e8f0;font-size:13px;margin:0 0 8px;">Microphone access: <span style="color:#94a3b8;">' + accessLabel + '</span></p>' + accessBtn + '</div>' +
      '</div>') +
    _SH.card("Tasks", '<p style="color:#94a3b8;font-size:12px;margin:0 0 12px;line-height:1.5;">ValleyMind can carry out multi-step tasks in the app ΓÇö say something like \u201copen the Studio\u201d or \u201cscroll down\u201d. It only acts on what you allow here, and anything impactful asks for your confirmation first.</p>' +
      '<div style="display:flex;flex-direction:column;">' + permRows + '</div>' +
      '<div style="margin-top:14px;border-top:1px solid rgba(255,255,255,0.06);padding-top:12px;">' + taskPanel + '</div>') +
    '<p style="color:#475569;font-size:11px;margin-top:4px;">Status: <span id="vmCompanionStatusLine">' + escapeCompanionAttr(p.statusLabel) + '</span></p>';

  // Reflect any selected-state classes the module owns, then bind the inline
  // task controls and paint the current plan into them.
  if (vm.syncControls) vm.syncControls();
  if (vm.wireTaskControls) vm.wireTaskControls();
  if (vm.renderTask) vm.renderTask();
  vmCompanionRefreshDesktopState();
}

function escapeCompanionAttr(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function _vmCompanion() { return window.vmVrmCompanion || null; }

function vmCompanionSetVisible(on) {
  var vm = _vmCompanion();
  if (!vm) return;
  if (on && vm.getMode() !== "vrm") vm.setMode("vrm", { fromUser: true });
  vm.setVisible(!!on);
  refreshCompanionSettings();
}
function vmCompanionSetMode(mode) {
  var vm = _vmCompanion(); if (!vm) return;
  vm.setMode(mode, { fromUser: true });
  refreshCompanionSettings();
}
function vmCompanionSetSkin(name) {
  var vm = _vmCompanion(); if (!vm) return;
  vm.setSkin(name);
}
function vmCompanionSetSize(v) {
  var vm = _vmCompanion(); if (!vm) return;
  vm.setSize(v);
  var lbl = document.getElementById("vmSetSizeVal");
  if (lbl) lbl.textContent = v + "%";
}
function vmCompanionSetDock(v) { var vm = _vmCompanion(); if (vm) vm.setDock(v); }
function vmCompanionSetName(v) { var vm = _vmCompanion(); if (vm) vm.setCharName(v); }
function vmCompanionSetVoiceKey(v) {
  var key = String(v || "").toLowerCase();
  // The floating companion's own voice profile (four free voices). Stored under
  // a shared same-origin key so the overlay WebView picks it up without a reload.
  var profiles = ["marcus", "angelina", "elena", "companion"];
  try {
    if (profiles.indexOf(key) !== -1) localStorage.setItem("vmVoiceProfile", key);
    else localStorage.removeItem("vmVoiceProfile");
  } catch (e) { /* storage blocked */ }
    var vm = _vmCompanion();
  // The crew voice key follows the account preference; "companion" (and the
  // follow-account option) leave it empty so the account/persona decides.
  if (vm) vm.setVoiceKey(profiles.indexOf(key) !== -1 && key !== "companion" ? key : "");
}

// ΓöÇΓöÇ Per-persona voice selection ΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇ
// One row per persona, each independently selectable. Strict gender lock:
// Marcus = male voices only; Angelina/Elena/Companion = female voices only.
// All 7 free voices remain available across the matching personas.
function vmPersonaVoicesCard() {
  var saved = _vmNormalizePersonaVoices(_readPersonaVoices());

  var summary = VM_PERSONA_VOICES.personas.map(function (per) {
    var vid = saved[per.key] || per.defaultVoice;
    var entry = _personaVoiceById(vid);
    var label = entry ? entry.label : vid;
    var gender = entry ? (_vmVoiceGender(entry.id) === "male" ? "Male" : "Female") : "";
    return '<div style="display:flex;justify-content:space-between;gap:10px;font-size:12px;color:#94a3b8;padding:4px 0;">' +
      '<span>' + per.label + '</span>' +
      '<span style="color:#e2e8f0;font-weight:600;">' + label + (gender ? ' <span style="color:#64748b;font-weight:500;">(' + gender + ')</span>' : '') + '</span>' +
    '</div>';
  }).join("");

  var rows = VM_PERSONA_VOICES.personas.map(function (per) {
    var sel = saved[per.key] || per.defaultVoice;
    var gender = _vmPersonaGender(per.key);
    var note = gender === "male"
      ? "Male voices only. Marcus can use Joe, Guy, or Christopher."
      : "Female voices only. Choose any free female voice for this persona.";
    return _SH.row(per.label,
      '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">' +
        _SH.select(_personaVoiceOptions(per.key), "vmPersonaVoice-" + per.key, sel,
          "vmPersonaSetVoice('" + per.key + "', this.value)") +
        _SH.btn("Preview", "vmPersonaPreviewVoice('" + per.key + "', document.getElementById('vmPersonaVoice-" + per.key + "').value)") +
      '</div>',
      note);
  }).join("");

  return _SH.card("Persona voices",
    '<p style="color:#94a3b8;font-size:12px;margin:0 0 12px;line-height:1.5;">Give each speaker its own voice. Previews and assignments are gender-locked per persona (Marcus = male, Angelina/Elena/Companion = female). Each save updates that persona only.</p>' +
    '<div style="margin:0 0 14px;padding:10px 12px;border-radius:10px;background:rgba(0,0,0,0.2);border:1px solid rgba(255,255,255,0.05);">' + summary + '</div>' +
    '<div style="display:flex;flex-direction:column;">' + rows + '</div>' +
    '<p style="color:#475569;font-size:11px;margin:10px 0 0;min-height:1.2em;" id="vmPersonaVoiceStatus"></p>');
}

function vmPersonaSetVoice(personaKey, voiceId) {
  var vid = String(voiceId || "").trim().toLowerCase();
  var entry = _personaVoiceById(vid);
  var st = document.getElementById("vmPersonaVoiceStatus");
  if (!entry) return;
  if (!_vmVoiceAllowedForPersona(personaKey, vid)) {
    if (st) { st.textContent = "That voice is not available for " + personaKey + " (gender-locked)."; setTimeout(function(){ st.textContent = ""; }, 2800); }
    return;
  }
  var saved = _vmNormalizePersonaVoices(_readPersonaVoices());
  saved[personaKey] = vid;
  _writePersonaVoices(saved);
  try { if (window && window.vmPersonaVoicesSync) window.vmPersonaVoicesSync(saved); } catch (e) {}
  if (st) { st.textContent = "Saving " + personaKey + " ..."; }
  // Persist through the EXISTING generic settings route (cloud section) -- no
  // second settings controller, no new endpoint. Merge-flagged so this partial
  // save cannot delete unrelated cloud keys (accent/personality_style/...).
  settingsApiSave("cloud", { persona_voices: saved }, { merge: true }).then(function () {
    if (st) { st.textContent = "Saved " + personaKey + " -> " + entry.label; setTimeout(function () { st.textContent = ""; }, 2500); }
    // Re-render so summary/dropdowns/orb idle reflect the saved persona voice.
    if (typeof renderSettingsContent === "function" && document.getElementById("settingsContent") && _settingsCurrentSection === "voice") {
      renderSettingsContent("voice");
    }
  }).catch(function () {
    if (st) { st.textContent = "Save failed for " + personaKey; setTimeout(function () { st.textContent = ""; }, 2500); }
  });
  _vmApplyOrbVoice(vid, { selectedPulse: true });
}
// Legacy no-op: old "Apply to Main Chat / Companion" buttons removed.
// Keep symbol so stale cached markup cannot throw.
function vmAssignVoice(voiceId) {
  var vid = String(voiceId || "").trim().toLowerCase();
  if (!_personaVoiceById(vid)) return;
  vmSelectedVoice = vid;
  _vmApplyOrbVoice(vid, { selectedPulse: true });
}
function vmAssignVoiceDestination() {
  var st = document.getElementById("vmPersonaVoiceStatus");
  if (st) st.textContent = "Use each persona row to assign a voice.";
}

// Preview the EXACT picked voice through /api/tts. The server allowlist-validates
// the id and runs the same free-first chain as Read Aloud. The returned url is
// played and the ACTUAL engine is reported (never mislabelled).
var VM_PERSONA_PREVIEW_TEXT = "Hey, it's good to see you again. This is a quick preview of how I sound.";
var _personaPreviewPlayer = null;

// A preview must never overlap Read Aloud (or a previous preview). Cancel the
// server chunk queue, the persona <audio>, and device speech before playing.
function _vmStopActiveSpeech() {
  try { window._vmServerTtsToken = (window._vmServerTtsToken || 0) + 1; } catch (e) {}
  try { if (typeof window._vmActiveServerTtsCancel === "function") window._vmActiveServerTtsCancel(); } catch (e) {}
  try { var el = document.getElementById("personaPlayer"); if (el) { el.pause(); el.currentTime = 0; } } catch (e) {}
  try { if (window.speechSynthesis) window.speechSynthesis.cancel(); } catch (e) {}
  try { if (_personaPreviewPlayer) { _personaPreviewPlayer.pause(); _personaPreviewPlayer.currentTime = 0; } } catch (e) {}
  try { if (typeof window._vmStopVoicePreview === "function") window._vmStopVoicePreview(); } catch (e) {}
}
// Called from index.html before Read Aloud starts.
window._vmStopVoicePreview = function () {
  try { if (_personaPreviewPlayer) { _personaPreviewPlayer.pause(); _personaPreviewPlayer.currentTime = 0; } } catch (e) {}
};

function _personaEngineLabel(engine) {
  if (engine === "piper_local") return "local Piper";
  if (engine === "edge_tts_free") return "free Edge voice";
  if (engine === "qwen_tts") return "ValleyMind voice";
  if (engine === "browser") return "device speech";
  return engine || "voice";
}

// Post-Preview Save controls: explicit per-persona targets only.
// Never "Save to Main Chat" (which used to overwrite all main personas).
function _vmPreviewSaveVoice(voiceId, personaKey, btnId) {
  var btn = document.getElementById(btnId);
  var setS = function (t, ok) { try { if (btn) { btn.textContent = t; btn.disabled = (t === "Saving..."); btn.style.opacity = (t === "Saving...") ? "0.7" : "1"; if (ok === true) btn.style.borderColor = "rgba(34,197,94,0.5)"; if (ok === false) btn.style.borderColor = "rgba(239,68,68,0.5)"; } } catch (e) {} };
  var vid = String(voiceId || "").trim().toLowerCase();
  var pkey = String(personaKey || "").trim().toLowerCase();
  var entry = _personaVoiceById(vid);
  if (!entry) { setS("Save failed", false); return; }
  if (!_vmVoiceAllowedForPersona(pkey, vid)) { setS("Not allowed", false); return; }
  setS("Saving...", null);
  try {
    var saved = _vmNormalizePersonaVoices(_readPersonaVoices());
    saved[pkey] = vid;
    _writePersonaVoices(saved);
    if (typeof settingsApiSave === "function") {
      settingsApiSave("cloud", { persona_voices: saved }, { merge: true }).then(function () {
        setS("Saved", true);
        try { if (window && window.vmPersonaVoicesSync) window.vmPersonaVoicesSync(saved); } catch (e) {}
        _vmApplyOrbVoice(vid, { selectedPulse: true });
        if (typeof renderSettingsContent === "function" && document.getElementById("settingsContent") && _settingsCurrentSection === "voice") {
          renderSettingsContent("voice");
        } else {
          setTimeout(function () { setS("Save to " + pkey.charAt(0).toUpperCase() + pkey.slice(1), null); }, 1600);
        }
      }).catch(function () { setS("Save failed", false); });
    } else { setS("Save failed", false); }
  } catch (e) { setS("Save failed", false); }
}

function _vmPreviewSaveHtml(voiceId, prefix) {
  var safe = String(voiceId || "").replace(/[^a-zA-Z0-9_\-]/g, "");
  var gender = _vmVoiceGender(safe);
  var personas = VM_PERSONA_VOICES.personas.filter(function (per) { return _vmPersonaGender(per.key) === gender; });
  var buttons = personas.map(function (per) {
    var id = "vmPvSave_" + prefix + "_" + per.key + "_" + safe;
    return '<button id="' + id + '" type="button" onclick="_vmPreviewSaveVoice(\'' + safe + '\',\'' + per.key + '\',\'' + id + '\')" style="padding:6px 10px;background:rgba(0,212,255,0.10);border:1px solid rgba(0,212,255,0.28);border-radius:8px;color:#cbd5e1;cursor:pointer;font-size:11px;">Save to ' + per.label + '</button>';
  }).join("");
  return '<div class="vm-pv-save-row" style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap;align-items:flex-start;">' + buttons + '</div>';
}

function vmPersonaPreviewVoice(personaKey, explicitVoiceId) {
  try {
    var saved = _vmNormalizePersonaVoices(_readPersonaVoices());
    var key = String(personaKey || "marcus");
    var voiceId = String(explicitVoiceId || "").trim().toLowerCase() || (saved[key] || _vmDefaultVoiceFor(key) || "");
    var entry = _personaVoiceById(voiceId);
    var st = document.getElementById("vmPersonaVoiceStatus");
    if (!entry) return;
    if (!_vmVoiceAllowedForPersona(key, voiceId)) {
      if (st) st.textContent = "That voice is not available for " + key + " (gender-locked).";
      return;
    }
    if (st) st.textContent = "Preparing preview...";
    _vmStopActiveSpeech();
    _vmApplyOrbVoice(voiceId, { state: "loading" });
    var label = (entry && entry.label) ? entry.label : voiceId;
    apiFetch("/api/tts", {
      method: "POST", credentials: "include",
      headers: typeof authHeaders === "function" ? authHeaders({ "Content-Type": "application/json" }) : { "Content-Type": "application/json" },
      body: JSON.stringify({ text: VM_PERSONA_PREVIEW_TEXT, persona: key, voice: voiceId })
    }).then(function (res) {
      if (!res.ok) throw new Error("Request failed (" + res.status + ")");
      return res.json();
    }).then(function (data) {
      if (!data || !data.url) throw new Error((data && data.message) ? data.message : "No audio returned");
      _vmPlayPreviewUrl(data.url, function (err) {
        _vmApplyOrbVoice(voiceId, { state: "idle" });
        if (st) st.textContent = "Preview error: " + (err || "could not play audio");
      });
      try {
        var el = _personaPreviewPlayer;
        if (el) {
          el.onplay = function () { try { if (_vmVoiceOrb && _vmVoiceOrb.connectAudio) _vmVoiceOrb.connectAudio(el); _vmApplyOrbVoice(voiceId, { state: "playing" }); } catch (e) {} };
          el.onended = function () { _vmApplyOrbVoice(voiceId, { state: "idle" }); };
          el.onpause = function () { _vmApplyOrbVoice(voiceId, { state: "idle" }); };
          el.onerror = function () { _vmApplyOrbVoice(voiceId, { state: "idle" }); };
        }
      } catch (e) {}
      if (st) {
        var note = (data.fallback_from === "piper_local" && data.engine !== "piper_local")
          ? (label + " unavailable - played " + _personaEngineLabel(data.engine) + " instead")
          : ("Playing " + label + " - " + _personaEngineLabel(data.engine));
        st.innerHTML = '<div style="line-height:1.45;">' + note + '</div>' + _vmPreviewSaveHtml(voiceId, "persona_" + key);
      }
    }).catch(function (err) {
      _vmApplyOrbVoice(voiceId, { state: "idle" });
      if (st) st.textContent = "Preview error: " + (err && err.message ? err.message : "request failed");
    });
  } catch (e) {
    var st2 = document.getElementById("vmPersonaVoiceStatus");
    if (st2) st2.textContent = "Preview error: request failed";
  }
}

function vmVoicePreview(voiceId) {
  try {
    var entry = _personaVoiceById(voiceId);
    if (!entry) return;
    var st = document.getElementById("vmPvStatus-" + voiceId);
    if (st) st.textContent = "Loading...";
    _vmStopActiveSpeech();
    try { if (window.vmVrmCompanion && window.vmVrmCompanion.setExpression) window.vmVrmCompanion.setExpression("happy", 0.5); } catch (e) {}
    _vmApplyOrbVoice(voiceId, { state: "loading" });
    var label = (entry && entry.label) ? entry.label : voiceId;
    apiFetch("/api/tts", {
      method: "POST", credentials: "include",
      headers: typeof authHeaders === "function" ? authHeaders({ "Content-Type": "application/json" }) : { "Content-Type": "application/json" },
      body: JSON.stringify({ text: VM_PERSONA_PREVIEW_TEXT, voice: voiceId })
    }).then(function (res) {
      if (!res.ok) throw new Error("Request failed (" + res.status + ")");
      return res.json();
    }).then(function (data) {
      if (!data || !data.url) throw new Error((data && data.message) ? data.message : "No audio returned");
      _vmPlayPreviewUrl(data.url, function (err) {
        _vmApplyOrbVoice(voiceId, { state: "idle" });
        if (st) st.textContent = "Preview error: " + (err || "could not play audio");
      });
      try {
        var el = _personaPreviewPlayer;
        if (el) {
          el.onplay = function () { try { if (_vmVoiceOrb && _vmVoiceOrb.connectAudio) _vmVoiceOrb.connectAudio(el); _vmApplyOrbVoice(voiceId, { state: "playing" }); } catch (e) {} };
          el.onended = function () { _vmApplyOrbVoice(voiceId, { state: "idle" }); };
          el.onpause = function () { _vmApplyOrbVoice(voiceId, { state: "idle" }); };
          el.onerror = function () { _vmApplyOrbVoice(voiceId, { state: "idle" }); };
        }
      } catch (e) {}
      if (st) {
        var note = (data.fallback_from === "piper_local" && data.engine !== "piper_local")
          ? (label + " unavailable - played " + _personaEngineLabel(data.engine) + " instead")
          : ("Playing " + label + " - " + _personaEngineLabel(data.engine));
        st.innerHTML = '<div style="line-height:1.45;">' + note + '</div>' + _vmPreviewSaveHtml(voiceId, "cat_" + voiceId);
      }
    }).catch(function (err) {
      _vmApplyOrbVoice(voiceId, { state: "idle" });
      if (st) st.textContent = "Preview error: " + (err && err.message ? err.message : "request failed");
    });
  } catch (e) {
    var st2 = document.getElementById("vmPvStatus-" + voiceId);
    if (st2) st2.textContent = "Preview error: request failed";
  }
}
// One hidden <audio> reused for every preview so a new preview always stops the
// previous one (no overlapping playback). Returns nothing; reports play errors
// through the optional callback.
function _vmPlayPreviewUrl(url, onError) {
  if (!_personaPreviewPlayer) {
    _personaPreviewPlayer = document.createElement("audio");
    _personaPreviewPlayer.style.display = "none";
    (document.body || document.documentElement).appendChild(_personaPreviewPlayer);
  }
  try { _personaPreviewPlayer.pause(); } catch (e) { /* not playing */ }
  _personaPreviewPlayer.currentTime = 0;
  _personaPreviewPlayer.src = url;
  var pr = _personaPreviewPlayer.play();
  if (pr && pr.catch) pr.catch(function () { if (onError) onError("(tap to allow audio)"); });
}


function vmCompanionSetMuted(muted) {
  var vm = _vmCompanion(); if (!vm) return;
  vm.setMuted(!!muted);
  refreshCompanionSettings();
}
function vmCompanionSetVoiceFirst(on) {
  var vm = _vmCompanion(); if (!vm) return;
  if (vm.setVoiceFirst) vm.setVoiceFirst(!!on);
}
function vmCompanionSetRoam(on) {
  var vm = _vmCompanion(); if (!vm) return;
  if (vm.setRoam) vm.setRoam(!!on);
}
function vmCompanionSetAwake(on) {
  var vm = _vmCompanion(); if (!vm) return;
  if (vm.setAwake) vm.setAwake(!!on);
  refreshCompanionSettings();
}
function vmCompanionSetVision(on) {
  var vm = _vmCompanion(); if (!vm) return;
  vm.setVision(!!on);
}

// ── companion camera eyes (native Android only) ──────────────────────────
// The page never uploads a frame itself in native code: it toggles the native
// CameraX service, which hands captured JPEGs back to the same-origin overlay
// page for the authenticated /api/vision/analyze POST.
function _vmCameraBridge() {
  var a = window.vmCompanionAndroid;
  return (a && typeof a.cameraCapture === "function") ? a : null;
}
function vmCompanionCameraAvailable() {
  var a = _vmCameraBridge();
  try { return !!(a && typeof a.hasNativeCamera === "function" && a.hasNativeCamera()); }
  catch (e) { return false; }
}
function vmCompanionCameraActive() {
  var a = _vmCameraBridge();
  if (!a || typeof a.cameraState !== "function") return false;
  try { return !!a.cameraState().active; } catch (e) { return false; }
}
function vmCompanionSetCameraEyes(on) {
  var a = _vmCameraBridge();
  if (!a) return;
  try {
    if (on) { a.cameraStart("back"); }
    else { a.cameraStop(); }
  } catch (e) { /* keep the toggle honest: state is re-read below */ }
  // CameraX binds asynchronously; re-render from REAL native state, not the toggle.
  window.setTimeout(refreshCompanionSettings, 1000);
}
function vmCompanionSwitchCameraLens() {
  var a = _vmCameraBridge(); if (!a) return;
  try { a.cameraSwitch(); } catch (e) { /* ignore */ }
  window.setTimeout(refreshCompanionSettings, 700);
}
function vmCompanionAllowAccess() {
  var vm = _vmCompanion(); if (!vm) return;
  vm.allowAccess();
  refreshCompanionSettings();
}
function vmCompanionDeclineAccess() {
  var vm = _vmCompanion(); if (!vm) return;
  vm.declineAccess();
  refreshCompanionSettings();
}
function vmCompanionResetHome() { var vm = _vmCompanion(); if (vm) vm.home(); }
// The task panel renders inline in this section, so "opening tasks" just
// re-renders Companion (kept as a named entry point for the module surface).
function vmCompanionOpenTasks() { refreshCompanionSettings(); }
function vmCompanionTogglePerm(el, name) {
  var vm = _vmCompanion(); if (!vm) return;
  var perms = (vm.getTaskPermissions() || []).slice();
  if (el.checked) { if (perms.indexOf(name) === -1) perms.push(name); }
  else { perms = perms.filter(function (x) { return x !== name; }); }
  vm.setTaskPermissions(perms);
}

// ΓöÇΓöÇ Companion visibility control (ONE interface, per-platform adapters) ΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇ
// The Settings toggle "Show companion outside ValleyMind" is the SINGLE user
// control. It drives vmCompanionControl(), which selects exactly one adapter:
//   * windows-app     - the packaged Windows app (Electron IPC: no helper, no
//                       port, no separate process; the app owns the window)
//   * android-overlay - a native Android wrapper exposing window.vmCompanionAndroid
//                       (system overlay). Not present in a browser/PWA.
//   * controller      - the loopback helper (desktop/controller.py) used by the
//                       hosted website on a desktop, so it keeps working.
// Every adapter reports what the platform ACTUALLY did; unsupported
// environments get an accurate limitation instead of a fake success.
//
// The always-on controller (desktop/controller.py) owns the small loopback-only
// endpoint on a fixed port and launches the companion on demand, so turning the
// toggle on starts everything automatically - no manual launcher needed.
// Loopback is a secure context, so this works from the local and hosted site.
var VM_DESKTOP_CONTROL_URL = "http://127.0.0.1:8737";
var VM_DESKTOP_SETUP_HINT = "The desktop helper isn\u2019t running. Run desktop\\install-companion.ps1 once to enable automatic start.";
var _vmDesktopPollToken = 0;
var _vmDesktopSubscribed = false;

// Adapter: packaged Windows app. window.vmDesktop is a direct IPC bridge - no
// controller process and no loopback port - so the main app window is untouched.
function _vmDesktopBridge() {
  return (window.vmDesktop && typeof window.vmDesktop.setCompanionVisible === "function") ? window.vmDesktop : null;
}
// Adapter: a native Android wrapper (Capacitor/WebView + system overlay). Absent
// today, so a browser/PWA is honestly reported as unable to float an overlay.
function _vmCompanionAndroidBridge() {
  return (window.vmCompanionAndroid && typeof window.vmCompanionAndroid.setVisible === "function") ? window.vmCompanionAndroid : null;
}
// Coarse platform detection, only used to choose an ACCURATE limitation message.
function _vmCompanionPlatform() {
  var ua = (typeof navigator !== "undefined" && navigator.userAgent) || "";
  if (/Android/i.test(ua)) return "android";
  if (/iPhone|iPad|iPod/i.test(ua)) return "ios";
  if (/Windows/i.test(ua)) return "windows";
  if (/Macintosh|Mac OS X/i.test(ua)) return "mac";
  if (/Linux|X11/i.test(ua)) return "linux";
  return "other";
}
// What to say when no native overlay mechanism exists here - never Windows-only
// wording on a phone, and never a claim that something was shown.
function vmCompanionLimitationMessage() {
  var p = _vmCompanionPlatform();
  if (p === "android") return "This browser or installed PWA can\u2019t float the character over other apps. That needs the ValleyMind Android app (system overlay).";
  if (p === "ios") return "iOS doesn\u2019t allow a floating overlay from a browser or PWA. This needs the ValleyMind iOS app.";
  if (p === "windows" || p === "mac" || p === "linux") return "Not running \u2014 " + VM_DESKTOP_SETUP_HINT;
  return "Floating the companion outside the app isn\u2019t available in this environment.";
}
// Select the ONE adapter for this environment. The toggle talks only to this,
// so Windows and Android share the exact same control flow.
function vmCompanionControl() {
  var ipc = _vmDesktopBridge();
  if (ipc) {
    return {
      kind: "windows-app",
      set: function (on) { return ipc.setCompanionVisible(on); }, // resolves to the ACTUAL visibility
      subscribe: (typeof ipc.onCompanionVisibility === "function") ? ipc.onCompanionVisibility : null,
      get: (typeof ipc.getCompanionVisible === "function") ? function () { return ipc.getCompanionVisible(); } : null,
      unsupported: "Couldn\u2019t control the companion window",
    };
  }
  var android = _vmCompanionAndroidBridge();
  if (android) {
    return {
      kind: "android-overlay",
      set: function (on) { return android.setVisible(on); },      // resolves to the ACTUAL overlay state
      subscribe: (typeof android.onCompanionVisibility === "function") ? android.onCompanionVisibility : null,
      get: (typeof android.getVisible === "function") ? function () { return android.getVisible(); } : null,
      // Android cannot float a window without the user granting "draw over other
      // apps". We ask BEFORE claiming anything is on, and can deep-link the user
      // to the system screen that grants it.
      needsPermission: (typeof android.hasPermission === "function") ? function () { return !!android.hasPermission(); } : null,
      requestPermission: (typeof android.requestPermission === "function") ? function () { return android.requestPermission(); } : null,
      permissionMessage: "ValleyMind needs permission to draw over other apps. Opening Android settings\u2026",
      unsupported: "Couldn\u2019t control the companion window",
    };
  }
  var p = _vmCompanionPlatform();
  if (p === "android" || p === "ios") {
    // A browser/PWA on mobile can never create a system overlay: say so plainly
    // rather than pretending (and without a pointless loopback call).
    return {
      kind: "unsupported",
      set: function () { return Promise.reject(new Error("unsupported")); },
      subscribe: null,
      get: null,
      unsupported: vmCompanionLimitationMessage(),
    };
  }
  return { kind: "controller", set: null, subscribe: null, get: null, unsupported: vmCompanionLimitationMessage() };
}

// ΓöÇΓöÇ Presentation-mode coordinator (embedded <-> external) ΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇ
// The toggle switches between the EMBEDDED companion (inside ValleyMind) and the
// EXTERNAL floating window. static/companion_presentation.js owns the invariant
// that exactly ONE presentation is visible and that a switch never leaves the
// companion invisible; here we only inject the real embedded-companion handle.
// The embedded companion is hidden ONLY after external visibility is CONFIRMED,
// and restored on OFF / failure, so the character can never vanish because of a
// mode switch. The hide is non-persisting (vm.hide() never writes prefs), so a
// reload always starts with the embedded companion visible again.
var _vmPresentation = null;
function _vmCompanionPresentation() {
  if (_vmPresentation) return _vmPresentation;
  var factory = (window.VmCompanionPresentation && window.VmCompanionPresentation.createCoordinator);
  if (typeof factory !== "function") return null;
  _vmPresentation = factory({
    getEmbedded: function () {
      var vm = window.vmVrmCompanion;
      return (vm && typeof vm.isVisible === "function" && typeof vm.hide === "function" && typeof vm.show === "function") ? vm : null;
    },
  });
  return _vmPresentation;
}
// Apply a KNOWN external visibility to the embedded companion: `on === true`
// (external CONFIRMED on) hides the embedded companion; false restores it.
function _vmCompanionApplyExternal(on) {
  var pres = _vmCompanionPresentation();
  if (!pres) return;
  pres.reconcile(!!on);
}

function _vmCompanionDiag(stage, detail) {
  try {
    var d = {
      t: Date.now(),
      stage: String(stage),
      adapter: vmCompanionControl().kind,
      platform: _vmCompanionPlatform(),
      origin: (typeof location !== "undefined" && location.origin) || "",
      electronApp: !!(_vmDesktopBridge() && window.vmDesktop && window.vmDesktop.isDesktop),
      desktopBridge: !!_vmDesktopBridge(),
      androidBridge: !!_vmCompanionAndroidBridge(),
      controlUrl: VM_DESKTOP_CONTROL_URL,
    };
    if (detail) { for (var k in detail) { if (Object.prototype.hasOwnProperty.call(detail, k)) d[k] = detail[k]; } }
    if (!window.__vmCompanionDiag) window.__vmCompanionDiag = [];
    window.__vmCompanionDiag.push(d);
    if (window.__vmCompanionDiag.length > 60) window.__vmCompanionDiag.shift();
    if (typeof console !== "undefined" && console.warn) console.warn("[vm-companion-toggle] " + d.stage, d);
    return d;
  } catch (e) {
    return null;
  }
}

function _vmCompanionDesktopNodes(selector) {
  if (!document || typeof document.querySelectorAll !== "function") return [];
  try { return Array.prototype.slice.call(document.querySelectorAll(selector) || []); }
  catch (e) { return []; }
}
function _vmCompanionHasDesktopControls() {
  return !!(document.getElementById("vmSetDesktopVisible") ||
    (typeof document.querySelector === "function" && document.querySelector("[data-vm-desktop-toggle]")));
}
function vmCompanionDesktopPref(label, color) {
  var el = document.getElementById("vmCompanionDesktopStatus");
  var statusNodes = el ? [el] : [];
  statusNodes = statusNodes.concat(_vmCompanionDesktopNodes("[data-vm-desktop-status]")
    .filter(function (node) { return node !== el; }));
  statusNodes.forEach(function (node) {
    node.textContent = label;
    if (node.style) node.style.color = color || "#475569";
  });
  _vmCompanionDiag("status", { label: label, warn: color === "#f59e0b" });
}
function vmCompanionSetDesktopToggle(on) {
  on = !!on;
  var t = document.getElementById("vmSetDesktopVisible");
  if (t) t.checked = on;
  // The dedicated Studio workspace exposes the SAME state through a launch
  // button. Keep it in sync with the Settings toggle and native broadcasts.
  _vmCompanionDesktopNodes("[data-vm-desktop-toggle]").forEach(function (node) {
    if (node.setAttribute) {
      node.setAttribute("aria-pressed", on ? "true" : "false");
      // CSS/JS can read one unambiguous state without changing the accessible
      // label or the button's box (important for the mobile tap target).
      node.setAttribute("data-vm-desktop-state", on ? "on" : "off");
    }
    if (node.classList) {
      node.classList.toggle("on", on);
      node.classList.toggle("active", on);
    }
    if (node.tagName && String(node.tagName).toLowerCase() === "button") {
      node.textContent = on ? "Companion Outside App \u2014 On" : "Companion Outside App";
    }
  });
}
function vmCompanionToggleOutsideFromWorkspace() {
  var t = document.getElementById("vmSetDesktopVisible");
  var btn = document.getElementById("vmCompanionOutsideBtn");
  var on = t ? !t.checked : !(btn && btn.getAttribute("aria-pressed") === "true");
  vmCompanionSetDesktopVisible(on);
}
// Loopback control calls retry a few times: the helper may be mid-startup, or
// Windows may briefly stall a loopback connection. Without this, a single blip
// would look like "unreachable" and could revert the toggle. Only after every
// attempt fails do we treat the helper as genuinely unreachable.
function _vmCompanionFetch(path, opts) {
  var url = VM_DESKTOP_CONTROL_URL + path;
  var attempts = 4;
  function attempt(n) {
    return fetch(url, opts).catch(function (e) {
      if (n <= 1) throw e;
      return new Promise(function (res) { setTimeout(res, 300); }).then(function () {
        return attempt(n - 1);
      });
    });
  }
  return attempt(attempts);
}
function vmCompanionRefreshDesktopState() {
  if (!_vmCompanionHasDesktopControls()) return;
  _vmCompanionDiag("panel-refresh");
  var ctrl = vmCompanionControl();
  if (ctrl.kind === "unsupported") {
    vmCompanionSetDesktopToggle(false);
    vmCompanionDesktopPref(ctrl.unsupported, "#f59e0b");
    return;
  }
  if (ctrl.kind !== "controller") {
    // Native adapters (Windows app / Android overlay): subscribe to changes and
    // read the current ACTUAL state. No loopback port is involved.
    if (ctrl.subscribe && !_vmDesktopSubscribed) {
      _vmDesktopSubscribed = true;
      ctrl.subscribe(function (on) {
        _vmCompanionDiag("native-broadcast", { visible: !!on });
        _vmCompanionApplyExternal(!!on);
        vmCompanionSetDesktopToggle(!!on);
        vmCompanionDesktopPref(on ? "Showing outside ValleyMind" : "Hidden \u2014 the character stays in this app");
      });
    }
    if (ctrl.get) {
      Promise.resolve(ctrl.get())
        .then(function (on) {
          _vmCompanionDiag("native-get", { visible: !!on });
          _vmCompanionApplyExternal(!!on);
          vmCompanionSetDesktopToggle(!!on);
          vmCompanionDesktopPref(on ? "Showing outside ValleyMind" : "Hidden \u2014 the character stays in this app");
        })
        .catch(function (e) {
          // Couldn't read the real state: never leave the companion hidden on a
          // false assumption ΓÇö restore the embedded companion.
          _vmCompanionDiag("native-get-error", { error: (e && e.message) || String(e) });
          _vmCompanionApplyExternal(false);
          vmCompanionDesktopPref(ctrl.unsupported, "#f59e0b");
        });
    }
    return;
  }
  if (!window.fetch) { vmCompanionDesktopPref(vmCompanionLimitationMessage(), "#f59e0b"); return; }
  _vmCompanionFetch("/state", { method: "GET" })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (j) {
      if (j && j.running) {
        _vmCompanionApplyExternal(!!j.visible);
        vmCompanionSetDesktopToggle(j.visible);
        vmCompanionDesktopPref(j.visible ? "Running \u2014 showing on your desktop" : "Running \u2014 hidden");
      } else {
        throw new Error("no state");
      }
    })
    .catch(function (e) {
      _vmCompanionDiag("controller-state-error", { error: (e && e.message) || String(e) });
      _vmCompanionApplyExternal(false);
      vmCompanionSetDesktopToggle(false);
      vmCompanionDesktopPref(vmCompanionLimitationMessage(), "#f59e0b");
    });
}
// Confirm the REAL native window state instead of trusting the request. Polls
// the controller until the window actually matches the intent, then reconciles
// the switch. On timeout it restores the last known real state - never a false
// ON for a window that is not on screen.
function vmCompanionPollDesktopUntilVisible(token, desired) {
  desired = !!desired;
  var started = Date.now();
  (function tick() {
    if (token !== _vmDesktopPollToken) return;
    if (!document.getElementById("vmSetDesktopVisible")) return; // panel closed
    _vmCompanionFetch("/state", { method: "GET" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) {
        if (token !== _vmDesktopPollToken) return;
        if (j && j.visible === desired) {
          // External visibility is CONFIRMED: hide the embedded companion when
          // it is on, restore it when it is off. This is the only place the
          // embedded companion is hidden/shown by the toggle.
          _vmCompanionDiag("confirm-ok", { desired: desired, state: j });
          _vmCompanionApplyExternal(desired);
          vmCompanionSetDesktopToggle(desired);
          vmCompanionDesktopPref(desired ? "Showing on your desktop" : "Hidden \u2014 the character stays in this app");
          return;
        }
        if (Date.now() - started > 45000) {
          // Never claim a state we could not confirm: reconcile to the REAL
          // visibility the controller last reported.
          var actual = !!(j && j.visible === true);
          _vmCompanionDiag("confirm-timeout", { desired: desired, state: j, waitedMs: Date.now() - started });
          _vmCompanionApplyExternal(actual);
          if (!actual) vmCompanionSetDesktopToggle(false);
          vmCompanionDesktopPref(desired
            ? "The companion didn\u2019t appear. " + VM_DESKTOP_SETUP_HINT
            : "Couldn\u2019t confirm the companion is hidden.", "#f59e0b");
          return;
        }
        vmCompanionDesktopPref(desired ? "Starting the companion\u2026" : "Hiding the companion\u2026");
        setTimeout(tick, 1200);
      })
      .catch(function (e) {
        if (token !== _vmDesktopPollToken) return;
        if (Date.now() - started > 45000) {
          // Lost the helper: it cannot be showing, so bring the character back.
          _vmCompanionDiag("confirm-lost-helper", { desired: desired, error: (e && e.message) || String(e) });
          _vmCompanionApplyExternal(false);
          vmCompanionSetDesktopToggle(false);
          vmCompanionDesktopPref("Lost contact with the desktop helper. " + VM_DESKTOP_SETUP_HINT, "#f59e0b");
        } else setTimeout(tick, 1200);
      });
  })();
}
function vmCompanionSetDesktopVisible(on) {
  on = !!on;
  _vmCompanionDiag("toggle-request", { requested: on });
  var token = ++_vmDesktopPollToken;
  var ctrl = vmCompanionControl();
  if (on && ctrl.kind === "controller") {
    // The controller path can only confirm ON once the floating window really
    // appears. Do NOT flip the switch on optimistically: a slow or missing
    // helper would then show as a confusing "on, then straight back off".
    vmCompanionDesktopPref("Turning on\u2026");
  } else {
    // Native adapters confirm within milliseconds and hiding is instant, so move
    // the switch now for a responsive feel and reconcile to the confirmed state.
    vmCompanionSetDesktopToggle(on);
    vmCompanionDesktopPref(on ? "Turning on\u2026" : "Hiding\u2026");
  }
  // Going back to the embedded mode is requested: bring the embedded companion
  // back AT ONCE so the character never sits invisible while the external window
  // is being hidden. (Hidden only ever happened because external was confirmed
  // on, so this restores exactly what we hid.) The confirmation step below
  // reconciles again if the external window could not actually be hidden.
  if (!on) _vmCompanionApplyExternal(false);

  if (on && ctrl.needsPermission && !ctrl.needsPermission()) {
    // Turning ON requires a platform permission the user has NOT granted yet
    // (Android "draw over other apps"). Never claim the overlay is on: keep the
    // switch off, keep the embedded companion visible, explain why, and open the
    // system screen that grants it. When the user returns, the native side
    // re-checks permission and pushes the real state back to this toggle.
    _vmCompanionDiag("permission-required", { adapter: ctrl.kind });
    _vmCompanionApplyExternal(false);
    vmCompanionSetDesktopToggle(false);
    vmCompanionDesktopPref(ctrl.permissionMessage || ctrl.unsupported, "#f59e0b");
    if (ctrl.requestPermission) { try { ctrl.requestPermission(); } catch (e) { /* ignore */ } }
    return;
  }

  if (ctrl.kind !== "controller") {
    // Native adapters: the promise resolves to the ACTUAL resulting state, so
    // the toggle and status text never lie. "unsupported" rejects and reverts.
    var pending;
    try { pending = ctrl.set(on); } catch (e) { pending = Promise.reject(e); }
    Promise.resolve(pending)
      .then(function (actual) {
        if (token !== _vmDesktopPollToken) return;
        var vis = (typeof actual === "boolean") ? actual : on;
        _vmCompanionDiag("native-result", { requested: on, actual: actual, resolved: vis });
        // Only after the native window CONFIRMS its state do we hide/show the
        // embedded companion, so a failed activation never leaves it hidden.
        _vmCompanionApplyExternal(vis);
        vmCompanionSetDesktopToggle(vis);
        vmCompanionDesktopPref(vis ? "Showing outside ValleyMind" : "Hidden \u2014 the character stays in this app");
      })
      .catch(function (e) {
        if (token !== _vmDesktopPollToken) return;
        _vmCompanionDiag("native-error", { requested: on, error: (e && e.message) || String(e) });
        _vmCompanionApplyExternal(false);
        vmCompanionSetDesktopToggle(false);
        vmCompanionDesktopPref(ctrl.unsupported, "#f59e0b");
      });
    return;
  }

  if (!window.fetch) {
    _vmCompanionApplyExternal(false);
    vmCompanionSetDesktopToggle(false);
    vmCompanionDesktopPref(vmCompanionLimitationMessage(), "#f59e0b");
    return;
  }
  _vmCompanionFetch("/visibility", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ visible: on }),
  })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (j) {
      if (token !== _vmDesktopPollToken) return;
      if (!j || !j.ok) {
        _vmCompanionDiag("controller-refused", { requested: on, response: j });
        _vmCompanionApplyExternal(false);
        vmCompanionSetDesktopToggle(false);
        vmCompanionDesktopPref("The desktop helper refused the request. " + VM_DESKTOP_SETUP_HINT, "#f59e0b");
        return;
      }
      // Confirm the REAL window state rather than trusting the request.
      vmCompanionPollDesktopUntilVisible(token, on);
    })
    .catch(function (e) {
      if (token !== _vmDesktopPollToken) return;
      _vmCompanionDiag("controller-unreachable", { requested: on, error: (e && e.message) || String(e) });
      _vmCompanionApplyExternal(false);
      vmCompanionSetDesktopToggle(false);
      vmCompanionDesktopPref(vmCompanionLimitationMessage(), "#f59e0b");
    });
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// NOTIFICATIONS
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderNotificationsSection(container) {
  container.innerHTML = _SH.sectionHeader("Notifications", "Control how ValleyMind communicates with you");
  settingsApiGet("notifications").then(function (d) {
    var data = d.data || {};
    container.innerHTML = _SH.sectionHeader("Notifications", "Control how ValleyMind communicates with you") +
      _SH.card("Notification Preferences", '<div style="display:flex;flex-direction:column;">' +
        _SH.row("Daily Summary", _SH.toggle("notifDaily", data.daily_summary !== false), "Receive a daily summary from ValleyMind") +
        _SH.row("Deadlines", _SH.toggle("notifDeadlines", data.deadlines !== false), "Notify about approaching deadlines") +
        _SH.row("AI Suggestions", _SH.toggle("notifSuggestions", data.ai_suggestions === true), "Receive proactive AI suggestions") +
        _SH.row("Project Updates", _SH.toggle("notifProjects", data.project_updates !== false), "Get notified about project changes") +
        _SH.row("Memory Reminders", _SH.toggle("notifMemory", data.memory_reminders !== false), "Periodic memory review reminders") + '</div>') +
      _SH.card("Delivery Methods", '<div style="display:flex;flex-direction:column;">' +
        _SH.row("Email Notifications", _SH.toggle("notifEmail", data.email_notifications !== false), "Receive notifications via email") +
        _SH.row("Push Notifications", _SH.toggle("notifPush", data.push_notifications !== false), "Receive push notifications in browser") + '</div>') +
      '<div style="margin-top:4px;">' + _SH.btn("Save Notification Preferences", "saveNotifications()", "rgba(0,212,255,0.8)") + _SH.statusSpan("notifStatus") + '</div>';
  }).catch(function () { container.innerHTML = _SH.sectionHeader("Notifications") + '<p style="color:#64748b;">Could not load notification settings.</p>'; });
}

function saveNotifications() {
  var push = _getChecked("notifPush");
  _saveSettingsAndShow("notifications", {
    daily_summary: _getChecked("notifDaily"), deadlines: _getChecked("notifDeadlines"),
    ai_suggestions: _getChecked("notifSuggestions"), project_updates: _getChecked("notifProjects"),
    memory_reminders: _getChecked("notifMemory"), email_notifications: _getChecked("notifEmail"),
    push_notifications: push,
  }, "notifStatus");
  // Make browser push actually work: remember the choice and, when enabling,
  // ask for permission and fire a confirmation so the user sees it working.
  try {
    localStorage.setItem("vm_push", push ? "1" : "0");
    if (push && "Notification" in window) {
      if (Notification.permission === "granted") {
        if (window.vmNotify) window.vmNotify("Notifications on", "ValleyMind will let you know when things are ready.");
      } else if (Notification.permission !== "denied") {
        Notification.requestPermission().then(function (p) {
          if (p === "granted" && window.vmNotify) {
            window.vmNotify("Notifications on", "ValleyMind will let you know when things are ready.");
          }
        });
      }
    }
  } catch (e) { /* non-fatal */ }
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// KNOWLEDGE BASE
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderKnowledgeSection(container) {
  container.innerHTML = _SH.sectionHeader("Knowledge Base", "Upload documents, PDFs, and notes ΓÇö ValleyMind uses this for context");
  apiFetch("/api/settings/knowledge", { credentials: "include", headers: authHeaders() })
    .then(function (r) { return r.json(); }).then(function (d) {
      var items = d.items || [];
      var icons = { pdf: "PDF", doc: "DOC", txt: "TXT", website: "WEB", image: "IMG", note: "NOTE" };
      var listHtml = items.length > 0 ? items.map(function (item) {
        var badge = icons[item.type] || "NOTE";
        var chars = (item.content ? item.content.length : 0);
        var meta = chars > 0 ? (chars > 999 ? (Math.round(chars / 100) / 10) + "k chars" : chars + " chars") : "";
        return '<div style="display:flex;align-items:center;gap:10px;padding:8px 12px;background:rgba(15,23,42,0.5);border-radius:8px;margin-bottom:4px;"><span style="font-size:9px;font-weight:700;color:#00d4ff;background:rgba(0,212,255,0.1);padding:2px 6px;border-radius:4px;">' + badge + '</span><div style="flex:1;min-width:0;"><span style="color:#e2e8f0;font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:block;">' + item.title + '</span>' + (meta ? '<span style="color:#64748b;font-size:10px;">' + meta + '</span>' : '') + '</div><button onclick="deleteKnowledgeItem(\'' + item.id + '\')" style="background:none;border:none;color:#ef4444;cursor:pointer;font-size:14px;">&times;</button></div>';
      }).join("") : '<p style="color:#475569;font-size:12px;">No items yet.</p>';
      container.innerHTML = _SH.sectionHeader("Knowledge Base", "Upload PDFs, text files and notes ΓÇö ValleyMind reads them when you chat") +
        _SH.card("Add to Knowledge Base", '<div style="display:flex;gap:8px;flex-wrap:wrap;">' + _SH.btn("Add Note", "showAddKnowledgeNote()") + _SH.btn("Upload PDF", "document.getElementById('knowPdfInput').click()") + _SH.btn("Upload Text File", "document.getElementById('knowTxtInput').click()") + '</div>' +
          '<input type="file" id="knowPdfInput" accept="application/pdf,.pdf" style="display:none;" onchange="uploadKnowledgePdf(this)">' +
          '<input type="file" id="knowTxtInput" accept=".txt,.md,text/plain,text/markdown" style="display:none;" onchange="uploadKnowledgeTxt(this)">' +
          '<div id="knowledgeAddForm" style="margin-top:10px;"></div><div id="knowUploadStatus" style="margin-top:8px;font-size:11px;color:#94a3b8;"></div>') +
        _SH.card("Your Knowledge Items", listHtml);
    }).catch(function () { container.innerHTML = _SH.sectionHeader("Knowledge Base") + '<p style="color:#64748b;">Could not load knowledge base.</p>'; });
}

function showAddKnowledgeNote() {
  var form = document.getElementById("knowledgeAddForm");
  if (!form) return;
  form.innerHTML = '<div style="background:rgba(15,23,42,0.5);border-radius:8px;padding:12px;">' + _SH.input("Note title", "knowledgeNoteTitle") + '<div style="height:6px;"></div>' + _SH.textarea("Write your note content...", "knowledgeNoteContent") + '<div style="margin-top:8px;">' + _SH.btn("Save Note", "saveKnowledgeNote()", "rgba(0,212,255,0.8)") + ' <span style="font-size:11px;color:#94a3b8;" id="knowStatus"></span></div></div>';
}

function saveKnowledgeNote() {
  var title = _getVal("knowledgeNoteTitle");
  var content = _getVal("knowledgeNoteContent");
  if (!title || !content) { var el = document.getElementById("knowStatus"); if (el) el.textContent = "Title and content required."; return; }
  apiFetch("/api/settings/knowledge", { method: "POST", credentials: "include", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify({ type: "note", title: title, content: content }) })
    .then(function (r) { return r.json(); }).then(function () { _showSaved(); renderSettingsContent("knowledge"); })
    .catch(function () { alert("Failed to save."); });
}

function _knowStatus(msg, color) {
  var el = document.getElementById("knowUploadStatus");
  if (el) { el.textContent = msg || ""; el.style.color = color || "#94a3b8"; }
}

function _postKnowledgeDoc(type, title, content) {
  content = (content || "").replace(/\s+\n/g, "\n").trim();
  if (!content) { _knowStatus("Couldn't read any text from that file.", "#ef4444"); return; }
  _knowStatus("Saving ΓÇ£" + title + "ΓÇ¥ΓÇª");
  apiFetch("/api/settings/knowledge", { method: "POST", credentials: "include", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify({ type: type, title: title, content: content }) })
    .then(function (r) { return r.json(); })
    .then(function () { renderSettingsContent("knowledge"); })
    .catch(function () { _knowStatus("Failed to save the document.", "#ef4444"); });
}

// Extract PDF text in the browser with the pdf.js already loaded by index.html.
function uploadKnowledgePdf(input) {
  var file = input.files && input.files[0];
  input.value = "";
  if (!file) return;
  if (!window.pdfjsLib) { _knowStatus("PDF reader not available.", "#ef4444"); return; }
  // pdf.js needs its worker; index.html loads v3.11.174 from cdnjs.
  try {
    if (window.pdfjsLib.GlobalWorkerOptions && !window.pdfjsLib.GlobalWorkerOptions.workerSrc) {
      window.pdfjsLib.GlobalWorkerOptions.workerSrc = "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js";
    }
  } catch (e) { /* non-fatal */ }
  var title = file.name.replace(/\.pdf$/i, "");
  _knowStatus("Reading ΓÇ£" + file.name + "ΓÇ¥ΓÇª");
  var reader = new FileReader();
  reader.onload = function () {
    var task = window.pdfjsLib.getDocument({ data: new Uint8Array(reader.result) });
    task.promise.then(function (pdf) {
      var pages = [];
      var seq = Promise.resolve();
      for (var i = 1; i <= pdf.numPages; i++) {
        (function (n) {
          seq = seq.then(function () {
            _knowStatus("Extracting page " + n + " of " + pdf.numPages + "ΓÇª");
            return pdf.getPage(n).then(function (page) {
              return page.getTextContent().then(function (tc) {
                pages.push(tc.items.map(function (it) { return it.str; }).join(" "));
              });
            });
          });
        })(i);
      }
      seq.then(function () { _postKnowledgeDoc("pdf", title, pages.join("\n\n")); })
        .catch(function () { _knowStatus("Couldn't extract text from that PDF.", "#ef4444"); });
    }).catch(function () { _knowStatus("That PDF couldn't be opened.", "#ef4444"); });
  };
  reader.onerror = function () { _knowStatus("Couldn't read that file.", "#ef4444"); };
  reader.readAsArrayBuffer(file);
}

function uploadKnowledgeTxt(input) {
  var file = input.files && input.files[0];
  input.value = "";
  if (!file) return;
  var title = file.name.replace(/\.(txt|md)$/i, "");
  var reader = new FileReader();
  reader.onload = function () { _postKnowledgeDoc(/\.md$/i.test(file.name) ? "doc" : "txt", title, String(reader.result || "")); };
  reader.onerror = function () { _knowStatus("Couldn't read that file.", "#ef4444"); };
  reader.readAsText(file);
}

function deleteKnowledgeItem(id) {
  if (!confirm("Delete this item?")) return;
  apiFetch("/api/settings/knowledge", { method: "DELETE", credentials: "include", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify({ id: id }) })
    .then(function (r) { return r.json(); }).then(function () { _showSaved(); renderSettingsContent("knowledge"); })
    .catch(function () { alert("Failed to delete."); });
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// MEDIA LIBRARY
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderMediaSection(container) {
  container.innerHTML = _SH.sectionHeader("Media Library", "All your generated images and videos in one place");
  apiFetch("/api/settings/media", { credentials: "include", headers: authHeaders() })
    .then(function (r) { return r.json(); }).then(function (d) {
      var images = d.images || [];
      var videos = d.videos || [];
      var imageHtml = images.length > 0 ? images.map(function (img) {
        return '<div style="position:relative;border-radius:10px;overflow:hidden;border:1px solid rgba(255,255,255,0.06);background:rgba(15,23,42,0.5);"><img src="' + img.url + '" alt="' + img.name + '" style="width:100%;height:140px;object-fit:cover;display:block;" loading="lazy"><div style="padding:6px 8px;display:flex;align-items:center;justify-content:space-between;background:rgba(2,6,23,0.6);"><span style="color:#94a3b8;font-size:9px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:100px;">' + img.name + '</span><div style="display:flex;gap:4px;"><button type="button" class="vm-icon-download vm-media-download" data-download-url="' + img.url + '" data-download-name="' + VMEscapeHtmlAttr(img.name || 'valleymind-image.png') + '" title="Download" aria-label="Download">' + VMDownloadIconSvg() + '</button><button onclick="deleteMedia(\'' + img.url + '\')" style="background:none;border:none;color:#ef4444;cursor:pointer;font-size:12px;padding:0;" title="Delete">&times;</button></div></div></div>';
      }).join("") : null;
      container.innerHTML = _SH.sectionHeader("Media Library", "All your generated images and videos in one place") +
        _SH.card("Images", imageHtml ? '<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:8px;">' + imageHtml + '</div>' : '<p style="color:#475569;font-size:12px;">No images yet. Generated images will appear here automatically.</p>') +
        _SH.card("Videos", '<p style="color:#475569;font-size:12px;">No videos yet. Generated videos will appear here automatically.</p>');
    }).catch(function () { container.innerHTML = _SH.sectionHeader("Media Library") + '<p style="color:#64748b;">Could not load media library.</p>'; });
}

function clearGeneratedImages() {
  if (!confirm("Delete ALL your generated images? This cannot be undone.")) return;
  var st = document.getElementById("clearImgStatus");
  if (st) st.textContent = "Loading imagesΓÇª";
  apiFetch("/api/settings/media", { credentials: "include", headers: authHeaders() })
    .then(function (r) { return r.json(); }).then(function (d) {
      var images = d.images || [];
      if (!images.length) { if (st) st.textContent = "No images to clear."; return; }
      var i = 0;
      function next() {
        if (i >= images.length) { if (st) st.textContent = "Cleared " + images.length + " image(s)."; renderSettingsContent("storage"); return; }
        if (st) st.textContent = "Deleting " + (i + 1) + " of " + images.length + "ΓÇª";
        apiFetch("/api/settings/media", { method: "DELETE", credentials: "include", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify({ url: images[i].url }) })
          .then(function () { i++; next(); })
          .catch(function () { i++; next(); });
      }
      next();
    })
    .catch(function () { if (st) st.textContent = "Could not load images."; });
}

function deleteMedia(url) {
  if (!confirm("Delete this media file?")) return;
  apiFetch("/api/settings/media", { method: "DELETE", credentials: "include", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify({ url: url }) })
    .then(function () { _showSaved(); renderSettingsContent("media"); })
    .catch(function () { alert("Failed to delete."); });
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// STORAGE
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderStorageSection(container) {
  container.innerHTML = _SH.sectionHeader("Storage", "Real-time storage usage");
  apiFetch("/api/settings/storage", { credentials: "include", headers: authHeaders() })
    .then(function (r) { return r.json(); }).then(function (d) {
      var u = d.usage || {};
      var items = [
        { label: "Images", key: "images_mb", color: "#00d4ff" },
        { label: "Videos", key: "videos_mb", color: "#a855f7" },
        { label: "Documents", key: "documents_mb", color: "#22c55e" },
        { label: "Knowledge", key: "knowledge_mb", color: "#eab308" },
        { label: "Memory", key: "memory_mb", color: "#ec4899" },
        { label: "Cache", key: "cache_mb", color: "#64748b" },
      ];
      var bars = items.map(function (item) {
        var val = u[item.key] || 0;
        var pct = u.total_mb > 0 ? Math.min((val / u.total_mb) * 100, 100) : 0;
        return '<div><div style="display:flex;justify-content:space-between;margin-bottom:4px;"><span style="color:#94a3b8;font-size:11px;">' + item.label + '</span><span style="color:#475569;font-size:11px;">' + val + ' MB</span></div><div style="width:100%;height:6px;background:rgba(255,255,255,0.06);border-radius:3px;overflow:hidden;"><div style="width:' + pct + '%;height:100%;background:' + item.color + ';border-radius:3px;transition:width 0.6s;"></div></div></div>';
      }).join("");
      var totalPct = u.used_pct || 0;
      container.innerHTML = _SH.sectionHeader("Storage", "Real-time storage usage") +
        _SH.card("Usage Breakdown", bars + '<div style="margin-top:16px;padding-top:12px;border-top:1px solid rgba(255,255,255,0.06);">' +
          '<div style="display:flex;justify-content:space-between;"><span style="color:#e2e8f0;font-size:13px;font-weight:600;">Total Used</span><span style="color:#e2e8f0;font-size:13px;font-weight:600;">' + (u.total_mb || 0) + ' MB</span></div>' +
          '<div style="display:flex;justify-content:space-between;margin-top:4px;"><span style="color:#64748b;font-size:11px;">Available</span><span style="color:#64748b;font-size:11px;">' + (u.available_mb || 500) + ' MB</span></div>' +
          '<div style="margin-top:10px;width:100%;height:8px;background:rgba(255,255,255,0.06);border-radius:4px;overflow:hidden;"><div style="width:' + Math.min(totalPct, 100) + '%;height:100%;background:linear-gradient(90deg,#00d4ff,#0ea5e9);border-radius:4px;transition:width 0.6s;"></div></div>' +
          '<p style="color:#475569;font-size:10px;margin-top:4px;">' + totalPct + '% of 500 MB used</p></div>') +
        _SH.card("Manage Storage", '<div style="display:flex;gap:8px;flex-wrap:wrap;">' + _SH.btn("Clear Cache", "clearLocalCache()") + _SH.btn("Clear Generated Images", "clearGeneratedImages()") + '</div><span id="clearImgStatus" style="font-size:11px;color:#94a3b8;display:block;margin-top:8px;"></span>');
    }).catch(function () { container.innerHTML = _SH.sectionHeader("Storage") + '<p style="color:#64748b;">Could not load storage info.</p>'; });
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// BILLING
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderBillingSection(container) {
  container.innerHTML = _SH.sectionHeader("Billing", "Manage your subscription ΓÇö Nigerian Naira (Γéª)");
  apiFetch("/api/settings/billing", { credentials: "include", headers: authHeaders() })
    .then(function (r) { return r.json(); }).then(function (d) {
      var plans = d.plans || {};
      var currentPlan = d.plan || "free";
      var usage = d.usage || {};
      var planCards = Object.keys(plans).map(function (key) {
        var p = plans[key];
        var isCurrent = key === currentPlan;
        return '<div style="flex:1;min-width:180px;background:' + (isCurrent ? "rgba(0,212,255,0.06)" : "rgba(255,255,255,0.03)") + ';border:1px solid ' + (isCurrent ? "#00d4ff" : "rgba(255,255,255,0.06)") + ';border-radius:12px;padding:16px;"><div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;"><span style="color:#f1f5f9;font-size:15px;font-weight:700;">' + p.name + '</span>' + (isCurrent ? '<span style="background:rgba(0,212,255,0.15);color:#00d4ff;font-size:9px;padding:2px 6px;border-radius:4px;text-transform:uppercase;">Current</span>' : '') + '</div>' +
          '<p style="color:#00d4ff;font-size:22px;font-weight:800;margin:0 0 10px;">Γéª' + p.price.toLocaleString() + '<span style="font-size:11px;color:#64748b;font-weight:400;">/mo</span></p>' +
          (p.features || []).map(function (f) { return '<div style="display:flex;align-items:center;gap:6px;padding:3px 0;"><span style="color:#22c55e;font-size:12px;">Γ£ô</span><span style="color:#94a3b8;font-size:11px;">' + f + '</span></div>'; }).join("") +
          (isCurrent ? '' : '<div style="margin-top:10px;">' + _SH.btn("Upgrade", "showComingSoon('Upgrade to " + p.name + "')", key === "free" ? "rgba(100,116,139,0.3)" : "rgba(0,212,255,0.8)") + '</div>') + '</div>';
      }).join("");
      container.innerHTML = _SH.sectionHeader("Billing", "Manage your subscription ΓÇö Nigerian Naira (Γéª)") +
        _SH.card("Current Plan: " + (plans[currentPlan] ? plans[currentPlan].name : "Free"), '<div style="display:flex;flex-wrap:wrap;gap:12px;">' + planCards + '</div>') +
        _SH.card("Monthly Usage", '<div style="display:flex;gap:16px;flex-wrap:wrap;">' +
          '<div style="background:rgba(15,23,42,0.5);border-radius:8px;padding:12px;flex:1;min-width:100px;"><p style="color:#94a3b8;font-size:10px;">Chats Used</p><p style="color:#e2e8f0;font-size:18px;font-weight:700;">' + (usage.monthly_chats || 0) + '</p></div>' +
          '<div style="background:rgba(15,23,42,0.5);border-radius:8px;padding:12px;flex:1;min-width:100px;"><p style="color:#94a3b8;font-size:10px;">Images</p><p style="color:#e2e8f0;font-size:18px;font-weight:700;">' + (usage.monthly_images || 0) + '</p></div>' +
          '<div style="background:rgba(15,23,42,0.5);border-radius:8px;padding:12px;flex:1;min-width:100px;"><p style="color:#94a3b8;font-size:10px;">Credits</p><p style="color:#e2e8f0;font-size:18px;font-weight:700;">' + (usage.credits_remaining || 0) + '</p></div></div>') +
        _SH.card("Billing History", '<p style="color:#475569;font-size:12px;">No billing history yet.</p>') +
        _SH.card("Payment Methods", '<p style="color:#475569;font-size:12px;">No payment methods saved. Card, bank transfer, and USSD options coming soon.</p>');
    }).catch(function () { container.innerHTML = _SH.sectionHeader("Billing") + '<p style="color:#64748b;">Could not load billing info.</p>'; });
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// PRIVACY & SECURITY
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderPrivacySection(container) {
  container.innerHTML = _SH.sectionHeader("Privacy & Security", "Control your data and account security") +
    _SH.card("Data Management", '<div style="display:flex;flex-wrap:wrap;gap:8px;">' +
      _SH.btn("Export My Data", "exportMyData()") +
      _SH.btn("Download Data", "exportMyData()") +
      _SH.btn("Delete All Chats", "confirmDeleteChats()", "rgba(239,68,68,0.15)") +
      _SH.btn("Clear Memory", "confirmClearMemory()", "rgba(239,68,68,0.15)") +
      _SH.btn("Clear Local Cache", "clearLocalCache()") + '</div>') +
    _SH.card("Privacy Controls", '<div style="display:flex;flex-direction:column;">' +
      _SH.row("Data Retention", _SH.select(["30 days", "90 days", "1 year", "Forever"], "privacyRetention", "1 year"), "How long ValleyMind keeps your data") + '</div>') +
    _SH.card("Account Actions", '<div style="display:flex;flex-wrap:wrap;gap:8px;">' +
      _SH.btn("Logout", "confirmLogout()", "rgba(239,68,68,0.15)") +
      _SH.btn("Delete Account", "confirmDeleteAccount()", "rgba(239,68,68,0.15)") + '</div>') +
    _SH.card("Security Notes", '<p style="color:#94a3b8;font-size:12px;line-height:1.6;margin:0;">Your data is stored securely. ValleyMind uses encryption for all communications. Regular security audits are performed.</p>');
}

function confirmDeleteChats() {
  if (confirm("Delete all chat history? This cannot be undone.")) {
    apiFetch("/chat/sessions", { method: "DELETE", credentials: "include", headers: authHeaders() })
      .then(function () { location.reload(); }).catch(function () { alert("Failed to delete chats."); });
  }
}

function confirmClearMemory() {
  if (confirm("Clear all long-term memory? This cannot be undone.")) {
    apiFetch("/api/settings/memory-fields", { method: "PUT", credentials: "include", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify({}) })
      .then(function () { alert("Memory cleared."); _showSaved(); }).catch(function () { alert("Failed to clear memory."); });
  }
}

function confirmLogout() { if (confirm("Are you sure you want to log out?")) { logout(); } }
function confirmDeleteAccount() {
  if (!confirm("Permanently delete your account? All your data ΓÇö settings, memory, chats, projects and media ΓÇö will be removed. This cannot be undone.")) return;
  if (!confirm("Are you absolutely sure? This action is final and cannot be reversed.")) return;
  apiFetch("/api/settings/account", { method: "DELETE", credentials: "include", headers: authHeaders() })
    .then(function (r) { return r.json(); }).then(function (d) {
      if (d.status === "success") {
        clearAuthToken();
        location.reload();
      } else {
        alert(d.message || "Could not delete account.");
      }
    }).catch(function () { alert("Connection error. Your account was not deleted."); });
}

function exportMyData() {
  Promise.all([
    apiFetch("/api/settings/profile", { credentials: "include", headers: authHeaders() }).then(function (r) { return r.json(); }),
    apiFetch("/api/settings/memory-fields", { credentials: "include", headers: authHeaders() }).then(function (r) { return r.json(); }),
    apiFetch("/api/settings/projects", { credentials: "include", headers: authHeaders() }).then(function (r) { return r.json(); }),
    apiFetch("/api/settings/usage", { credentials: "include", headers: authHeaders() }).then(function (r) { return r.json(); }),
  ]).then(function (results) {
    var data = {
      exported_at: new Date().toISOString(),
      profile: (results[0] && results[0].profile) || {},
      memory: (results[1] && results[1].fields) || {},
      projects: (results[2] && results[2].projects) || [],
      usage: (results[3] && results[3].usage) || {},
    };
    var blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a"); a.href = url; a.download = "valleymind-export.json"; a.click();
    URL.revokeObjectURL(url);
  }).catch(function () { alert("Could not export data."); });
}

function clearLocalCache() {
  localStorage.removeItem("valleymind_sessions_cache");
  localStorage.removeItem("valleymind_last_chat_id");
  localStorage.removeItem("pinnedSessions");
  alert("Local cache cleared.");
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// LANGUAGE & REGION
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

// The 16 supported response languages (contact core/african_culture.py for tiers).
// Value = canonical ISO code persisted as `response_language`.
var CULTURAL_LANGUAGES = [
  { value: "en",  label: "English" },
  { value: "pcm", label: "Nigerian Pidgin (Naija)" },
  { value: "ig",  label: "Igbo" },
  { value: "yo",  label: "Yoruba" },
  { value: "ha",  label: "Hausa" },
  { value: "sw",  label: "Swahili (Kiswahili)" },
  { value: "zu",  label: "Zulu (isiZulu)" },
  { value: "xh",  label: "Xhosa (isiXhosa)" },
  { value: "af",  label: "Afrikaans" },
  { value: "st",  label: "Sesotho" },
  { value: "tn",  label: "Setswana" },
  { value: "nso", label: "Sepedi" },
  { value: "nr",  label: "isiNdebele" },
  { value: "ss",  label: "siSwati" },
  { value: "ve",  label: "Tshivenda" },
  { value: "ts",  label: "Xitsonga" }
];

// Effective response-language value: prefer the stored canonical code, but
// fall back gracefully to any legacy name selection.
function _effectiveResponseLang(data) {
  var code = data.response_language;
  if (code) {
    for (var i = 0; i < CULTURAL_LANGUAGES.length; i++) {
      if (CULTURAL_LANGUAGES[i].value === code) return code;
    }
  }
  var legacy = data.language;
  var idx = {
    "Nigerian Pidgin": "pcm", "Igbo": "ig", "Yoruba": "yo", "Hausa": "ha",
    "Swahili": "sw", "Zulu": "zu", "Xhosa": "xh", "Afrikaans": "af"
  };
  if (legacy && idx[legacy]) return idx[legacy];
  return "en";
}

function renderLanguageSection(container) {
  container.innerHTML = _SH.sectionHeader("Language & Region", "How the AI talks to you");
  settingsApiGet("language").then(function (d) {
    var data = d.data || {};
    var resp = _effectiveResponseLang(data);
    container.innerHTML = _SH.sectionHeader("Language & Region", "How the AI talks to you") +
      _SH.card("Response Language", '<p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Reply Language ΓÇö the AI answers in this language</p>' + _SH.select(CULTURAL_LANGUAGES, "langResponseLang", resp)) +
      _SH.card("Region & Formatting", '<div style="display:flex;gap:10px;"><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Region</p>' + _SH.select(["Nigeria", "United States", "United Kingdom", "Canada", "Australia", "Germany", "France", "Other"], "langRegion", data.region) + '</div><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Time Zone</p>' + _SH.select(["UTC+1 (WAT)", "UTC+0 (GMT)", "UTC-5 (EST)", "UTC-8 (PST)", "UTC+2 (CEST)", "UTC+8 (SGT)", "UTC+9 (JST)"], "langTimezone", data.timezone) + '</div></div>' +
        '<div style="height:10px;"></div><div style="display:flex;gap:10px;"><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Date Format</p>' + _SH.select(["DD/MM/YYYY", "MM/DD/YYYY", "YYYY-MM-DD"], "langDateFormat", data.date_format) + '</div><div style="flex:1;"><p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Currency</p>' + _SH.select(["NGN (Γéª)", "USD ($)", "EUR (Γé¼)", "GBP (┬ú)"], "langCurrency", data.currency) + '</div></div>') +
      '<div style="margin-top:4px;">' + _SH.btn("Save", "saveLanguagePrefs()", "rgba(0,212,255,0.8)") + _SH.statusSpan("langStatus") + '</div>';
  }).catch(function () { container.innerHTML = _SH.sectionHeader("Language & Region") + '<p style="color:#64748b;">Could not load language settings.</p>'; });
}

function saveLanguagePrefs() {
  _saveSettingsAndShow("language", {
    response_language: _getVal("langResponseLang"), language: _getVal("langResponseLang"),
    region: _getVal("langRegion"), timezone: _getVal("langTimezone"),
    date_format: _getVal("langDateFormat"), currency: _getVal("langCurrency"),
  }, "langStatus");
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// CULTURE ΓÇö keeps cultural identity INDEPENDENT from response language
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

var CULTURAL_IDENTITIES = [
  { value: "none",          label: "No specific cultural preference" },
  { value: "igbo",          label: "Igbo" },
  { value: "yoruba",        label: "Yoruba" },
  { value: "hausa",         label: "Hausa" },
  { value: "nigerian",      label: "Nigerian (broader Nigerian)" },
  { value: "akan",          label: "Akan" },
  { value: "swahili_ea",    label: "Swahili / East African" },
  { value: "zulu",          label: "Zulu" },
  { value: "xhosa",         label: "Xhosa" },
  { value: "south_african", label: "South African / Southern African" },
  { value: "other_african", label: "Other African" },
  { value: "custom",        label: "Custom / Other" }
];

function renderCultureSection(container) {
  container.innerHTML = _SH.sectionHeader("Culture", "Cultural identity & how the AI grounds its wisdom");
  settingsApiGet("culture").then(function (d) {
    var data = d.data || {};
    container.innerHTML = _SH.sectionHeader("Culture", "Cultural identity & how the AI grounds its wisdom") +
      '<p style="color:#64748b;font-size:12px;margin:0 0 14px;">Cultural identity is <b>separate</b> from response language and is never inferred from your name, location, accent or appearance. Choose only what you want the AI to reflect.</p>' +
      _SH.card("Cultural Identity", '<p style="color:#94a3b8;font-size:10px;margin:0 0 4px;">Which cultural tradition should the AI reflect in its wisdom?</p>' + _SH.select(CULTURAL_IDENTITIES, "cultureIdentity", data.cultural_identity || "")) +
      _SH.card("Cultural Wisdom", _SH.row("Use cultural adages & proverbs", _SH.toggle("cultureAdages", data.use_cultural_adages !== false), "When relevant, the AI may weave in proverbs from your chosen culture ΓÇö never forced, never as scientific/medical/legal evidence.")) +
      '<div style="margin-top:4px;">' + _SH.btn("Save", "saveCulturePrefs()", "rgba(0,212,255,0.8)") + _SH.statusSpan("cultureStatus") + '</div>';
  }).catch(function () { container.innerHTML = _SH.sectionHeader("Culture") + '<p style="color:#64748b;">Could not load cultural settings.</p>'; });
}

function saveCulturePrefs() {
  _saveSettingsAndShow("culture", {
    cultural_identity: _getVal("cultureIdentity") || "",
    use_cultural_adages: document.getElementById("cultureAdages") ? document.getElementById("cultureAdages").checked : true,
  }, "cultureStatus");
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// INTEGRATIONS
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderIntegrationsSection(container) {
  var integrations = [
    { name: "Google Drive", desc: "Connect your Google Drive files" },
    { name: "OneDrive", desc: "Access Microsoft OneDrive documents" },
    { name: "Dropbox", desc: "Link your Dropbox storage" },
    { name: "GitHub", desc: "Import code repositories" },
    { name: "Notion", desc: "Sync your Notion workspace" },
    { name: "Calendar", desc: "Connect your calendar for scheduling" },
  ];
  container.innerHTML = _SH.sectionHeader("Integrations", "Connect ValleyMind to your favorite tools") +
    _SH.card("Available Integrations", integrations.map(function (i) {
      return '<div style="display:flex;align-items:center;gap:12px;padding:12px;background:rgba(15,23,42,0.5);border-radius:8px;margin-bottom:6px;"><div style="flex:1;"><span style="color:#e2e8f0;font-size:13px;font-weight:600;">' + i.name + '</span><p style="color:#64748b;font-size:11px;margin:2px 0 0;">' + i.desc + '</p></div><span style="background:rgba(100,116,139,0.15);color:#64748b;font-size:9px;padding:3px 8px;border-radius:4px;text-transform:uppercase;">Coming Soon</span></div>';
    }).join("")) +
    _SH.card("Future Integrations", '<p style="color:#64748b;font-size:12px;margin:0;">More integrations are in development: Slack, Discord, Trello, Figma, and more.</p>');
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// EXTENSIONS
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function renderExtensionsSection(container) {
  container.innerHTML = _SH.sectionHeader("Extensions", "Extend ValleyMind with plugins and extensions") +
    _SH.card("Extension Store", '<div style="text-align:center;padding:24px 0;"><p style="color:#e2e8f0;font-size:15px;font-weight:600;margin:12px 0 4px;">Extension Marketplace</p><p style="color:#64748b;font-size:12px;max-width:400px;margin:0 auto;">The ValleyMind Extension Store is coming soon. Developers will be able to create and publish plugins.</p><div style="margin-top:16px;display:flex;justify-content:center;gap:8px;flex-wrap:wrap;">' +
      _SH.badge("Custom LLM Connectors") + _SH.badge("Data Sources") + _SH.badge("Export Formats") + _SH.badge("Workflow Automation") + _SH.badge("Custom Tools") + '</div></div>') +
    _SH.card("Installed Extensions", '<p style="color:#475569;font-size:12px;">No extensions installed yet.</p>');
}

// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ
// USAGE
// ΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉΓòÉ

function _usageMeter(label, used, limit) {
  var pct = limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  var over = limit > 0 && used >= limit;
  var barColor = over ? "#f43f5e" : (pct >= 80 ? "#f59e0b" : "#00d4ff");
  return '<div style="background:rgba(15,23,42,0.5);border-radius:10px;padding:14px;flex:1;min-width:150px;">' +
    '<p style="color:#94a3b8;font-size:10px;text-transform:uppercase;letter-spacing:0.08em;">' + label + '</p>' +
    '<p style="color:#e2e8f0;font-size:22px;font-weight:700;margin:2px 0 8px;">' + used +
      ' <span style="color:#475569;font-size:13px;font-weight:500;">/ ' + limit + '</span></p>' +
    '<div style="height:6px;border-radius:99px;background:rgba(255,255,255,0.07);overflow:hidden;">' +
      '<div style="height:100%;width:' + pct + '%;background:' + barColor + ';transition:width 0.3s;"></div></div>' +
    '</div>';
}

function renderUsageSection(container) {
  container.innerHTML = _SH.sectionHeader("Usage", "Your ValleyMind activity overview");
  apiFetch("/api/settings/usage", { credentials: "include", headers: authHeaders() })
    .then(function (r) { return r.json(); }).then(function (d) {
      var u = d.usage || {};
      var tier = (u.tier || "free");
      var tierBadge = '<span style="display:inline-block;padding:3px 10px;border-radius:999px;font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:0.1em;margin-left:8px;' +
        (tier === "paid" ? 'background:rgba(0,212,255,0.15);color:#00d4ff;border:1px solid rgba(0,212,255,0.3);' : 'background:rgba(148,163,184,0.12);color:#94a3b8;border:1px solid rgba(148,163,184,0.2);') + '">' + tier + ' tier</span>';
      container.innerHTML = _SH.sectionHeader("Usage", "Your ValleyMind activity overview") +
        _SH.card("Generation Limits" + tierBadge, '<div style="display:flex;gap:12px;flex-wrap:wrap;">' +
          _usageMeter("Images", u.images_generated || 0, u.images_limit || 0) +
          _usageMeter("Videos", u.videos_generated || 0, u.videos_limit || 0) +
          '</div>') +
        _SH.card("Activity Overview", '<div style="display:flex;gap:12px;flex-wrap:wrap;">' +
          '<div style="background:rgba(15,23,42,0.5);border-radius:10px;padding:14px;flex:1;min-width:120px;"><p style="color:#94a3b8;font-size:10px;text-transform:uppercase;">Chat Sessions</p><p style="color:#e2e8f0;font-size:22px;font-weight:700;">' + (u.chat_sessions || 0) + '</p></div>' +
          '<div style="background:rgba(15,23,42,0.5);border-radius:10px;padding:14px;flex:1;min-width:120px;"><p style="color:#94a3b8;font-size:10px;text-transform:uppercase;">Messages</p><p style="color:#e2e8f0;font-size:22px;font-weight:700;">' + (u.chat_messages || 0) + '</p></div>' +
          '<div style="background:rgba(15,23,42,0.5);border-radius:10px;padding:14px;flex:1;min-width:120px;"><p style="color:#94a3b8;font-size:10px;text-transform:uppercase;">Memory</p><p style="color:#e2e8f0;font-size:22px;font-weight:700;">' + (u.memory_entries || 0) + '</p></div>' +
          '<div style="background:rgba(15,23,42,0.5);border-radius:10px;padding:14px;flex:1;min-width:120px;"><p style="color:#94a3b8;font-size:10px;text-transform:uppercase;">Storage</p><p style="color:#e2e8f0;font-size:22px;font-weight:700;">' + (u.storage_mb || 0) + ' MB</p></div></div>') +
        _SH.card("Recent Sessions", '<div style="max-height:300px;overflow-y:auto;">' +
          ((u.sessions || []).length > 0 ? u.sessions.slice(0, 20).map(function (s) {
            return '<div style="display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid rgba(255,255,255,0.04);"><span style="color:#e2e8f0;font-size:11px;">' + (s.title || "Untitled") + '</span><span style="color:#475569;font-size:10px;">' + _pluralize(s.message_count || 0, "msg") + '</span></div>';
          }).join("") : '<p style="color:#475569;font-size:12px;">No sessions yet.</p>') + '</div>');
    }).catch(function () { container.innerHTML = _SH.sectionHeader("Usage") + '<p style="color:#64748b;">Could not load usage data.</p>'; });
}

// ΓöÇΓöÇ Open/Close Settings ΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇ

window.openSettings = function () {
  window.openSettingsSection("account");
};

// Open Settings straight to a named section (used by the companion's task
// launch to surface Settings ΓåÆ Companion). Kept as one path so the overlay,
// nav build and section render can never drift apart.
window.openSettingsSection = function (id) {
  var overlay = document.getElementById("settingsOverlay");
  if (overlay) overlay.style.display = "flex";
  buildSettingsNav();
  switchSettingsSection(id || "account");
};

window.closeSettings = function () {
  var overlay = document.getElementById("settingsOverlay");
  if (overlay) overlay.style.display = "none";
};

// =====================================================================
// VMRichRender - safe, intelligent response formatting (vm-fix19)
// Reuses the already-loaded `marked` (v9.1.6) CDN script: no new deps.
// Renders assistant replies as structured HTML: headings, paragraphs,
// emphasis, lists/checklists, blockquotes, code blocks, tables, images.
// vm-fix19: converts dash-row/ASCII tables (incl. fenced tabular blocks)
// to real <table>; strips stray unrendered markdown markers from display
// text (never inside <pre>/<code>). All output passes through a whitelist
// sanitizer so no script, event handler, or javascript: URL can execute.
// =====================================================================
window.VMRichRender = (function () {
  "use strict";

  var ALLOWED_TAGS = {
    h1:1,h2:1,h3:1,h4:1,h5:1,h6:1,p:1,br:1,hr:1,
    ul:1,ol:1,li:1,blockquote:1,pre:1,code:1,
    strong:1,em:1,b:1,i:1,a:1,
    table:1,thead:1,tbody:1,tr:1,th:1,td:1,
    img:1,input:1,div:1,span:1,sub:1,sup:1,
    // Stage 3 interactive / rich components (custom elements, sanitized safely).
    vm:1, "vm-choice":1, "vm-circle":1, "vm-card":1, "vm-copybox":1,
    "vm-card-title":1, "vm-card-desc":1, "vm-card-img":1,
    sub:1, sup:1, small:1,
  };
  // Only these presentation classes survive sanitization (never arbitrary CSS).
  var ALLOWED_CLASSES = {
    "vm-cite":1, "vm-cite-pill":1,
    "vm-entity-list":1, "vm-entity-row":1, "vm-entity-logo":1,
    "vm-entity-logo-img":1, "vm-entity-monogram":1, "vm-entity-body":1,
    "vm-entity-title":1, "vm-entity-subtitle":1, "vm-entity-desc":1,
    "vm-standalone-media":1,
  };
  var ALLOWED_ATTRS = {
    a: { href:1, title:1, target:1, rel:1, "data-vm-cite":1 },
    span: { "data-vm-cite":1 },
    img: { src:1, alt:1, title:1, loading:1, onerror:1 },
    video: { src:1, controls:1, playsinline:1, preload:1 },
    input: { type:1, checked:1, disabled:1, readonly:1 },
    th: { colspan:1, rowspan:1 },
    td: { colspan:1, rowspan:1 },
    // Data attributes carry labels/values for interactive components (safe, non-executable).
    "vm-choice": { "data-value":1, "data-label":1, "data-selected":1, "data-context":1, "data-confirm-generation":1 },
    "vm-circle": { "data-value":1, "data-label":1, "data-selected":1 },
    "vm-card": { "data-href":1 },
    "vm-copybox": {},
  };
  var DROP_TAGS = { script:1,style:1,noscript:1,iframe:1,object:1,embed:1,
    form:1,button:1,textarea:1,canvas:1,svg:1,math:1 };

  function escapeHtml(text) {
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  function isSafeUrl(value) {
    var v = String(value || "").trim();
    return v.slice(0, 7) === "http://" || v.slice(0, 8) === "https://";
  }

  // Stricter than isSafeUrl: a logo field must be a real absolute http(s) URL,
  // not prose that happens to start with "https://" in a malformed LLM row.
  function isHttpUrl(value) {
    var v = decodeEntities(value || "").trim();
    if (!/^https?:\/\/\S+$/i.test(v)) return false;
    try {
      var parsed = new URL(v);
      return (parsed.protocol === "http:" || parsed.protocol === "https:") && !!parsed.hostname;
    } catch (e) {
      return /^https?:\/\/[^/?#\s]+/i.test(v);
    }
  }

  function unwrap(el) {
    var parent = el.parentNode;
    if (!parent) { el.remove(); return; }
    var frag = document.createDocumentFragment();
    while (el.firstChild) frag.appendChild(el.firstChild);
    if (frag.firstChild) parent.insertBefore(frag, el);
    el.remove();
  }

  function sanitizeHtml(html) {
    try {
      var doc = new DOMParser().parseFromString(html, "text/html");
      var walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_COMMENT, null, false);
      var nodes = [], n;
      while ((n = walker.nextNode())) nodes.push(n);
      for (var i = 0; i < nodes.length; i++) {
        var el = nodes[i];
        if (el.nodeType === 8) { el.remove(); continue; }
        var tag = el.tagName && el.tagName.toLowerCase();
        if (DROP_TAGS[tag]) { el.remove(); continue; }
        if (!ALLOWED_TAGS[tag]) { unwrap(el); continue; }
        var attrs = el.attributes;
        for (var j = attrs.length - 1; j >= 0; j--) {
          var a = attrs[j];
          var name = a.name.toLowerCase();
          // Allow only two narrowly-scoped inline handlers:
          //  - img onerror that merely hides a broken image
          //  - citation pill onclick that only stops event propagation
          if (name === "onerror" && tag === "img" && /this\.style\.display\s*=\s*['"]none['"]/.test(a.value || "")) {
            // keep this specific safe handler
            continue;
          } else if (name === "onclick" && tag === "a" && /^event\s*\.\s*stopPropagation\s*\(\s*\)\s*;?$/i.test(String(a.value || ""))) {
            // keep the safe, non-navigating citation pill handler
            continue;
          } else if (name.slice(0, 2) === "on") { el.removeAttribute(name); continue; }
          if (name === "style") { el.removeAttribute(name); continue; }
          if (name === "class") {
            var cls = String(a.value || "").split(/\s+/);
            for (var ci = 0; ci < cls.length; ci++) {
              if (cls[ci] && !ALLOWED_CLASSES[cls[ci]]) { el.removeAttribute(name); break; }
            }
            continue;
          }
          if (name === "target" && a.value !== "_blank") { el.removeAttribute(name); continue; }
          if (name === "rel" && !/^(noopener|noreferrer)(?:\s+(noopener|noreferrer))*$/.test(String(a.value || ""))) { el.removeAttribute(name); continue; }
          // GFM column alignment arrives from marked as align="left|center|right".
          // Keep only those values; anything else is dropped. The matching
          // text-align is applied by CSS (style attributes are stripped above).
          if (name === "align" && (tag === "th" || tag === "td")) {
            if (!/^(left|center|right)$/i.test(a.value || "")) el.removeAttribute(name);
            continue;
          }
          var keep = false;
          if (/^data-vm-entity-(name|domain|logo|url)$/.test(name)) keep = true;
          if (ALLOWED_ATTRS[tag] && ALLOWED_ATTRS[tag][name]) keep = true;
          else if ((name === "href" || name === "src") && isSafeUrl(a.value)) keep = true;
          else if (name === "alt" || name === "title" || name === "colspan" || name === "rowspan" || name === "loading" || name === "preload" || name === "controls" || name === "playsinline") keep = true;
          if (!keep) el.removeAttribute(name);
        }
      }
      return doc.body.innerHTML || "";
    } catch (e) {
      return "";
    }
  }

  // vm-fix19: detect and convert text/ASCII tables to markdown pipe tables
  function _splitTableRow(line) {
    var l = String(line || '').replace(/^\s+|\s+$/g, '');
    if (l.charAt(0) === '|') l = l.slice(1);
    if (l.charAt(l.length - 1) === '|') l = l.slice(0, -1);
    return l.split('|').map(function (c) { return c.replace(/^\s+|\s+$/g, ''); });
  }
  function _isSepRow(line) {
    var t = String(line || '').replace(/^\s+|\s+$/g, '');
    return /^[\|\s\-:=+]+$/.test(t) && /-/.test(t) && t.length >= 3;
  }
  function _isPipeRow(line) {
    var t = String(line || '');
    return t.indexOf('|') !== -1 && _splitTableRow(t).length >= 2;
  }
  function _pipeTableFromLines(lines) {
    if (!lines || lines.length < 2) return null;
    var rows = [];
    for (var i = 0; i < lines.length; i++) {
      var ln = lines[i];
      if (_isSepRow(ln)) continue;
      if (!_isPipeRow(ln) && !/\S/.test(ln)) continue;
      rows.push(_splitTableRow(ln));
    }
    if (rows.length < 2) return null;
    var cols = 0;
    for (var r = 0; r < rows.length; r++) if (rows[r].length > cols) cols = rows[r].length;
    if (cols < 2) return null;
    for (var r2 = 0; r2 < rows.length; r2++) while (rows[r2].length < cols) rows[r2].push('');
    var out = [];
    out.push('| ' + rows[0].join(' | ') + ' |');
    var sep = []; for (var c = 0; c < cols; c++) sep.push('---');
    out.push('| ' + sep.join(' | ') + ' |');
    for (var d = 1; d < rows.length; d++) out.push('| ' + rows[d].join(' | ') + ' |');
    return out.join('\n');
  }
  function _asciiTableFromLines(lines) {
    // Handle +---+---+ bordered or dash-separated aligned columns
    var clean = [];
    for (var i = 0; i < lines.length; i++) {
      var ln = String(lines[i] || '');
      if (/^\s*[+\-=]+\s*$/.test(ln)) continue; // border/separator
      if (!/\S/.test(ln)) continue;
      clean.push(ln);
    }
    if (clean.length < 2) return null;
    // Try splitting by 2+ spaces or tabs
    var rows = clean.map(function (ln) {
      return ln.replace(/^\s+|\s+$/g, '').split(/\s{2,}|\t+/).map(function (c) { return c.replace(/^\s+|\s+$/g, ''); });
    });
    var cols = 0;
    for (var r = 0; r < rows.length; r++) if (rows[r].length > cols) cols = rows[r].length;
    if (cols < 2) return null;
    for (var r2 = 0; r2 < rows.length; r2++) while (rows[r2].length < cols) rows[r2].push('');
    var out = [];
    out.push('| ' + rows[0].join(' | ') + ' |');
    var sep = []; for (var c = 0; c < cols; c++) sep.push('---');
    out.push('| ' + sep.join(' | ') + ' |');
    for (var d = 1; d < rows.length; d++) out.push('| ' + rows[d].join(' | ') + ' |');
    return out.join('\n');
  }
  function _convertTabularText(text) {
    if (!text) return text;
    var t = String(text);
    // 1) Convert fenced blocks that contain tabular content
    t = t.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, function (m, lang, body) {
      var lines = body.split(/\r?\n/);
      var hasSep = false, pipeLines = 0;
      for (var i = 0; i < lines.length; i++) {
        if (_isSepRow(lines[i]) || /^\s*[+\-=]{3,}\s*$/.test(lines[i])) hasSep = true;
        if (_isPipeRow(lines[i])) pipeLines++;
      }
      var looksTabular = (pipeLines >= 2 && hasSep) || (pipeLines >= 3);
      // Also detect space-aligned dash tables like the screenshot
      var hasDashSep = /[-]{3,}/.test(body) && /\n/.test(body);
      var multiColSpace = 0;
      for (var j = 0; j < lines.length; j++) {
        if (/\S\s{2,}\S/.test(lines[j])) multiColSpace++;
      }
      var looksAscii = hasDashSep && multiColSpace >= 2 && lines.length >= 3;
      if (looksTabular) {
        var tbl = _pipeTableFromLines(lines);
        if (tbl) return '\n' + tbl + '\n';
      }
      if (looksAscii) {
        var tbl2 = _asciiTableFromLines(lines);
        if (tbl2) return '\n' + tbl2 + '\n';
      }
      return m; // keep original fence
    });
    // 2) Convert unfenced pipe tables that marked might miss (rare) - leave as-is for marked
    // 3) Convert unfenced ASCII dash tables
    var lines = t.split(/\r?\n/);
    var out = [], buf = [], inAscii = false;
    function flushAscii() {
      if (buf.length >= 3) {
        var hasDash = false, multi = 0;
        for (var k = 0; k < buf.length; k++) {
          if (/[-=]{3,}/.test(buf[k])) hasDash = true;
          if (/\S\s{2,}\S/.test(buf[k])) multi++;
        }
        if (hasDash && multi >= 2) {
          var tbl = _asciiTableFromLines(buf);
          if (tbl) { out.push(tbl); buf = []; inAscii = false; return; }
        }
      }
      for (var b = 0; b < buf.length; b++) out.push(buf[b]);
      buf = []; inAscii = false;
    }
    for (var i = 0; i < lines.length; i++) {
      var ln = lines[i];
      var isTableLine = /^\s*[+\-|=]/.test(ln) || /\S\s{2,}\S/.test(ln) || /[-=]{3,}/.test(ln);
      if (isTableLine) { inAscii = true; buf.push(ln); }
      else { if (inAscii) flushAscii(); out.push(ln); }
    }
    if (inAscii) flushAscii();
    return out.join('\n');
  }
  function _stripStrayMarkdown(html) {
    // Final pass: strip stray unrendered ** or leading # from display text
    // nodes only (never inside <pre>/<code>). Item 10.
    try {
      var doc = new DOMParser().parseFromString(html, 'text/html');
      var walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT, null, false);
      var nodes = [], n;
      while ((n = walker.nextNode())) nodes.push(n);
      for (var i = 0; i < nodes.length; i++) {
        var node = nodes[i];
        var parent = node.parentNode;
        var inPre = false;
        var p = parent;
        while (p && p !== doc.body) {
          var tag = p.tagName && p.tagName.toLowerCase();
          if (tag === 'pre' || tag === 'code') { inPre = true; break; }
          p = p.parentNode;
        }
        if (inPre) continue;
        var t = node.textContent || '';
        var t2 = t.replace(/\*\*/g, '').replace(/(^|\s)#{1,6}\s/g, '$1');
        if (t2 !== t) node.textContent = t2;
      }
      return doc.body.innerHTML || html;
    } catch (e) { return html; }
  }

  // Modern citation + entity presentation helpers ---------------------------
  function decodeEntities(text) {
    return String(text == null ? "" : text)
      .replace(/&quot;/gi, '"')
      .replace(/&#0*39;?/gi, "'")
      .replace(/&apos;/gi, "'")
      .replace(/&nbsp;/gi, " ")
      .replace(/&amp;/gi, "&")
      .replace(/&lt;/gi, "<")
      .replace(/&gt;/gi, ">");
  }

  function sourceSlug(name) {
    var s = decodeEntities(name || "").toLowerCase()
      .replace(/^[【\[]+|[】\]]+$/g, "")
      .replace(/\.(com|org|net|io|co|uk|tv|me|ai|fm|de|fr|es|it|jp|ca|au|xyz|info|biz|edu|gov)$/i, "");
    s = s.replace(/[^a-z0-9]+/g, "");
    return s.slice(0, 24) || "source";
  }

  function hostnameFromUrl(url) {
    var v = decodeEntities(url || "").trim();
    if (!v) return "";
    try {
      return new URL(v).hostname.replace(/^www\./i, "").toLowerCase();
    } catch (e) {
      var m = v.match(/^https?:\/\/([^\/?#]+)/i);
      return m ? m[1].replace(/^www\./i, "").toLowerCase() : "";
    }
  }

  function normalizedSourceText(value) {
    return decodeEntities(value || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
  }

  function sourcePool(sources) {
    return Array.isArray(sources) ? sources.filter(function (s) { return !!s; }) : [];
  }

  /* Match a pill slug (azlabs, benchlm, liverpoolfc) against title / domain /
     name / URL hostname, case-insensitively. */
  function findSourceForCitation(label, sources) {
    var slug = sourceSlug(label);
    if (!slug || slug === "source") return null;
    var pool = sourcePool(sources);

    for (var i = 0; i < pool.length; i++) {
      var s = pool[i];
      var fields = [s.domain, s.name, s.title, s.site_name, s.publisher, hostnameFromUrl(s.url)];
      for (var j = 0; j < fields.length; j++) {
        if (fields[j] && sourceSlug(fields[j]) === slug) return s;
      }
    }
    for (var k = 0; k < pool.length; k++) {
      var src = pool[k];
      var hay = normalizedSourceText([
        src.title, src.domain, src.name, src.site_name, src.publisher, hostnameFromUrl(src.url)
      ].join(" "));
      if (hay && hay.indexOf(slug) !== -1) return src;
    }
    return null;
  }

  function citationUrlFor(label, sources) {
    var match = findSourceForCitation(label, sources);
    return match && isSafeUrl(match.url) ? match.url : "";
  }

  /* A raw bracket dump such as [domain.com; domain2.com] must become two clean
     pills, never one garbled label or a broken spacer in the middle of prose. */
  function citationLabels(label) {
    return String(label || "")
      .split(/\s*[;,|]\s+/)
      .map(function (part) { return part.trim(); })
      .filter(function (part) { return !!part; });
  }

  function citePillHtml(label, sources) {
    return citationLabels(label).map(function (part) {
      var slug = sourceSlug(part);
      var url = citationUrlFor(part, sources);
      var anchorAttrs = url
        ? ' href="' + escapeHtml(url) + '" target="_blank" rel="noopener noreferrer"'
        : ' href="#sources"';
      return '<a class="vm-cite-pill"' + anchorAttrs +
        ' data-vm-cite="' + escapeHtml(slug) + '" onclick="event.stopPropagation()">' +
        escapeHtml(slug) + '</a>';
    }).join(" ");
  }

  /* Adjacent copies of the same citation usually mean the model emitted the
     marker twice ([sirumors] [sirumors]). Keep one so pills never appear twice
     in a row inside a paragraph, entity description, or message footer. */
  function dedupeAdjacentCitePills(html) {
    var out = String(html || "");
    var re = /(<a\s+class="vm-cite-pill"[^>]*\bdata-vm-cite="([^"]+)"[^>]*>[^<]*<\/a>)(\s*(?:<br\s*\/?>\s*)?)(<a\s+class="vm-cite-pill"[^>]*\bdata-vm-cite="([^"]+)"[^>]*>[^<]*<\/a>)/gi;
    for (var pass = 0; pass < 8; pass++) {
      var changed = false;
      out = out.replace(re, function (match, first, firstSlug, gap, second, secondSlug) {
        if (String(firstSlug).toLowerCase() === String(secondSlug).toLowerCase()) {
          changed = true;
          return first + " ";
        }
        return match;
      });
      if (!changed) break;
    }
    return out;
  }

  /* Render citation markers inside short text such as .vm-entity-desc without
     nesting anchors (the title/logo already link to the source). */
  function renderInlineCitationHtml(value, sources) {
    var text = decodeEntities(value || "").trim();
    if (!text) return "";
    var escaped = escapeHtml(text);
    var html = escaped.replace(CITE_RE, function (m, bracket, plain) {
      return citePillHtml(bracket || plain || "", sources);
    });
    return dedupeAdjacentCitePills(html);
  }

  /* Keep pills inline when a model dumps citation markers on their own lines. */
  function compactCitationPills(html) {
    var out = String(html || "");
    out = out.replace(/(<\/a>)\s*(?:<br\s*\/?>\s*)+(?=<a\s+class="vm-cite-pill")/gi, "$1 ");
    out = dedupeAdjacentCitePills(out);
    var citationOnlyParagraph = /<p>(?:\s*<a\s+class="vm-cite-pill"[^>]*>[^<]*<\/a>\s*)+<\/p>/i;
    out = out.replace(/<\/p>\s*(<p>(?:\s*<a\s+class="vm-cite-pill"[^>]*>[^<]*<\/a>\s*)+<\/p>)/gi,
      function (match, para) {
        if (!citationOnlyParagraph.test(para)) return match;
        var inner = para.replace(/^<p>/i, "").replace(/<\/p>$/i, "").trim();
        return inner + "</p>";
      });
    return out;
  }

  function separatorsBetween(startEl, endEl) {
    var nodes = [];
    var node = startEl && startEl.nextSibling;
    while (node && node !== endEl) {
      if (node.nodeType === 3 && !String(node.nodeValue || "").trim()) {
        nodes.push(node);
      } else if (node.nodeType === 1 && String(node.nodeName || "").toUpperCase() === "BR") {
        nodes.push(node);
      } else {
        return null;
      }
      node = node.nextSibling;
    }
    return node === endEl ? nodes : null;
  }

  function dedupeCitePillsInRoot(rootEl) {
    if (!rootEl || typeof rootEl.querySelectorAll !== "function") return;
    var pills = Array.prototype.slice.call(rootEl.querySelectorAll(".vm-cite-pill"));
    var last = null;
    for (var i = 0; i < pills.length; i++) {
      var pill = pills[i];
      if (!pill || !pill.parentNode) continue;
      var label = (pill.getAttribute && pill.getAttribute("data-vm-cite")) || pill.textContent || "";
      var lastLabel = last && ((last.getAttribute && last.getAttribute("data-vm-cite")) || last.textContent || "");
      if (last && last.parentNode === pill.parentNode &&
          String(label).toLowerCase() === String(lastLabel).toLowerCase()) {
        var separators = separatorsBetween(last, pill);
        if (separators) {
          separators.forEach(function (node) {
            if (node.parentNode) node.parentNode.removeChild(node);
          });
          if (pill.parentNode) pill.parentNode.removeChild(pill);
          continue;
        }
      }
      last = pill;
    }
  }

  /* Re-run after async source metadata arrives: upgrade every rendered pill to
     a real source link; unmatched pills open the shared sources drawer. */
  function hydrateCitePills(rootEl, sources) {
    if (!rootEl || typeof rootEl.querySelectorAll !== "function") return;
    var pool = sourcePool(sources);
    if (pool.length && typeof window !== "undefined") {
      try { window.VM_LAST_SOURCES = pool; } catch (e) {}
    }
    dedupeCitePillsInRoot(rootEl);
    var pills = rootEl.querySelectorAll(".vm-cite-pill");
    for (var i = 0; i < pills.length; i++) {
      var pill = pills[i];
      var label = (pill.getAttribute && pill.getAttribute("data-vm-cite")) || pill.textContent || "";
      var url = citationUrlFor(label, pool);
      if (url && typeof pill.setAttribute === "function") {
        pill.setAttribute("href", url);
        pill.setAttribute("target", "_blank");
        pill.setAttribute("rel", "noopener noreferrer");
        if (pill.setAttribute) pill.setAttribute("title", label);
        pill.onclick = function (e) { if (e && e.stopPropagation) e.stopPropagation(); };
      } else {
        if (pill.setAttribute) {
          pill.setAttribute("href", "#sources");
          pill.setAttribute("title", "View sources for " + label);
        }
        if (pill.removeAttribute) {
          pill.removeAttribute("target");
          pill.removeAttribute("rel");
        }
        pill.onclick = function (e) {
          if (e) {
            if (e.preventDefault) e.preventDefault();
            if (e.stopPropagation) e.stopPropagation();
          }
          if (typeof window !== "undefined" && typeof window.VMOpenSourcesDrawer === "function") {
            window.VMOpenSourcesDrawer(rootEl, pool);
          }
        };
      }
    }
  }

  /* Fallback for pills rendered before metadata arrives (or with no match):
     a delegated handler keeps every pill clickable. hydrateCitePills attaches a
     more specific handler once sources are known, which marks the event handled. */
  if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
    document.addEventListener("click", function (ev) {
      if (!ev || ev.defaultPrevented) return;
      var target = ev.target;
      if (!target || typeof target.closest !== "function") return;
      var pill = target.closest(".vm-cite-pill");
      if (!pill || (pill.getAttribute && pill.getAttribute("href") !== "#sources")) return;
      if (ev.preventDefault) ev.preventDefault();
      if (ev.stopPropagation) ev.stopPropagation();
      if (typeof window !== "undefined" && typeof window.VMOpenSourcesDrawer === "function") {
        var root = (typeof pill.closest === "function" && pill.closest(".assistant-message")) || pill;
        window.VMOpenSourcesDrawer(root, window.VM_LAST_SOURCES || []);
      }
    });
  }

  function decodeFaviconDomain(value) {
    var v = decodeEntities(value || "").trim();
    var m = v.match(/[?&]domain=([^&#]+)/i);
    if (!m) return "";
    try { return decodeURIComponent(m[1]); } catch (e) { return m[1]; }
  }

  function canonicalDomain(value) {
    var v = decodeEntities(value || "").trim();
    if (!v) return "";
    var faviconDomain = decodeFaviconDomain(v);
    if (faviconDomain) v = faviconDomain;
    // Never resolve the favicon service's own host as an entity's logo.
    if (/google\.com\/s2\/favicons/i.test(v)) return "";
    if (/^https?:\/\//i.test(v)) {
      var host = hostnameFromUrl(v);
      if (/^(www\.)?google\.com$/i.test(host)) return "";
      return host;
    }
    return v.replace(/^www\./i, "").split(/[\/?#]/)[0].replace(/:\d+$/, "").toLowerCase();
  }

  function entityNameKey(value) {
    return decodeEntities(value || "").toLowerCase()
      .replace(/\b(fc|cf|sc|afc|club|football|team|inc|corp|co|ltd|llc|ai|app|official|the)\b/g, " ")
      .replace(/[^a-z0-9]+/g, "");
  }

  function entityDomainLabel(domain) {
    var host = canonicalDomain(domain);
    if (!host) return "";
    var parts = host.split(".").filter(Boolean);
    if (!parts.length) return "";
    if (parts.length >= 3) {
      var sld = parts[parts.length - 2];
      if ((sld === "co" || sld === "com" || sld === "org" || sld === "ac" || sld === "gov") && parts.length >= 3) {
        return parts[parts.length - 3];
      }
      return sld.length <= 3 ? parts[0] : sld;
    }
    return parts[0];
  }

  var OFFICIAL_ENTITY_DOMAINS = {
    "realmadrid": "realmadrid.com",
    "real madrid": "realmadrid.com",
    "fcbarcelona": "fcbarcelona.com",
    "barcelona": "fcbarcelona.com",
    "barca": "fcbarcelona.com",
    "arsenal": "arsenal.com",
    "liverpool": "liverpoolfc.com",
    "liverpoolfc": "liverpoolfc.com",
    "manchesterunited": "manutd.com",
    "manutd": "manutd.com",
    "manchestercity": "mancity.com",
    "chelsea": "chelseafc.com",
    "chelseafc": "chelseafc.com",
    "tottenham": "tottenhamhotspur.com",
    "spurs": "tottenhamhotspur.com",
    "openai": "openai.com",
    "anthropic": "anthropic.com",
    "google": "google.com",
    "microsoft": "microsoft.com",
    "apple": "apple.com",
    "meta": "meta.com",
    "xai": "x.ai",
    "mistralai": "mistral.ai",
    "mistral": "mistral.ai",
    "deepseek": "deepseek.com",
    "cohere": "cohere.com",
    "perplexity": "perplexity.ai",
    "opencode": "opencode.ai",
    "open code": "opencode.ai"
  };

  function inferOfficialEntityDomain(name) {
    var raw = decodeEntities(name || "").trim().toLowerCase();
    if (!raw) return "";
    if (OFFICIAL_ENTITY_DOMAINS[raw]) return OFFICIAL_ENTITY_DOMAINS[raw];
    var key = entityNameKey(name);
    if (!key) return "";
    if (OFFICIAL_ENTITY_DOMAINS[key]) return OFFICIAL_ENTITY_DOMAINS[key];
    for (var alias in OFFICIAL_ENTITY_DOMAINS) {
      if (!Object.prototype.hasOwnProperty.call(OFFICIAL_ENTITY_DOMAINS, alias)) continue;
      var aliasKey = entityNameKey(alias);
      if (!aliasKey || aliasKey.length < 4) continue;
      if (key === aliasKey || key.indexOf(aliasKey) !== -1 || aliasKey.indexOf(key) !== -1) {
        return OFFICIAL_ENTITY_DOMAINS[alias];
      }
    }
    // Generic inference: "Liverpool FC" -> liverpoolfc.com, "OpenAI" -> openai.com.
    var compact = raw.replace(/[^a-z0-9]+/g, "");
    if (compact.length >= 4 && compact.length <= 40) return compact + ".com";
    return "";
  }

  function sourceDomainMatchesEntity(item, source) {
    var srcDomain = canonicalDomain(source && (source.domain || source.url || ""));
    if (!srcDomain) return false;
    var entityDomain = canonicalDomain(item && (item.domain || hostnameFromUrl(item.url || "") || ""));
    if (entityDomain && (srcDomain === entityDomain || srcDomain.endsWith("." + entityDomain) || entityDomain.endsWith("." + srcDomain))) {
      return true;
    }
    var label = normalizedSourceText(entityDomainLabel(srcDomain));
    var nameKey = normalizedSourceText(entityNameKey(item && item.name));
    var rawName = normalizedSourceText(item && item.name);
    if (!label || label.length < 4) return false;
    if (nameKey && (label === nameKey || nameKey.indexOf(label) !== -1 || label.indexOf(nameKey) !== -1)) return true;
    if (rawName && rawName.length >= 4 && (label === rawName || rawName.indexOf(label) !== -1)) return true;
    return false;
  }

  function entityLogoUrl(domainOrLogo, fallbackDomain) {
    var v = decodeEntities(domainOrLogo || "").trim();
    if (isSafeUrl(v)) {
      // Google favicon URLs must resolve to the TARGET domain, not google.com.
      var faviconDomain = decodeFaviconDomain(v);
      if (faviconDomain) {
        var target = canonicalDomain(faviconDomain);
        return target
          ? "https://www.google.com/s2/favicons?sz=128&domain=" + encodeURIComponent(target)
          : "";
      }
      // Accept extensionless CDN/favicon URLs too; many real logos have no
      // file extension and the old regex rejected every one of them.
      return v;
    }
    var domain = canonicalDomain(v) || canonicalDomain(fallbackDomain);
    if (!domain || !/^[a-z0-9.-]+$/.test(domain) || domain.indexOf(".") === -1) return "";
    return "https://www.google.com/s2/favicons?sz=128&domain=" + encodeURIComponent(domain);
  }

  function findOfficialSourceForEntity(item, sources) {
    item = item || {};
    var pool = sourcePool(sources);
    if (!pool.length) return null;
    var wanted = canonicalDomain(item.domain || hostnameFromUrl(item.url || ""));
    if (wanted) {
      for (var i = 0; i < pool.length; i++) {
        if (canonicalDomain(pool[i].domain || pool[i].url || "") === wanted) return pool[i];
      }
    }
    // A news article that merely mentions the entity is a citation, not the
    // entity's official identity. Only accept sources whose own domain matches
    // the entity's official domain/name.
    for (var j = 0; j < pool.length; j++) {
      if (sourceDomainMatchesEntity(item, pool[j])) return pool[j];
    }
    return null;
  }

  function findSnippetSourceForEntity(item, sources) {
    item = item || {};
    var pool = sourcePool(sources);
    if (!pool.length) return null;
    var official = findOfficialSourceForEntity(item, pool);
    if (official && (official.snippet || official.summary || official.description || official.content || official.text)) {
      return official;
    }
    var keys = [item.name, item.domain, hostnameFromUrl(item.url || "")];
    for (var i = 0; i < keys.length; i++) {
      var key = String(keys[i] || "").trim();
      if (!key || normalizedSourceText(key) === "entity") continue;
      var match = findSourceForCitation(key, pool);
      if (match && (match.snippet || match.summary || match.description || match.content || match.text)) return match;
    }
    var name = normalizedSourceText(item.name);
    if (name && name.length >= 4) {
      for (var k = 0; k < pool.length; k++) {
        var hay = normalizedSourceText([pool[k].title, pool[k].name, pool[k].site_name].join(" "));
        if (hay.length >= 4 && (hay.indexOf(name) !== -1 || name.indexOf(hay) !== -1)) return pool[k];
      }
    }
    return null;
  }

  // Backwards-compatible name: identity-only match for entity cards.
  function findSourceForEntity(item, sources) {
    return findOfficialSourceForEntity(item, sources);
  }

  function conciseSnippet(value) {
    var text = decodeEntities(value || "").replace(/\s+/g, " ").trim();
    if (!text) return "";
    var sentences = text.match(/[^.!?]+[.!?]+(?:\s|$)|[^.!?]+$/g) || [text];
    var summary = sentences.slice(0, 2).join(" ").trim();
    if (summary.length > 240) {
      summary = summary.slice(0, 237).replace(/\s+\S*$/, "") + "…";
    }
    return summary;
  }

  function isDescPlaceholder(value) {
    var v = decodeEntities(value || "").trim();
    return !v || /^(?:-|–|—|n\/?a|none|null|blank|logo|logo\s*url|image|icon|tbd)$/i.test(v);
  }

  function renderEntityLogoList(items, sources) {
    if (!Array.isArray(items) || !items.length) return "";
    var html = '<div class="vm-entity-list">';
    items.forEach(function (item, i) {
      var src = findOfficialSourceForEntity(item, sources);
      var domain = canonicalDomain(item.domain || hostnameFromUrl(item.url) || "")
        || (src && canonicalDomain(src.domain || src.url))
        || inferOfficialEntityDomain(item.name || "");
      var logoCandidate = item.logo || (src && sourceDomainMatchesEntity({name: item.name, domain: domain, url: item.url}, src) ? (src.logo || src.icon || src.favicon) : "") || domain;
      var logo = entityLogoUrl(logoCandidate, domain);
      var fallbackLogo = entityLogoUrl(domain);
      var onerror = (fallbackLogo && fallbackLogo !== logo)
        ? ' onerror="this.onerror=null;this.src=\'' + escapeHtml(fallbackLogo) + '\'"'
        : ' onerror="this.style.display=\'none\'"';
      var url = isSafeUrl(item.url) ? item.url : (src && sourceDomainMatchesEntity({name: item.name, domain: domain, url: item.url}, src) && isSafeUrl(src.url) ? src.url : (domain ? "https://" + domain : ""));
      var monogram = escapeHtml((item.name || "?").trim().charAt(0).toUpperCase() || "?");
      var title = escapeHtml(decodeEntities(item.name || "Entity"));
      var subtitle = item.subtitle
        ? ' <span class="vm-entity-subtitle">— ' + escapeHtml(decodeEntities(item.subtitle)) + '</span>' : "";
      // Use a span (not another anchor): the logo/title already link out, and
      // citation pills inside the explanation must remain clickable anchors.
      var descHtml = renderInlineCitationHtml(item.desc, sources);
      var desc = descHtml ? '<span class="vm-entity-desc">' + descHtml + '</span>' : "";
      html += '<div class="vm-entity-row"' +
        ' data-vm-entity-name="' + escapeHtml(item.name || "") + '"' +
        ' data-vm-entity-domain="' + escapeHtml(domain) + '"' +
        ' data-vm-entity-logo="' + escapeHtml(logo) + '"' +
        ' data-vm-entity-url="' + escapeHtml(url) + '">' +
        (url ? '<a class="vm-entity-logo" href="' + escapeHtml(url) + '" target="_blank" rel="noopener noreferrer">' : '<span class="vm-entity-logo">') +
          '<span class="vm-entity-monogram">' + monogram + '</span>' +
          (logo ? '<img class="vm-entity-logo-img" src="' + escapeHtml(logo) + '" alt="" loading="lazy"' + onerror + '>' : '') +
        (url ? '</a>' : '</span>') +
        '<div class="vm-entity-body">' +
          (url ? '<a class="vm-entity-title" href="' + escapeHtml(url) + '" target="_blank" rel="noopener noreferrer">' : '<span class="vm-entity-title">') +
            escapeHtml(String(i + 1)) + '. ' + title + subtitle +
          (url ? '</a>' : '</span>') + (desc ? " " + desc : "") +
        '</div></div>';
    });
    return html + '</div>';
  }

  function dedupeTrailingEntityNameWords(value) {
    var raw = decodeEntities(value || "").trim();
    if (!raw) return "";
    var out = raw;
    // Models sometimes emit the final word of a name twice with no separator:
    // "Bayern MunichMunich" -> "Bayern Munich". The boundary is a capital
    // letter, so ordinary words like "coco" are never touched.
    out = out.replace(/(^|\s)([A-Z][A-Za-z'’\-]{1,})\2$/, function (m, lead, word) {
      return lead + word;
    });
    // Also collapse a repeated trailing phrase: "Real Madrid Real Madrid".
    out = out.replace(/(^|\s)([A-Z][A-Za-z'’\-]+(?:\s+[A-Z][A-Za-z'’\-]+){0,3})\s+\2$/i, function (m, lead, phrase) {
      return lead + phrase;
    });
    return out.trim();
  }

  function makeEntityItem(parts, sources) {
    var field2 = String(parts[2] || "").trim();
    var field3 = String(parts[3] || "").trim();
    var field4 = String(parts[4] || "").trim();
    var field5 = String(parts[5] || "").trim();
    var logo = "";
    var desc = "";

    // New 6-field form: Name | Subtitle | Domain | URL | LogoURL | Description.
    // Models sometimes omit the blank logo slot and shift the explanation into
    // field 5, or emit five fields with a trailing empty sixth slot. Recover the
    // explanation instead of dropping it.
    if (parts.length >= 6) {
      if (isHttpUrl(field4)) {
        logo = field4;
        desc = field5;
      } else if (isHttpUrl(field5)) {
        // Fields swapped: description first, logo second.
        logo = field5;
        desc = field4;
      } else {
        desc = field5 || (isDescPlaceholder(field4) ? "" : field4);
      }
    } else {
      // Legacy 5-field form: Name | Subtitle | Domain | URL | Description.
      if (isHttpUrl(field2) && isHttpUrl(field3)) logo = field2;
      desc = field4;
    }

    var item = {
      name: dedupeTrailingEntityNameWords(parts[0] || "Entity") || "Entity",
      subtitle: String(parts[1] || "").trim(),
      // Anchor identity to the entity's own official domain/URL (field 3/4),
      // never to a news/blog article that merely mentions the entity.
      domain: canonicalDomain(field2) || (isHttpUrl(field2) ? hostnameFromUrl(field2) : ""),
      logo: logo,
      url: isHttpUrl(field3) ? field3 : (isHttpUrl(field2) ? field2 : ""),
      desc: desc
    };

    var explicitDomain = item.domain;
    var explicitUrl = item.url;
    if (!item.domain) item.domain = inferOfficialEntityDomain(item.name);

    var officialSrc = findOfficialSourceForEntity(item, sources);
    if (officialSrc && sourceDomainMatchesEntity(item, officialSrc)) {
      if (!explicitDomain) item.domain = canonicalDomain(officialSrc.domain || officialSrc.url) || item.domain;
      if (!explicitUrl && isHttpUrl(officialSrc.url)) item.url = officialSrc.url;
      if (!item.logo) item.logo = officialSrc.logo || officialSrc.icon || officialSrc.favicon || "";
    } else if (officialSrc) {
      if (!item.domain) item.domain = canonicalDomain(officialSrc.domain || officialSrc.url) || item.domain;
      if (!item.url && isHttpUrl(officialSrc.url)) item.url = officialSrc.url;
      if (!item.logo) item.logo = officialSrc.logo || officialSrc.icon || officialSrc.favicon || "";
    }

    if (!item.desc) {
      var snippetSrc = findSnippetSourceForEntity(item, sources) || officialSrc;
      if (snippetSrc) {
        item.desc = conciseSnippet(
          snippetSrc.snippet || snippetSrc.summary || snippetSrc.description || snippetSrc.content || snippetSrc.text || ""
        );
      }
    }

    // Always resolve logos against the subject's own official domain (high-res
    // Google favicon), never against a news/blog citation source.
    if (!item.domain) item.domain = inferOfficialEntityDomain(item.name);
    if (!item.url && item.domain) item.url = "https://" + item.domain;
    if (!item.logo) item.logo = item.domain;
    return item;
  }

  // A malformed/truncated card row still has enough identity to be rendered as
  // a card: at least three pipe fields plus a URL or domain. Ordinary prose and
  // markdown tables without an explicit link/domain are left untouched.
  function looksLikeCardFields(parts, minParts) {
    if (!parts || parts.length < (minParts || 3)) return false;
    for (var i = 0; i < parts.length; i++) {
      var v = decodeEntities(parts[i] || "").trim();
      if (/^https?:\/\/\S+/i.test(v)) return true;
      if (/^[a-z0-9-]+(?:\.[a-z0-9-]+)+$/i.test(v)) return true;
    }
    return false;
  }

  function parseEntityBlocks(text, sources) {
    var items = [];
    var out = String(text == null ? "" : text);
    // [[ENTITY: ...]] and [[CARD: ...]] share the same pipe-delimited schema:
    // Name | Subtitle | Domain | URL | LogoURL-or-blank | Description
    // Match across newlines and stop only at the real closing `]]`, so inline
    // citation markers like [espn.com] inside the explanation and wrapped,
    // multi-line explanations parse cleanly without leaking raw `|`/`]]` text.
    out = out.replace(/\[\[(?:ENTITY|CARD):\s*([\s\S]*?)\]\]/gi, function (m, body) {
      var parts = body.split("|").map(function (p) { return String(p || "").trim(); });
      if (!parts.length || !parts[0]) return m;
      items.push(makeEntityItem(parts, sources));
      return "\uFFF8E" + (items.length - 1) + "\uFFF8E";
    });

    // Fallback for malformed/truncated card lines that never received a closing
    // `]]` (the live stream can be cut mid-card). Turn them into a real card
    // instead of leaking "Title | Service | domain | url ||" as raw text.
    out = out.split(/\r?\n/).map(function (line) {
      var open = line.search(/\[\[(?:CARD|ENTITY):/i);
      if (open !== -1) {
        var body = line.slice(open).replace(/^\[\[(?:CARD|ENTITY):\s*/i, "").trim();
        var fields = body.split("|").map(function (p) { return String(p || "").trim(); });
        if (looksLikeCardFields(fields)) {
          items.push(makeEntityItem(fields, sources));
          return line.slice(0, open) + "\uFFF8E" + (items.length - 1) + "\uFFF8E";
        }
        return line.slice(0, open);
      }
      var row = String(line || "").trim();
      if (!row || row.charAt(0) === "|") return line;
      var parts = row.split("|").map(function (p) { return String(p || "").trim(); });
      // Bare rows need a full card identity (name, subtitle, domain, URL) so a
      // three-cell line of ordinary prose is never mistaken for a card.
      if (looksLikeCardFields(parts, 4)) {
        items.push(makeEntityItem(parts, sources));
        return "\uFFF8E" + (items.length - 1) + "\uFFF8E";
      }
      return line;
    }).join("\n");

    // Fallback: numbered bold markdown links ("1. **[Name](https://...)** — Subtitle").
    // Skip this fallback for multi-attribute Markdown comparison tables so a
    // semantic matrix comparison is never converted into entity cards.
    var hasMarkdownTable = /^\s*\|?[^\n|]+\|[^\n]*\n\s*\|?[\s:|-]+\|[^\n]*$/m.test(out);
    if (!items.length && !hasMarkdownTable) {
      out = out.replace(/^\s*\d+\.\s*\*{0,2}\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)\*{0,2}(?:\s*[—–-]\s*([^\n]+))?/gmi,
        function (m, name, url, sub) {
          items.push(makeEntityItem([name, (sub || "").trim(), "", url, "", ""], sources));
          return "\uFFF8E" + (items.length - 1) + "\uFFF8E";
        });
    }
    return { text: out, items: items };
  }

  function hydrateEntityCards(rootEl, sources) {
    if (!rootEl || typeof rootEl.querySelectorAll !== "function") return;
    var pool = sourcePool(sources);
    if (!pool.length) return;
    var rows = rootEl.querySelectorAll(".vm-entity-row");
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      if (!row || typeof row.getAttribute !== "function") continue;
      var seed = {
        name: row.getAttribute("data-vm-entity-name") || "",
        domain: row.getAttribute("data-vm-entity-domain") || "",
        logo: row.getAttribute("data-vm-entity-logo") || "",
        url: row.getAttribute("data-vm-entity-url") || ""
      };
      var src = findOfficialSourceForEntity(seed, pool);
      var domain = canonicalDomain(seed.domain || hostnameFromUrl(seed.url || ""))
        || (src && sourceDomainMatchesEntity(seed, src) ? canonicalDomain(src.domain || src.url) : "")
        || inferOfficialEntityDomain(seed.name || "");
      var officialUrl = isSafeUrl(seed.url) ? seed.url : (domain ? "https://" + domain : "");
      if (!officialUrl && src && sourceDomainMatchesEntity({name: seed.name, domain: domain, url: seed.url}, src) && isSafeUrl(src.url)) {
        officialUrl = src.url;
      }
      var logo = "";
      if (src && sourceDomainMatchesEntity({name: seed.name, domain: domain, url: officialUrl}, src)) {
        logo = entityLogoUrl(src.logo || src.icon || src.favicon || seed.logo || domain, domain);
      } else {
        logo = entityLogoUrl(seed.logo || domain, domain);
      }
      if (logo && typeof row.querySelector === "function") {
        var img = row.querySelector(".vm-entity-logo-img");
        if (!img && typeof document !== "undefined" && document.createElement) {
          img = document.createElement("img");
          img.className = "vm-entity-logo-img";
          img.alt = "";
          img.loading = "lazy";
          var holder = row.querySelector(".vm-entity-logo");
          if (holder && typeof holder.insertBefore === "function" && holder.firstChild) {
            holder.insertBefore(img, holder.firstChild);
          } else if (holder && typeof holder.appendChild === "function") {
            holder.appendChild(img);
          }
        }
        if (img) {
          img.src = logo;
          if (img.style) img.style.display = "";
        }
      }
      // Keep entity links anchored to the subject's official site; never
      // replace them with a news/blog article URL.
      if (isSafeUrl(officialUrl) && typeof row.querySelectorAll === "function") {
        var links = row.querySelectorAll(".vm-entity-logo, .vm-entity-title");
        for (var j = 0; j < links.length; j++) {
          if (links[j]) links[j].href = officialUrl;
        }
      }
    }
  }

  // Named/【】 citations become pills; numeric [1] markers stay untouched.
  // Multi-domain bracket dumps ([a.com; b.com]) are accepted so they can be
  // split into individual source pills instead of leaking raw brackets.
  var CITE_RE = /【([^】]+)】|\[((?:[A-Za-z][A-Za-z0-9 .&'\-]{1,40})(?:\s*[;,|]\s*[A-Za-z][A-Za-z0-9 .&'\-]{1,40})*)\](?!\()/g;

  function render(text, sourceMetadata) {
    if (text == null) return "";
    var t = String(text);
    if (!t.trim()) return "";

    // Structured entity cards are extracted before markdown processing so the
    // [[ENTITY: ...]] syntax never leaks into the rendered reply.
    var entityParts = parseEntityBlocks(t, sourceMetadata);
    t = entityParts.text;

    // vm-fix19: convert dash-row/ASCII/fenced tabular text to real markdown tables
    try { t = _convertTabularText(t); } catch (e) {}

    t = t.replace(/\[Image:\s*([^\n\]]+)\]/gi, function (m, url) {
      url = url.trim();
      // Natural orientation decides portrait posters vs landscape stills. The
      // image is never stretched or cropped; a broken URL becomes a clean label.
      var onload = "this.style.width=(this.naturalWidth>this.naturalHeight?'100%':'124px');" +
        "this.style.maxHeight=(this.naturalWidth>this.naturalHeight?'none':'186px');";
      var onerror = "this.style.display='none';var f=document.createElement('span');" +
        "f.className='vm-media-fallback';f.textContent='Preview unavailable';" +
        "if(this.parentNode)this.parentNode.insertBefore(f,this);";
      return '<img src="' + escapeHtml(url) + '" alt="image" loading="lazy" ' +
        'onload="' + onload + '" onerror="' + onerror + '" ' +
        'style="max-width:100%;height:auto;object-fit:contain;display:block;border-radius:10px;margin:8px 0;background:#0f172a;">';
    });
    t = t.replace(/\[Video:\s*([^\n\]]+)\]/gi, function (m, url) {
      url = url.trim();
      return '<video src="' + escapeHtml(url) + '" controls playsInline preload="metadata" style="max-width:100%;border-radius:12px;margin:8px 0;display:block;"></video>';
    });

    // --- Stage 3: interactive component conventions ---
    // Use placeholder protection so marked does not escape the custom element tags.
    // Extract before marked, restore after (same pattern as [Image:] / [Video:]).
    var stage3El = [];
    function _stage3Extract(html) {
      return html.replace(/<(vm-choice|vm-circle|vm-card|vm-card-title|vm-card-desc|vm-copybox)[^>]*>[\s\S]*?<\/\1>|<(vm-choice|vm-circle|vm-card|vm-copybox)\s*\/?>/gi, function (m) {
        var idx = stage3El.length;
        stage3El.push(m);
        return "\uFFF7S" + idx + "\uFFF7E";
      });
    }
    function _stage3Restore(html) {
      return html.replace(/\uFFF7S(\d+)\uFFF7E/g, function (m, idx) {
        return stage3El[+idx] || "";
      });
    }

    // Choice chips: [choice: Label | value | context=... | confirm]
    // The original brief can ride on data-context so the visible chip label
    // stays exactly what the user clicked ("Create it now").
    t = t.replace(/\[choice:\s*([^\]]+?)\]/gi, function (m, raw) {
      var parts = String(raw || "").split("|").map(function (part) { return String(part || "").trim(); });
      var label = escapeHtml(parts[0] || "");
      var value = parts[1] || "";
      var context = "";
      var confirm = /^create\s+it\s+now$/i.test(parts[0] || "") || /^create\s+it\s+now$/i.test(value);
      for (var i = 2; i < parts.length; i++) {
        var part = parts[i];
        if (/^context\s*=/i.test(part)) {
          context = part.replace(/^context\s*=\s*/i, "");
        } else if (/^(?:confirm|confirm_generation|confirm-generation)$/i.test(part) ||
                   /^(?:confirm_generation|confirm-generation)\s*=\s*(?:true|1|yes)$/i.test(part)) {
          confirm = true;
        }
      }
      return '<vm-choice' +
        (value ? ' data-value="' + escapeHtml(value) + '"' : '') +
        ' data-label="' + label + '"' +
        (context ? ' data-context="' + escapeHtml(context) + '"' : '') +
        (confirm ? ' data-confirm-generation="true"' : '') +
        '>' + label + '</vm-choice>';
    });

    // Circular controls: [circle: Label] or [circle: Label | value]
    t = t.replace(/\[circle:\s*([^|\]]+?)(?:\s*\|\s*([^\]]+?))?\]/gi, function (m, label, value) {
      label = escapeHtml(label.trim());
      value = (value || "").trim();
      return '<vm-circle' + (value ? ' data-value="' + escapeHtml(value) + '"' : '') + ' data-label="' + label + '">' + label + '</vm-circle>';
    });

    // Information cards: [card: Title | Description]
    t = t.replace(/\[card:\s*([^|\]]+?)\s*\|\s*([^\]]+?)\]/gi, function (m, title, desc) {
      title = escapeHtml(title.trim());
      desc = escapeHtml(desc.trim());
      return '<vm-card><vm-card-title>' + title + '</vm-card-title><vm-card-desc>' + desc + '</vm-card-desc></vm-card>';
    });

    // Copyable text boxes: [copybox: content]
    t = t.replace(/\[copybox:\s*([\s\S]+?)\]/gi, function (m, content) {
      content = escapeHtml(content.trim());
      return '<vm-copybox>' + content + '</vm-copybox>';
    });

    // Extract vm-card fenced JSON blocks before marked. Closed blocks render to
    // compact cards; an unclosed trailing fence (live stream) becomes a safe
    // "Preparing card?" placeholder so raw JSON never flashes into the bubble.
    var vmCardStore = [];
    function _vmEsc(v) { return escapeHtml(String(v == null ? "" : v)); }
    function _vmIconSvg(kind) {
      var icons = {
        reminder: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 22a2 2 0 0 0 2-2H10a2 2 0 0 0 2 2Z"/><path d="M18 16v-5a6 6 0 1 0-12 0v5l-2 2h16Z"/></svg>',
        warning: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>',
        takeaway: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3 14.9 8.9 21 10 16.5 14.4 17.8 20.5 12 17 6.2 20.5 7.5 14.4 3 10 9.1 8.9z"/></svg>',
        copy: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/></svg>',
        message: '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>'
      };
      return icons[kind] || icons.takeaway;
    }
    function _vmInitials(name) {
      var _SKIP = {van:1,de:1,da:1,la:1,von:1,bin:1,al:1,del:1,der:1,den:1,di:1,du:1,le:1,el:1,dos:1,das:1,do:1,the:1,of:1,st:1};
      var parts = String(name || "").trim().split(/\s+/).filter(function(p){ return p && p.length > 1; });
      var sig = parts.filter(function(p){
        var bare = p.replace(/^[^A-Za-z0-9]+|[^A-Za-z0-9]+$/g, "").toLowerCase();
        return bare && !_SKIP[bare];
      });
      if (!sig.length) sig = parts;
      if (!sig.length) return _vmEsc("?");
      if (sig.length === 1) {
        var one = String(sig[0] || "").replace(/[^A-Za-z0-9]/g, "");
        return _vmEsc((one.slice(0,2) || "?").toUpperCase());
      }
      return _vmEsc(((sig[0].charAt(0) || "?") + (sig[sig.length - 1].charAt(0) || "")).toUpperCase() || "?");
    }
    function _vmRenderVmCard(obj) {
      if (!obj || typeof obj !== "object") return "";
      var type = String(obj.type || "");
      if (type === "entity_group") {
        var items = Array.isArray(obj.items) ? obj.items.slice(0, 8) : [];
        if (!items.length) return "";
        var cards = items.map(function (it) {
          it = it || {};
          var name = _vmEsc(it.name || "Unknown");
          var subtitle = _vmEsc(it.subtitle || "");
          var desc = _vmEsc(it.description || "");
          var q = String(it.image_query || it.name || "").trim();
          var h = String(it.subtitle || "").trim();
          return '<div class="vm-card-entity" data-vm-image-query="' + _vmEsc(q) + '" data-vm-image-hint="' + _vmEsc(h) + '">' +
            '<div class="vm-card-entity-media">' +
              '<div class="vm-card-entity-fallback" aria-hidden="true">' + _vmInitials(it.name) + '</div>' +
              '<img class="vm-card-entity-img" alt="' + name + '" loading="lazy" decoding="async" />' +
            '</div>' +
            '<div class="vm-card-entity-body">' +
              '<div class="vm-card-entity-name">' + name + '</div>' +
              (subtitle ? '<div class="vm-card-entity-sub">' + subtitle + '</div>' : '') +
              (desc ? '<div class="vm-card-entity-desc">' + desc + '</div>' : '') +
            '</div>' +
          '</div>';
        }).join("");
        return '<div class="vm-card vm-card-entity-group" data-vm-card="entity_group">' + cards + '</div>';
      }
      if (type === "info_card") {
        var title = _vmEsc(obj.title || "Info");
        var badge = _vmEsc(obj.badge || "");
        var body = _vmEsc(obj.body || "");
        var footer = _vmEsc(obj.footer || "");
        return '<div class="vm-card vm-card-info" data-vm-card="info_card">' +
          '<div class="vm-card-info-head">' +
            '<div class="vm-card-info-title">' + title + '</div>' +
            (badge ? '<span class="vm-card-info-badge">' + badge + '</span>' : '') +
          '</div>' +
          (body ? '<div class="vm-card-info-body">' + body + '</div>' : '') +
          (footer ? '<div class="vm-card-info-footer">' + footer + '</div>' : '') +
        '</div>';
      }
      if (type === "highlight_card") {
        var tone = String(obj.tone || "takeaway").toLowerCase();
        if (tone !== "reminder" && tone !== "warning" && tone !== "takeaway") tone = "takeaway";
        var hTitle = _vmEsc(obj.title || (tone === "reminder" ? "Reminder" : tone === "warning" ? "Warning" : "Key takeaway"));
        var hBody = _vmEsc(obj.body || "");
        return '<div class="vm-card vm-card-highlight vm-tone-' + tone + '" data-vm-card="highlight_card">' +
          '<div class="vm-card-highlight-head">' + _vmIconSvg(tone) + '<span class="vm-card-highlight-title">' + hTitle + '</span></div>' +
          (hBody ? '<div class="vm-card-highlight-body">' + hBody + '</div>' : '') +
        '</div>';
      }
      if (type === "comparison_card") {
        var cTitle = _vmEsc(obj.title || "Comparison");
        var cItems = Array.isArray(obj.items) ? obj.items.slice(0, 4) : [];
        if (!cItems.length) return "";
        var cols = cItems.map(function (it) {
          it = it || {};
          var name = _vmEsc(it.name || "Option");
          var subtitle = _vmEsc(it.subtitle || "");
          var points = Array.isArray(it.points) ? it.points.slice(0, 6) : [];
          var lis = points.map(function (p) { return '<li>' + _vmEsc(p) + '</li>'; }).join("");
          return '<div class="vm-card-compare-item">' +
            '<div class="vm-card-compare-name">' + name + '</div>' +
            (subtitle ? '<div class="vm-card-compare-sub">' + subtitle + '</div>' : '') +
            (lis ? '<ul class="vm-card-compare-points">' + lis + '</ul>' : '') +
          '</div>';
        }).join("");
        return '<div class="vm-card vm-card-comparison" data-vm-card="comparison_card">' +
          '<div class="vm-card-comparison-title">' + cTitle + '</div>' +
          '<div class="vm-card-comparison-grid">' + cols + '</div>' +
        '</div>';
      }
      if (type === "download_card" || type === "link_card") {
        var isDownload = type === "download_card";
        var name = _vmEsc(obj.name || obj.title || (isDownload ? "Download" : "Link"));
        var description = _vmEsc(obj.description || obj.body || "");
        var urlRaw = String(obj.url || obj.link || "").trim();
        var hostRaw = String(obj.host || obj.domain || "").trim();
        if (!hostRaw && urlRaw) {
          try { hostRaw = new URL(urlRaw).hostname.replace(/^www\./i, ""); } catch (e) { hostRaw = urlRaw.replace(/^https?:\/\//i, "").split(/[\/?#]/)[0].replace(/^www\./i, ""); }
        }
        var host = _vmEsc(hostRaw);
        var safeUrl = /^https?:\/\//i.test(urlRaw) ? _vmEsc(urlRaw).replace(/"/g, "&quot;") : "";
        var action = _vmEsc(obj.action_label || (isDownload ? "Download" : "Open site"));
        var note = _vmEsc(obj.note || obj.subtitle || "");
        var q = String(obj.image_query || obj.name || obj.title || "").trim();
        var h = String(obj.host || obj.domain || "").trim();
        var actionHtml = safeUrl
          ? '<a class="vm-card-link-action" href="' + safeUrl + '" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">' + action + ' \u2197</a>'
          : '';
        return '<div class="vm-card vm-card-entity vm-card-' + (isDownload ? 'download' : 'link') + '" data-vm-card="' + type + '" data-vm-image-query="' + _vmEsc(q) + '" data-vm-image-hint="' + _vmEsc(h) + '">' +
          '<div class="vm-card-entity-media">' +
            '<div class="vm-card-entity-fallback" aria-hidden="true">' + _vmInitials(obj.name || obj.title || "") + '</div>' +
            '<img class="vm-card-entity-img" alt="' + name + '" loading="lazy" decoding="async" />' +
          '</div>' +
          '<div class="vm-card-entity-body">' +
            '<div class="vm-card-entity-name">' + name + '</div>' +
            (note ? '<div class="vm-card-entity-sub">' + note + '</div>' : '') +
            (description ? '<div class="vm-card-entity-desc">' + description + '</div>' : '') +
            (host ? '<div class="vm-card-link-host">' + host + '</div>' : '') +
            (actionHtml ? '<div class="vm-card-link-actions">' + actionHtml + '</div>' : '') +
          '</div>' +
        '</div>';
      }
      if (type === "message_card") {
        var label = _vmEsc(obj.label || "Message");
        var body = _vmEsc(obj.body || "");
        var raw = String(obj.body || "");
        return '<div class="vm-card vm-card-message" data-vm-card="message_card">' +
          '<div class="vm-card-message-head">' +
            '<div class="vm-card-message-label">' + _vmIconSvg("message") + '<span>' + label + '</span></div>' +
            '<button type="button" class="vm-card-copy-btn" data-copy-text="' + _vmEsc(raw).replace(/"/g, "&quot;") + '">' + _vmIconSvg("copy") + '<span class="vm-card-copy-label">Copy</span></button>' +
          '</div>' +
          '<div class="vm-card-message-body">' + body + '</div>' +
        '</div>';
      }
      return "";
    }
    function _vmCardToken(html) {
      var idx = vmCardStore.length;
      vmCardStore.push(html);
      return "\n\n\uFFF6V" + idx + "\uFFF6V\n\n";
    }
    // Closed ```vm-card fences
    t = t.replace(/```vm-card\s*([\s\S]*?)```/gi, function (m, body) {
      var raw = String(body || "").trim();
      try {
        var obj = JSON.parse(raw);
        var html = _vmRenderVmCard(obj);
        if (html) return _vmCardToken(html);
      } catch (e) { /* fall through to readable fallback */ }
      // Parse failed after close: keep content readable (never blank).
      var fallback = _vmEsc(raw).replace(/\n/g, "<br>");
      return _vmCardToken('<div class="vm-card vm-card-fallback" data-vm-card="fallback"><div class="vm-card-fallback-label">Card</div><div class="vm-card-fallback-body">' + fallback + '</div></div>');
    });
    // Unclosed trailing ```vm-card fence (streaming) -> pulsing placeholder.
    t = t.replace(/```vm-card[\s\S]*$/i, function () {
      return _vmCardToken('<div class="vm-card vm-card-pending" data-vm-card="pending" aria-live="polite"><span class="vm-card-pending-dot"></span><span class="vm-card-pending-dot"></span><span class="vm-card-pending-dot"></span><span class="vm-card-pending-text">Preparing card\u2026</span></div>');
    });

    // Extract stage-3 elements before marked processes the text.
    t = _stage3Extract(t);
    var citeStore = [];
    var protectedText = t.replace(CITE_RE, function (m, bracket, plain) {
      var idx = citeStore.length;
      citeStore.push(bracket || plain || "");
      return "\uFFF7C" + idx + "\uFFF7C";
    });

    var html = "";
    // marked v9's browser build exposes an OBJECT (`window.marked`) whose
    // parser lives on `.parse`; only very old builds were callable. Accept both
    // shapes so tables/headings/lists are actually parsed instead of silently
    // falling through to the plain-paragraph path below.
    var _markedParse = null;
    if (typeof window !== "undefined" && window.marked) {
      if (typeof window.marked === "function") _markedParse = window.marked;
      else if (typeof window.marked.parse === "function") {
        _markedParse = function (src, opts) { return window.marked.parse(src, opts); };
      }
    }
    if (_markedParse) {
      try {
        html = _markedParse(protectedText, { gfm: true }) || "";
      } catch (e) { html = ""; }
    }
    if (!html) {
      var paras = t.split(/\n\n+/);
      html = paras.map(function (p) {
        return "<p>" + escapeHtml(p).replace(/\n/g, "<br>") + "</p>";
      }).join("");
    }

    html = html.replace(/\uFFF7C(\d+)\uFFF7C/g, function (m, idx) {
      return citePillHtml(citeStore[idx] || "", sourceMetadata);
    });
    html = compactCitationPills(html);

    // Restore Stage 3 custom elements before sanitization so the sanitizer
    // can validate them against ALLOWED_TAGS / ALLOWED_ATTRS.
    html = _stage3Restore(html);

    var safe = sanitizeHtml(html);
    // vm-fix19 item 10: strip stray unrendered markdown markers (not in code)
    try { safe = _stripStrayMarkdown(safe); } catch (e) {}
    // Restore vm-card blocks (rendered post-sanitize; our own escaped HTML).
    if (vmCardStore.length) {
      safe = safe.replace(/\uFFF6V(\d+)\uFFF6V/g, function (m, idx) {
        return vmCardStore[+idx] || "";
      });
    }
    // Restore structured entity rows as one grouped logo-left card list.
    if (entityParts.items.length) {
      var firstEntity = true;
      safe = safe.replace(/\uFFF8E(\d+)\uFFF8E/g, function () {
        if (!firstEntity) return "";
        firstEntity = false;
        return renderEntityLogoList(entityParts.items, sourceMetadata);
      });
    }
    return safe;
  }

  var _vmImageCache = (window.__vmEntityImageCache = window.__vmEntityImageCache || new Map());
  function hydrateVmCards(rootEl) {
    if (!rootEl || !rootEl.querySelectorAll) return;
    var nodes = rootEl.querySelectorAll('.vm-card-entity[data-vm-image-query], .vm-card-download[data-vm-image-query], .vm-card-link[data-vm-image-query]');
    for (var i = 0; i < nodes.length; i++) {
      (function (node) {
        if (!node || node.getAttribute('data-vm-image-done') === '1') return;
        var q = String(node.getAttribute('data-vm-image-query') || '').trim();
        if (!q) { node.setAttribute('data-vm-image-done', '1'); return; }
        var hint = String(node.getAttribute('data-vm-image-hint') || '').trim();
        var key = (q + '|' + hint).toLowerCase();
        var img = node.querySelector('.vm-card-entity-img');
        if (!img) { node.setAttribute('data-vm-image-done', '1'); return; }
        function apply(url) {
          node.setAttribute('data-vm-image-done', '1');
          if (!url || typeof url !== 'string' || url.indexOf('https://') !== 0) {
            // Monogram stays visible for download/link cards when no image exists.
            return;
          }
          img.onload = function () { node.classList.add('has-image'); };
          img.onerror = function () { node.classList.remove('has-image'); img.removeAttribute('src'); };
          img.referrerPolicy = 'no-referrer';
          img.src = url;
          if (img.complete && img.naturalWidth > 0) node.classList.add('has-image');
        }
        if (_vmImageCache.has(key)) { apply(_vmImageCache.get(key)); return; }
        var inflight = _vmImageCache.get('__p__' + key);
        if (inflight && typeof inflight.then === 'function') { inflight.then(apply).catch(function () { apply(null); }); return; }
        node.setAttribute('data-vm-image-done', '1'); // mark early to prevent streaming re-render spam
        var p = fetch('/api/entity-image?q=' + encodeURIComponent(q) + '&hint=' + encodeURIComponent(hint), { credentials: 'same-origin' })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (d) {
            var url = d && typeof d.url === 'string' && d.url.indexOf('https://') === 0 ? d.url : null;
            _vmImageCache.set(key, url);
            _vmImageCache.delete('__p__' + key);
            return url;
          })
          .catch(function () { _vmImageCache.set(key, null); _vmImageCache.delete('__p__' + key); return null; });
        _vmImageCache.set('__p__' + key, p);
        p.then(apply);
      })(nodes[i]);
    }
  }

  return {
    render: render,
    renderEntityLogoList: renderEntityLogoList,
    hydrateCitePills: hydrateCitePills,
    hydrateEntityCards: hydrateEntityCards,
    hydrateVmCards: hydrateVmCards,
    findSourceForCitation: findSourceForCitation,
    decodeEntities: decodeEntities,
    sourceSlug: sourceSlug
  };
})();

// ---------------------------------------------------------------------
// VMPresentationSelector — choose the best presentation for a reply
// ---------------------------------------------------------------------
window.VMPresentationSelector = (function () {
  "use strict";

  function select(text) {
    if (!text || !text.trim()) return "plain";
    var t = text.trim();
    var lines = t.split(/\r?\n/);

    // Stage 3 interactive conventions take priority — they must render
    // even when no other markdown is present.
    if (/\[choice:\s/i.test(t) || /\[circle:\s/i.test(t)) return "interactive";

    if (/\[card:\s/i.test(t) || /\[copybox:\s/i.test(t) || /\[\[(?:CARD|IMAGE_CARD):/i.test(t)) return "rich";

    // Mathematical expressions ($$, $$, \\(, \\[, $...$).
    if (/\$\$|\\\(|\\\[|\$[A-Za-z]/.test(t)) return "math";

    var tableLines = 0;
    for (var i = 0; i < lines.length; i++) {
      if (lines[i].split("|").length > 3) tableLines++;
    }
    if (tableLines >= 2) return "table";

    if (t.indexOf("```") !== -1 || t.indexOf("~~~") !== -1) return "code";

    if (/^#{1,6}\s/.test(t) || /^#{1,6}$/m.test(t) || /^[\t ]*>/.test(t)) return "structured";

    if (/^[\t ]*[-*+]\s+\[( |x)\]/m.test(t)) return "checklist";

    if (/^[\t ]*[-*+]\s/m.test(t) || /^[\t ]*\d+\.\s/m.test(t)) return "list";

    if (t.length > 300 && /\n\n/.test(t)) return "structured";

    return "plain";
  }

  return { select: select };
})();

// ---------------------------------------------------------------------
// VMWrapReplyTables - put every rendered table inside a horizontal scroll
// container. Keeps wide tables inside the message bubble on mobile instead
// of widening the bubble (or the whole chat) beyond the viewport.
// ---------------------------------------------------------------------
window.VMWrapReplyTables = function (root) {
  "use strict";
  if (!root || typeof root.querySelectorAll !== "function") return;
  try {
    var tables = root.querySelectorAll("table");
    if (tables.length && root.classList) root.classList.add("has-table");
    for (var i = 0; i < tables.length; i++) {
      var tbl = tables[i];
      if (!tbl || !tbl.parentNode) continue;
      if (tbl.parentNode.classList && tbl.parentNode.classList.contains("vm-table-wrap")) continue;
      var wrap = document.createElement("div");
      wrap.className = "vm-table-wrap";
      tbl.parentNode.insertBefore(wrap, tbl);
      wrap.appendChild(tbl);
    }
  } catch (e) {}
};

// ---------------------------------------------------------------------
// VMAddCodeCopyButtons - add a working "Copy" button to every code block
// ---------------------------------------------------------------------
window.VMAddCodeCopyButtons = function (bub) {
  "use strict";
  if (!bub || typeof bub.querySelectorAll !== "function") return;
  try {
    var blocks = bub.querySelectorAll("pre");
    for (var i = 0; i < blocks.length; i++) {
      var pre = blocks[i];
      if (pre.classList && pre.classList.contains("vm-code-formatted")) continue;
      // vm_richrender.js owns dark code cards; don't add a second absolute
      // copy button inside those cards.
      if (pre.classList && pre.classList.contains("vm-code-card-body")) continue;
      if (pre.parentNode && pre.parentNode.classList && pre.parentNode.classList.contains("vm-code-card")) continue;
      if (pre.classList) pre.classList.add("vm-code-formatted");
      pre.style.position = "relative";
      var btn = document.createElement("button");
      btn.className = "vm-code-copy";
      btn.title = "Copy code";
      btn.type = "button";
      btn.textContent = "Copy";
      btn.style.cssText = "position:absolute;top:8px;right:8px;z-index:2;background:rgba(255,255,255,0.12);border:1px solid rgba(255,255,255,0.2);color:#e2e8f0;padding:4px 8px;border-radius:4px;font-size:11px;cursor:pointer;";
      (function (p, b) {
        b.onclick = function () {
          var code = p.querySelector("code");
          var text = code ? (code.textContent || code.innerText || "") : (p.textContent || "");
          function reset(ok) {
            b.textContent = ok ? "Copied!" : "Copy";
            setTimeout(function () { b.textContent = "Copy"; }, 1200);
          }
          // Prefer the shared helper so Android WebView gets an execCommand
          // fallback when navigator.clipboard is unavailable.
          if (typeof window.VMCopyText === "function") {
            window.VMCopyText(text).then(reset, function () { reset(false); });
            return;
          }
          if (!navigator || !navigator.clipboard || !navigator.clipboard.writeText) { reset(false); return; }
          navigator.clipboard.writeText(text).then(function () { reset(true); }, function () { reset(false); });
        };
      })(pre, btn);
      pre.appendChild(btn);
    }
  } catch (e) {}
};

// ---------------------------------------------------------------------
// VMEnrichChoices - make <vm-choice> elements selectable chips.
// Convention: [choice: Label] or [choice: Label | value]
// ---------------------------------------------------------------------
window.VMEnrichChoices = function (bub) {
  "use strict";
  if (!bub || typeof bub.querySelectorAll !== "function") return;
  try {
    var choices = bub.querySelectorAll("vm-choice");
    var selectedValue = null; // single-select within a bubble
    for (var i = 0; i < choices.length; i++) {
      var el = choices[i];
      if (el.classList && el.classList.contains("vm-choice-enhanced")) continue;
      if (el.classList) el.classList.add("vm-choice-enhanced");
      var value = el.getAttribute("data-value") || "";
      var label = el.getAttribute("data-label") || el.textContent || "";
      el.style.cssText = "display:inline-flex;align-items:center;gap:8px;border:1px solid rgba(148,163,184,0.25);border-radius:999px;background:rgba(15,23,42,0.5);color:#e2e8f0;padding:6px 12px;font-size:13px;cursor:pointer;user-select:none;margin:2px;";
      el.title = label;
      el.setAttribute("role", "button");
      el.setAttribute("aria-pressed", "false");
      el.tabIndex = 0;
      (function (el, value, label) {
        function select() {
          if (selectedValue !== null) {
            var prev = bub.querySelector('vm-choice[data-selected="true"]');
            if (prev) {
              prev.setAttribute("data-selected", "false");
              prev.setAttribute("aria-pressed", "false");
              prev.style.cssText = "display:inline-flex;align-items:center;gap:8px;border:1px solid rgba(148,163,184,0.25);border-radius:999px;background:rgba(15,23,42,0.5);color:#e2e8f0;padding:6px 12px;font-size:13px;cursor:pointer;user-select:none;margin:2px;";
            }
          }
          selectedValue = value;
          el.setAttribute("data-selected", "true");
          el.setAttribute("aria-pressed", "true");
          el.style.cssText = "display:inline-flex;align-items:center;gap:8px;border:1px solid #00d4ff;border-radius:999px;background:rgba(0,212,255,0.15);color:#00d4ff;padding:6px 12px;font-size:13px;cursor:pointer;user-select:none;margin:2px;";
          // Announce selection to the conversation via a lightweight callback if present.
          if (typeof window.onVmChoiceSelected === "function") {
            try { window.onVmChoiceSelected(value, label, el); } catch (e) {}
          }
        }
        el.addEventListener("click", function (e) { e.preventDefault(); select(); }, false);
        el.addEventListener("keydown", function (e) {
          if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(); }
        }, false);
      })(el, value, label);
    }
  } catch (e) {}
};

// ---------------------------------------------------------------------
// VMEnrichCircles - make <vm-circle> elements selectable radio controls.
// Convention: [circle: Label] or [circle: Label | value]
// ---------------------------------------------------------------------
window.VMEnrichCircles = function (bub) {
  "use strict";
  if (!bub || typeof bub.querySelectorAll !== "function") return;
  try {
    var circles = bub.querySelectorAll("vm-circle");
    var selectedValue = null;
    for (var i = 0; i < circles.length; i++) {
      var el = circles[i];
      if (el.classList && el.classList.contains("vm-circle-enhanced")) continue;
      if (el.classList) el.classList.add("vm-circle-enhanced");
      var value = el.getAttribute("data-value") || "";
      var label = el.getAttribute("data-label") || el.textContent || "";
      el.style.cssText = "position:relative;display:inline-flex;align-items:center;justify-content:center;width:44px;height:44px;border:2px solid rgba(148,163,184,0.35);border-radius:50%;background:#0b1220;color:#e2e8f0;font-size:13px;cursor:pointer;user-select:none;margin:4px;";
      el.title = label;
      el.setAttribute("role", "radio");
      el.setAttribute("aria-checked", "false");
      el.tabIndex = 0;
      // Inner label
      var span = document.createElement("span");
      span.textContent = label;
      span.style.cssText = "font-size:11px;pointer-events:none;";
      el.appendChild(span);
      (function (el, value, label) {
        function select() {
          if (selectedValue !== null) {
            var prev = bub.querySelector('vm-circle[data-selected="true"]');
            if (prev) {
              prev.setAttribute("data-selected", "false");
              prev.setAttribute("aria-checked", "false");
              prev.style.cssText = "position:relative;display:inline-flex;align-items:center;justify-content:center;width:44px;height:44px;border:2px solid rgba(148,163,184,0.35);border-radius:50%;background:#0b1220;color:#e2e8f0;font-size:13px;cursor:pointer;user-select:none;margin:4px;";
            }
          }
          selectedValue = value;
          el.setAttribute("data-selected", "true");
          el.setAttribute("aria-checked", "true");
          el.style.cssText = "position:relative;display:inline-flex;align-items:center;justify-content:center;width:44px;height:44px;border:2px solid #00d4ff;border-radius:50%;background:#00d4ff;color:#000;font-size:13px;cursor:pointer;user-select:none;margin:4px;";
          if (typeof window.onVmCircleSelected === "function") {
            try { window.onVmCircleSelected(value, label, el); } catch (e) {}
          }
        }
        el.addEventListener("click", function (e) { e.preventDefault(); select(); }, false);
        el.addEventListener("keydown", function (e) {
          if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(); }
        }, false);
      })(el, value, label);
    }
  } catch (e) {}
};

// ---------------------------------------------------------------------
// VMEnrichCards - enhance <vm-card> info cards with link support.
// Convention: [card: Title | Description] plus optional [Image: url]
// ---------------------------------------------------------------------
window.VMEnrichCards = function (bub) {
  "use strict";
  if (!bub || typeof bub.querySelectorAll !== "function") return;
  try {
    var cards = bub.querySelectorAll("vm-card");
    for (var i = 0; i < cards.length; i++) {
      var el = cards[i];
      if (el.classList && el.classList.contains("vm-card-enhanced")) continue;
      if (el.classList) el.classList.add("vm-card-enhanced");
      var titleEl = el.querySelector("vm-card-title");
      var descEl = el.querySelector("vm-card-desc");
      var title = titleEl ? titleEl.textContent : "";
      var desc = descEl ? descEl.textContent : "";
      var href = el.getAttribute("data-href") || "";
      el.style.cssText = "display:flex;gap:10px;align-items:flex-start;margin:10px 0;border:1px solid rgba(148,163,184,0.14);border-radius:10px;background:rgba(15,23,42,0.4);padding:10px 12px;cursor:" + (href ? "pointer" : "default") + ";";
      if (href) {
        el.title = title;
        el.setAttribute("role", "link");
        el.setAttribute("aria-label", title);
        el.tabIndex = 0;
        (function (el, href) {
          el.addEventListener("click", function (e) {
            e.preventDefault();
            try { window.open(href, "_blank", "noopener,noreferrer"); } catch (e) {}
          }, false);
          el.addEventListener("keydown", function (e) {
            if (e.key === "Enter") { e.preventDefault(); try { window.open(href, "_blank", "noopener,noreferrer"); } catch (e2) {} }
          }, false);
        })(el, href);
      }
    }
  } catch (e) {}
};

// ---------------------------------------------------------------------
// VMEnrichCopyboxes - add working copy buttons to <vm-copybox> elements.
// Convention: [copybox: content]
// ---------------------------------------------------------------------
window.VMEnrichCopyboxes = function (bub) {
  "use strict";
  if (!bub || typeof bub.querySelectorAll !== "function") return;
  try {
    var boxes = bub.querySelectorAll("vm-copybox");
    for (var i = 0; i < boxes.length; i++) {
      var el = boxes[i];
      if (el.classList && el.classList.contains("vm-copybox-enhanced")) continue;
      if (el.classList) el.classList.add("vm-copybox-enhanced");
      var text = el.textContent || "";
      el.style.cssText = "display:flex;gap:8px;align-items:center;margin:8px 0;border:1px solid rgba(148,163,184,0.14);border-radius:8px;background:#04070f;overflow:hidden;";
      var pre = document.createElement("pre");
      pre.style.cssText = "margin:0;flex:1;min-width:0;padding:10px 12px;font:13px ui-monospace,SFMono-Regular,Menlo,monospace;color:#c8d3e8;overflow:auto;white-space:pre-wrap;word-break:break-word;";
      pre.textContent = text;
      var btn = document.createElement("button");
      btn.textContent = "Copy";
      btn.style.cssText = "flex:0 0 auto;background:rgba(0,212,255,0.15);border:1px solid rgba(0,212,255,0.3);color:#00d4ff;padding:6px 10px;border-radius:6px;font-size:12px;cursor:pointer;";
      (function (el, pre, btn) {
        btn.addEventListener("click", function (e) {
          e.stopPropagation();
          function reset(ok) {
            btn.textContent = ok ? "Copied!" : "Copy";
            setTimeout(function () { btn.textContent = "Copy"; }, 1200);
          }
          if (typeof window.VMCopyText === "function") {
            window.VMCopyText(pre.textContent).then(reset, function () { reset(false); });
            return;
          }
          if (!navigator || !navigator.clipboard || !navigator.clipboard.writeText) { reset(false); return; }
          navigator.clipboard.writeText(pre.textContent).then(function () { reset(true); }, function () { reset(false); });
        }, false);
      })(el, pre, btn);
      // Rebuild: pre + button
      el.innerHTML = "";
      el.appendChild(pre);
      el.appendChild(btn);
    }
  } catch (e) {}
};

// ---------------------------------------------------------------------
// VMRenderMath - render mathematical expressions in a bubble via KaTeX.
// Runs after innerHTML is set so KaTeX output is never re-sanitized.
// ---------------------------------------------------------------------
window.VMRenderMath = function (bub) {
  "use strict";
  if (!bub || typeof bub.querySelectorAll !== "function") return;
  try {
    if (typeof renderMathInElement === "function") {
      renderMathInElement(bub, {
        delimiters: [
          { left: "$$", right: "$$", display: true },
          { left: "\\[", right: "\\]", display: true },
          { left: "\\(", right: "\\)", display: false },
          { left: "$", right: "$", display: false }
        ],
        throwOnError: false
      });
    } else if (typeof katex !== "undefined" && typeof katex.renderToString === "function") {
      var maths = bub.querySelectorAll("span.vm-math, .math");
      for (var i = 0; i < maths.length; i++) {
        try {
          var m = maths[i];
          var src = m.textContent || m.getAttribute("data-math") || "";
          if (src) m.innerHTML = katex.renderToString(src, { throwOnError: false });
        } catch (e) {}
      }
    }
  } catch (e) {}
};

// ---------------------------------------------------------------------
// VMFormatRichBubble - apply post-render formatting (highlight, math,
// copy buttons) to an enriched assistant bubble. Called once innerHTML is
// set so formatter output is never re-sanitized. Safe no-op if CDN libs
// fail to load; content remains readable.
// ---------------------------------------------------------------------
window.VMFormatRichBubble = function (bub) {
  "use strict";
  if (!bub || typeof bub.querySelectorAll !== "function") return;
  if (bub.classList && bub.classList.contains("vm-fmt-done")) return;
  try {
    // Syntax highlighting for code blocks.
    if (typeof hljs !== "undefined") {
      var blocks = bub.querySelectorAll("pre code");
      for (var i = 0; i < blocks.length; i++) {
        try { hljs.highlightElement(blocks[i]); } catch (e) {}
      }
    }
    // Mathematical expressions.
    window.VMRenderMath(bub);
    // Working copy buttons on code blocks.
    window.VMAddCodeCopyButtons(bub);
    // Interactive choice chips.
    window.VMEnrichChoices(bub);
    // Circular selection controls.
    window.VMEnrichCircles(bub);
    // Information cards.
    window.VMEnrichCards(bub);
    // Copyable text boxes.
    window.VMEnrichCopyboxes(bub);
  } catch (e) {}
  if (bub.classList) bub.classList.add("vm-fmt-done");
};

// Once the page (and deferred CDN libs: KaTeX / highlight.js) has loaded,
// format any rich bubbles that were enriched before the libs were ready
// (e.g. history replay during initial page load). Idempotent via vm-fmt-done.
if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  window.addEventListener("load", function () {
    try {
      var bubbles = document.querySelectorAll(".bubble.ai-rich");
      for (var i = 0; i < bubbles.length; i++) {
        window.VMFormatRichBubble(bubbles[i]);
      }
    } catch (e) {}
  });
}

// ---------------------------------------------------------------------
// VMEnrichAssistantReply - enrich a completed assistant bubble
// Plain/simple answers are left as plain text (no behavior change).
// ---------------------------------------------------------------------
window.VMEnrichAssistantReply = function (bub, fullText, sourceMetadata, sources) {
  "use strict";
  if (!bub || !fullText || !fullText.trim()) return;
  if (typeof window.VMPresentationSelector === "undefined" ||
      typeof window.VMRichRender === "undefined") return;
  try {
    // Drop a raw leading source-domain echo before choosing a presentation.
    var t = VMCleanDomainEcho(fullText, sourceMetadata);
    var fmt = window.VMPresentationSelector.select(t);
    // vm-fix19: render markdown for AI replies with any markdown syntax
    // (bold, italic, headings, lists, tables, code, blockquotes, links)
    // so raw ** * # - symbols never appear unrendered. Only truly plain
    // short answers with no markdown markers stay as plain text.
    var hasMd = /\*\*|\*[^*]|^#{1,6}\s|^[-*+]\s|^\d+\.\s|```|~~~|\|.*\|.*\n.*\|[-: ]|^>\s|\[.+\]\(.+\)|^---+$/m.test(t);
    var hasEntity = /\[\[(?:ENTITY|CARD):/i.test(t) || /```vm-card/i.test(t);
    var hasVmCard = /```vm-card/i.test(t);
    var hasCitation = /【[^】]+】|\[[A-Za-z][A-Za-z0-9 .&'\-]{1,40}\](?!\()/m.test(t);
    if (fmt === "plain" && !hasMd && !hasEntity && !hasCitation) return;
    var pillSources = (Array.isArray(sourceMetadata) && sourceMetadata.length)
      ? sourceMetadata
      : (Array.isArray(sources) ? sources : []);
    var html = window.VMRichRender.render(t, pillSources);
    if (!html || !html.trim()) return;
    // For very short pure-text that rendered to just a simple <p>, keep plain
    // to avoid unnecessary DOM churn — but only if no markdown was present.
    if (fmt === "plain" && !hasMd && !hasEntity && !hasCitation) return;
    bub.innerHTML = html;
    // Re-run pill hydration now that evt.done may have delivered source metadata.
    if (pillSources.length && typeof window.VMRichRender.hydrateCitePills === "function") {
      window.VMRichRender.hydrateCitePills(bub, pillSources);
    }
    // Source metadata can arrive after the text stream. Fill empty entity logos
    // and links in place so a late logo payload is never missed.
    if (pillSources.length && typeof window.VMRichRender.hydrateEntityCards === "function") {
      window.VMRichRender.hydrateEntityCards(bub, pillSources);
    }

    // Hydrate vm-card entity thumbnails (client-cached, no spam during re-renders).
    if ((hasVmCard || (bub.querySelector && bub.querySelector('.vm-card-entity[data-vm-image-query]'))) && typeof window.VMRichRender.hydrateVmCards === "function") {
      window.VMRichRender.hydrateVmCards(bub);
    }
    // Wrap tables for horizontal scrolling on mobile/desktop without dropping content.
    window.VMWrapReplyTables(bub);
    // Post-render formatting: syntax highlighting, math, copy buttons.
    if (typeof window.VMFormatRichBubble === "function") {
      window.VMFormatRichBubble(bub);
    }
    bub.classList.add("ai-rich");
  } catch (e) {
    // Keep the existing plain-text bubble on any unexpected error.
  }
};

// vm-b: hydrate persona voices on load (cloud wins)
try{ if(typeof document!=='undefined'){ if(document.readyState==='loading'){ document.addEventListener('DOMContentLoaded', function(){ try{ _vmHydratePersonaVoices(); }catch(e){} }); } else { _vmHydratePersonaVoices(); } } }catch(e){}
