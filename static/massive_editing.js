/* ValleyMind — conversational video editing bridge
   -----------------------------------------------------------
   There is no manual editing workspace any more. This file powers the small
   chat-side Studio Asset Stickers picker and owns the pending video-edit state
   for the main composer. It turns the user's chat answers into the same
   /api/editing/run + /api/studio/job/<id> requests the real FFmpeg pipeline has
   always used, then renders the finished MP4 as an icon-only card in chat.

   No sticker packs or heavy media are bundled: built-ins come from the asset
   routes, and user uploads are routed through the editing asset library.
*/
(function () {
  "use strict";

  var CACHE_BUST = "?v=9";
  var MAX_POLLS = 240;
  var POLL_MS = 1500;

  var PLACEMENTS = [
    { value: "tl", label: "Top Left" },
    { value: "tr", label: "Upper Right" },
    { value: "bl", label: "Lower Left" },
    { value: "br", label: "Lower Right" },
    { value: "center", label: "Center" }
  ];

  var state = {
    video: null,
    photo: null,
    fileName: "",
    media: [],
    instruction: "",
    awaiting: false,
    autoEdit: false,
    photoEdit: false,
    sticker: null,
    placement: "br",
    stickers: [],
    uploaded: [],
    jobId: "",
    lastVideoUrl: "",
    pickerLoaded: false
  };

  function win() {
    return typeof window !== "undefined" ? window : {};
  }

  // One shared brief for the preview chip and typed "auto edit" prompts. The
  // settings module owns the wording so both entry points stay in sync.
  function autoEditBrief() {
    var shared = win().VM_AUTO_EDIT_BRIEF;
    if (typeof shared === "string" && shared.trim()) return shared.trim();
    return "Auto Edit: tighten dead air, add beat-synced speed ramps, bold word-by-word " +
      "captions, context-matched reaction cutaways and stickers, and royalty-free " +
      "music ducked under my voice when needed. Keep my original video and voice.";
  }

  function entryPoints() {
    var shared = win().VM_VIDEO_EDIT_ENTRY_POINTS;
    if (Array.isArray(shared) && shared.length) return shared;
    return [
      { id: "auto", label: "Auto Edit", prompt: "Auto Edit" },
      { id: "custom", label: "Custom Prompt", prompt: "" }
    ];
  }

  function autoEditOverrides() {
    return { autocut: true, semantic: true, reactions: true, music: "auto" };
  }

  // Natural requests are recognised from the words, never from command names.
  // settings.js owns the shared vocabulary; core/brain.py mirrors it server-side.
  function naturalEditPattern() {
    var shared = win().VM_NATURAL_EDIT_PATTERN;
    if (typeof shared === "string" && shared) return shared;
    return "(?:" +
      "\\b(?:edit|fix|enhance|polish|retouch|refine|improve|beautify|brighten|sharpen|" +
      "clean|tidy|touch|clean\\s+up|tidy\\s+up|touch\\s+up)\\b[\\s\\S]{0,48}?" +
      "\\b(?:this|it|that|here|video|clip|footage|photo|picture|image|selfie|shot)\\b|" +
      "\\bmake\\s+(?:it|this|that|everything|my\\s+(?:video|clip|photo|picture|image|selfie))\\s+" +
      "(?:pop|better|look\\s+better|stand\\s+out|shine|sparkle|slap)\\b|" +
      "\\badd\\s+(?:some\\s+)?(?:vibes?|pizzazz|sparkle|life|energy|flair)\\b|" +
      "\\bgive\\s+(?:it|this|that)\\s+(?:a\\s+)?(?:glow|pop|life|vibe)\\b)";
  }

  function naturalEditPhrases() {
    var shared = win().VM_NATURAL_EDIT_PHRASES;
    return Array.isArray(shared) && shared.length ? shared : [
      "edit this", "fix this", "fix this up", "make it pop", "make this look better",
      "polish this", "add vibes", "enhance this"
    ];
  }

  function isNaturalEdit(text) {
    var brief = briefText(text);
    if (!brief) return false;
    try { return new RegExp(naturalEditPattern(), "i").test(brief); }
    catch (e) { return false; }
  }

  function doc() {
    return typeof document !== "undefined" ? document : null;
  }

  function byId(id) {
    var d = doc();
    return d && typeof d.getElementById === "function" ? d.getElementById(id) : null;
  }

  function esc(value) {
    var fn = win().VMEscapeHtmlAttr;
    if (typeof fn === "function") return fn(value);
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#039;");
  }

  function downloadIcon() {
    var fn = win().VMDownloadIconSvg;
    return typeof fn === "function" ? fn() : "";
  }

  function regenerateIcon() {
    var fn = win().VMRegenerateIconSvg;
    return typeof fn === "function" ? fn() : "";
  }

  function spinnerIcon() {
    var fn = win().VMDownloadSpinnerSvg;
    return typeof fn === "function" ? fn() : "";
  }

  function sharedPlacements() {
    var list = win().VM_MASSIVE_STICKER_PLACEMENTS;
    return Array.isArray(list) && list.length ? list : PLACEMENTS;
  }

  function normalizePlacement(value) {
    var raw = String(value || "").trim().toLowerCase().replace(/[\s_\-]+/g, " ");
    var map = {
      "tl": "tl", "top left": "tl", "upper left": "tl", "top-left": "tl",
      "tr": "tr", "top right": "tr", "upper right": "tr", "top-right": "tr",
      "bl": "bl", "bottom left": "bl", "lower left": "bl", "bottom-left": "bl",
      "br": "br", "bottom right": "br", "lower right": "br", "bottom-right": "br",
      "center": "center", "centre": "center", "middle": "center"
    };
    return map[raw] || "br";
  }

  function authOptions(options) {
    var out = { credentials: "include", headers: {} };
    var make = win().authHeaders;
    var headers = typeof make === "function" ? make() : {};
    if (headers && typeof headers === "object") {
      Object.keys(headers).forEach(function (k) { out.headers[k] = headers[k]; });
    }
    if (options) {
      Object.keys(options).forEach(function (k) {
        if (k === "headers") {
          var extra = options[k] || {};
          Object.keys(extra).forEach(function (h) { out.headers[h] = extra[h]; });
        } else {
          out[k] = options[k];
        }
      });
    }
    return out;
  }

  function requestJson(path, options) {
    var w = win();
    var fn = typeof w.apiFetch === "function" ? w.apiFetch : w.fetch;
    if (typeof fn !== "function") return Promise.reject(new Error("Network unavailable."));
    return Promise.resolve(fn(path, authOptions(options || {}))).then(function (resp) {
      if (!resp || typeof resp.json !== "function") {
        throw new Error("Invalid server response.");
      }
      return resp.json().then(function (data) {
        if (resp.ok === false && (!data || data.status === "error")) {
          throw new Error((data && data.message) || "Request failed.");
        }
        return data || {};
      });
    });
  }

  function cleanName(name) {
    return String(name || "video").replace(/[\[\]\r\n]/g, " ").trim() || "video";
  }

  function marker() {
    return state.fileName ? "[VIDEO_ATTACHED: " + cleanName(state.fileName) + "]" : "";
  }

  function briefText(text) {
    return String(text || "").replace(/\[VIDEO_ATTACHED:[^\]]*\]/gi, " ").trim();
  }

  // Typed Auto Edit / AutoCut prompts are a first-class entry point, not a
  // question to clarify. The preview chip uses the same route via autoEdit().
  function isAutoEdit(text) {
    return /\b(?:auto[\s-]?(?:edit|cut)|autocut|one[\s-]?tap(?:\s+(?:edit|cut))?)\b/i
      .test(briefText(text));
  }

  function isConfirmation(text) {
    return /\b(?:edit|make)\s+it\s+now\b|\bmake\s+it\s+viral\s+now\b|^\s*(?:yes|yeah|yep|yup|sure|ok|okay|go\s+ahead|proceed|do\s+it|that\s+works|looks\s+good)\b/i.test(String(text || ""));
  }

  var _STYLE_RE = /\b(?:style|trend|viral|hype|hypebeast|cinematic|funny|meme|comedy|aesthetic|reel|shorts|tiktok|phonk|energetic|clean|dramatic|sports)\b/i;
  var _STICKER_RE = /\b(?:sticker|stickers|emoji|gif|overlay|reference|top\s+left|upper\s+right|lower\s+left|lower\s+right|bottom\s+left|bottom\s+right|center|centre)\b/i;
  var _CAMERA_RE = /\b(?:zoom|punch|slow[\s-]?mo|slow[\s-]?motion|angle|camera|captions?|subtitles?|text|cutaway|reaction|beat|transition|widescreen|vertical|16:9|9:16)\b/i;
  var _ACTION_RE = /\b(?:add|put|place|splice|insert|overlay|slow|speed|zoom|cut|trim|tighten|remove|change|make|give|use|apply|sync|duck|keep|turn|bring|drop)\b/i;
  var _SPECIFIC_RE = /\b(?:sticker|stickers|emoji|gif|overlay|reference|top\s+left|upper\s+right|lower\s+left|lower\s+right|bottom\s+left|bottom\s+right|center|centre|zoom|punch|slow[\s-]?mo|slow[\s-]?motion|angle|camera|captions?|subtitles?|text|cutaway|reaction|meme|beat|transition|widescreen|vertical|16:9|9:16|music|song|track|audio)\b/i;

  function isDetailed(text) {
    var brief = briefText(text);
    var style = _STYLE_RE.test(brief);
    var stickers = _STICKER_RE.test(brief);
    var camera = _CAMERA_RE.test(brief);
    return (style ? 1 : 0) + (stickers ? 1 : 0) + (camera ? 1 : 0) >= 2;
  }

  // A concrete instruction ("add captions", "splice a reaction at the pause")
  // is already an answer — only bare vibe requests such as "make this viral"
  // need the three-question gate.
  function isConcrete(text) {
    var brief = briefText(text);
    if (!brief || isAutoEdit(brief)) return false;
    if (isNaturalEdit(brief)) return true;
    if (_ACTION_RE.test(brief) && _SPECIFIC_RE.test(brief)) return true;
    return brief.split(/\s+/).length >= 12 && _SPECIFIC_RE.test(brief);
  }

  function mergeInstruction(previous, answer) {
    var a = String(previous || "").trim();
    var b = String(answer || "").trim();
    if (!a) return b;
    if (!b) return a;
    if (a.toLowerCase().indexOf(b.toLowerCase()) >= 0) return a;
    return a + "\nAdditional direction from the user: " + b;
  }

  /* A multipart upload needs the actual File/Blob bytes. A persisted URL or a
     blob: preview string is not a file and previously produced "Failed to read
     this video file." Reject those before they reach prepare()/buildFormData(). */
  function isUploadableFile(value) {
    if (!value || typeof value !== "object") return false;
    var scope = win();
    var nativeFile = typeof scope.File === "function" && scope.File.prototype &&
      typeof scope.File.prototype.arrayBuffer === "function";
    var nativeBlob = typeof scope.Blob === "function" && scope.Blob.prototype &&
      typeof scope.Blob.prototype.arrayBuffer === "function";
    if (nativeFile && value instanceof scope.File) return true;
    if (nativeBlob && value instanceof scope.Blob) return true;
    if (typeof value.arrayBuffer === "function") return true;
    // Node/test shims have no native File/Blob constructors. Accept only a
    // filename-shaped descriptor there; URL strings were rejected above.
    return !nativeFile && !nativeBlob &&
      typeof value.name === "string" && !!value.name &&
      !/^(?:blob|data|https?):/i.test(value.name) && !/[\r\n]/.test(value.name);
  }

  function hasInvalidVideo(atts) {
    for (var i = 0; i < atts.length; i++) {
      var a = atts[i];
      if (a && a.kind === "video" && a.status !== "failed" && a.status !== "removed" &&
          !isUploadableFile(a.file)) return true;
    }
    return false;
  }

  function pickVideo(atts, preferredId) {
    var fallback = null;
    for (var i = 0; i < atts.length; i++) {
      var a = atts[i];
      if (!a || a.kind !== "video" || !isUploadableFile(a.file) ||
          a.status === "failed" || a.status === "removed") continue;
      if (preferredId != null && String(a.id) === String(preferredId)) return a;
      if (!fallback) fallback = a;
    }
    return fallback;
  }

  function pickImage(atts) {
    for (var i = 0; i < atts.length; i++) {
      var a = atts[i];
      if (!a || a.kind !== "image" || !isUploadableFile(a.file) ||
          a.status === "failed" || a.status === "removed") continue;
      return a;
    }
    return null;
  }

  /* Capture the current composer attachments before send() clears them. The
     attachment type picks the pipeline: videos arm the render bridge, photos
     are handed to the server-side reference-image editor. Natural edit words
     work for both; only the optional chip needs the Auto Edit command text. */
  function prepare(text, attachments, options) {
    var opts = options || {};
    var atts = Array.isArray(attachments) ? attachments : [];
    var video = pickVideo(atts, opts.preferAttachmentId);
    var photo = video ? null : pickImage(atts);

    var wasAwaiting = state.awaiting;
    var said = String(text || "").trim();
    var confirmed = isConfirmation(said);
    var auto = !!opts.autoEdit || isAutoEdit(said);
    var natural = isNaturalEdit(said);
    var shouldRun = false;

    var invalidVideo = hasInvalidVideo(atts);
    if (video && !isUploadableFile(video.file)) invalidVideo = true;

    if (video) {
      state.video = video.file;
      state.photo = null;
      state.photoEdit = false;
      state.fileName = cleanName(video.name);
      state.autoEdit = auto;
      state.instruction = auto ? autoEditBrief()
        : (wasAwaiting ? mergeInstruction(state.instruction, said) : said);
      shouldRun = !!state.video && (auto || confirmed || natural ||
        isDetailed(said) || isConcrete(said));
      state.awaiting = !!state.video && !shouldRun;
    } else if (photo) {
      state.video = null;
      state.fileName = "";
      state.awaiting = false;
      state.photo = { file: photo.file, name: cleanName(photo.name) };
      state.photoEdit = natural;
      state.autoEdit = false;
      state.instruction = said;
    } else if (state.awaiting && said && !/\?$/.test(said)) {
      state.photo = null;
      state.photoEdit = false;
      state.autoEdit = auto;
      if (auto) state.instruction = autoEditBrief();
      else if (!confirmed) state.instruction = mergeInstruction(state.instruction, said);
      state.awaiting = false;
      shouldRun = true;
    }

    if ((video || wasAwaiting) && atts.length) {
      var media = state.media.slice();
      for (var j = 0; j < atts.length; j++) {
        var m = atts[j];
        if (m && isUploadableFile(m.file) && (m.kind === "image" || m.kind === "audio") &&
            m.status !== "failed" && m.status !== "removed") {
          if (!media.some(function (existing) { return existing.file === m.file; })) {
            media.push({ file: m.file, name: cleanName(m.name), kind: m.kind });
          }
        }
      }
      state.media = media;
    }

    return {
      active: !!state.video,
      fileName: state.fileName,
      marker: state.video ? marker() : "",
      shouldRun: !!state.video && shouldRun,
      autoEdit: !!state.autoEdit,
      instruction: state.instruction,
      kind: state.video ? "video" : (photo ? "photo" : ""),
      photo: state.photo ? {
        fileName: state.photo.name,
        intent: state.photoEdit ? said : "",
        edit: !!state.photoEdit
      } : null,
      photoEdit: !!state.photoEdit,
      error: invalidVideo
        ? "This video is no longer available. Please attach it again."
        : ""
    };
  }

  function setPlacement(value) {
    state.placement = normalizePlacement(value);
    renderPicker();
    return state.placement;
  }

  function selectSticker(index) {
    var item = state.stickers[Number(index) || 0];
    if (!item || !item.url) return null;
    state.sticker = { name: item.name || "sticker", url: item.url, kind: item.kind || "sticker" };
    renderPicker();
    return state.sticker;
  }

  function pickerItemsHtml() {
    var items = state.stickers.slice(0, 24);
    if (!items.length) {
      return '<div class="vm-sticker-picker-empty">Your uploaded stickers and the built-in set will appear here.</div>';
    }
    return items.map(function (item, index) {
      var selected = state.sticker && state.sticker.url === item.url;
      return '<button type="button" class="vm-sticker-picker-item' + (selected ? ' selected' : '') +
        '" onclick="VMChatEdit.selectSticker(' + index + ')" title="' + esc(item.name) + '">' +
        '<img src="' + esc(item.url) + '" alt="' + esc(item.name) + '">' +
        '<span>' + esc(item.name) + '</span></button>';
    }).join("");
  }

  function renderPicker() {
    var picker = byId("vmStickerPicker");
    if (!picker) return;
    var placement = sharedPlacements().map(function (p) {
      var value = normalizePlacement(p.value);
      var active = value === state.placement;
      return '<button type="button" class="vm-sticker-place' + (active ? ' active' : '') +
        '" onclick="VMChatEdit.setPlacement(\'' + value + '\')">' + esc(p.label) + '</button>';
    }).join("");
    var chosen = state.sticker ? esc(state.sticker.name) + ' · ' + esc(state.placement) : 'No sticker selected';
    picker.innerHTML =
      '<div class="vm-sticker-picker-head"><strong>Studio Asset Stickers</strong>' +
      '<button type="button" class="vm-sticker-picker-close" onclick="VMChatEdit.closeStickerPicker()" aria-label="Close">×</button></div>' +
      '<div class="vm-sticker-picker-section"><span>Placement</span><div class="vm-sticker-places">' + placement + '</div></div>' +
      '<div class="vm-sticker-picker-section"><span>Sticker</span><div class="vm-sticker-picker-grid">' + pickerItemsHtml() + '</div></div>' +
      '<div class="vm-sticker-picker-foot"><span>' + chosen + '</span>' +
      '<button type="button" onclick="document.getElementById(\'chatStickerInput\').click()">+ Custom</button></div>';
  }

  function initPicker() {
    var d = doc();
    if (!d || byId("vmStickerPicker")) return;
    var picker = d.createElement("div");
    picker.id = "vmStickerPicker";
    picker.className = "vm-sticker-picker";
    picker.style.display = "none";
    picker.innerHTML = '<div class="vm-sticker-picker-head"><strong>Studio Asset Stickers</strong></div>';
    (d.body || d.documentElement).appendChild(picker);
  }

  function toggleStickerPicker() {
    initPicker();
    var picker = byId("vmStickerPicker");
    if (!picker) return;
    var open = picker.style && picker.style.display === "block";
    picker.style.display = open ? "none" : "block";
    if (!open) {
      renderPicker();
      if (!state.pickerLoaded) refreshStickers();
    }
  }

  function closeStickerPicker() {
    var picker = byId("vmStickerPicker");
    if (picker) picker.style.display = "none";
  }

  function refreshStickers() {
    state.pickerLoaded = true;
    var builtIn = requestJson("/api/editing/stickers?type=stickers" + CACHE_BUST + "&v=stickers")
      .then(function (data) { return data.stickers || []; })
      .catch(function () { return []; });
    var gifs = requestJson("/api/editing/stickers?type=gifs" + CACHE_BUST + "&v=gifs")
      .then(function (data) { return data.stickers || []; })
      .catch(function () { return []; });
    var uploaded = requestJson("/api/editing/assets?category=sticker" + CACHE_BUST)
      .then(function (data) {
        state.uploaded = (data.assets || []).map(function (a) {
          return { name: a.name || a.title || "Uploaded sticker",
                   url: a.local_path || a.url || "", kind: "sticker" };
        }).filter(function (a) { return !!a.url; });
        return state.uploaded;
      })
      .catch(function () { return []; });
    return Promise.all([builtIn, gifs, uploaded]).then(function (lists) {
      var seen = {};
      state.stickers = [];
      [].concat(lists[0], lists[1], state.uploaded).forEach(function (item) {
        if (!item || !item.url || seen[item.url]) return;
        seen[item.url] = true;
        state.stickers.push({ name: item.name || "sticker", url: item.url,
                              kind: item.kind || "sticker" });
      });
      renderPicker();
      return state.stickers;
    });
  }

  function uploadStickers(files) {
    if (!files || !files.length) return Promise.resolve([]);
    var fd = new FormData();
    fd.append("category", "sticker");
    for (var i = 0; i < files.length; i++) fd.append("files", files[i], files[i].name);
    return requestJson("/api/editing/assets", { method: "POST", body: fd }).then(function (data) {
      var saved = (data.assets || []).map(function (a) {
        return { name: a.name || "Uploaded sticker", url: a.local_path || a.url || "",
                 kind: "sticker" };
      }).filter(function (a) { return !!a.url; });
      saved.forEach(function (item) {
        var exists = state.stickers.some(function (s) { return s.url === item.url; });
        if (!exists) state.stickers.push(item);
      });
      state.uploaded = saved.concat(state.uploaded);
      if (saved.length) state.sticker = saved[0];
      state.pickerLoaded = true;
      renderPicker();
      return saved;
    });
  }

  function buildFormData() {
    if (typeof state.video === "string") {
      throw new Error("This video is no longer available. Please attach it again.");
    }
    if (!state.video) throw new Error("Attach a video first.");
    if (!isUploadableFile(state.video)) {
      throw new Error("This video is no longer available. Please attach it again.");
    }
    var fd = new FormData();
    fd.append("video", state.video, state.fileName || "video.mp4");
    state.media.forEach(function (m) {
      if (isUploadableFile(m.file)) fd.append("media", m.file, m.name || "asset");
    });
    fd.append("instruction", state.instruction ||
      "Make this viral with bold word-synced captions, a zoom punch and a reaction cutaway");
    if (state.sticker && state.sticker.url) {
      fd.append("sticker_url", state.sticker.url);
      fd.append("sticker_name", state.sticker.name || "sticker");
      fd.append("sticker_pos", state.placement);
    }
    // Only the one-tap Auto Edit entry point opts into the full hands-off
    // configuration. Custom prompts keep the engine's normalized defaults.
    if (state.autoEdit) {
      fd.append("jit", JSON.stringify(autoEditOverrides()));
    }
    var brief = state.instruction || "";
    var aspect = /\b(?:widescreen|wide|landscape|16:9)\b/i.test(brief) ? "16:9"
      : (/\b(?:vertical|9:16)\b/i.test(brief) ? "9:16" : "");
    if (aspect) fd.append("manual", JSON.stringify({ canvas: { aspect: aspect } }));
    return fd;
  }

  function resultCardHtml(url, job) {
    var name = cleanName(state.fileName);
    var label = job && job.status === "done" ? "Edited video ready" : "Edited video";
    return '<div class="vm-edit-card-head"><span class="vm-edit-card-dot"></span>' +
      '<strong>' + label + '</strong><span class="vm-edit-card-name">' + esc(name) + '</span></div>' +
      '<video class="vm-edit-card-video" controls playsinline preload="metadata" src="' + esc(url) + '"></video>' +
      '<div class="vm-edit-card-actions">' +
      '<button type="button" class="vm-edit-icon-btn" aria-label="Download edited video" title="Download" onclick="VMChatEdit.download(this)">' + downloadIcon() + '</button>' +
      '<button type="button" class="vm-edit-icon-btn" aria-label="Regenerate edited video" title="Regenerate" onclick="VMChatEdit.regenerate(this)">' + regenerateIcon() + '</button>' +
      '</div>';
  }

  function appendCard(html, className, hostId) {
    var d = doc();
    if (!d || typeof d.createElement !== "function") return null;
    // Studio reuses the chat result lifecycle by passing its own host id.
    var host = (hostId && byId(hostId)) || byId("messages") || d.body;
    if (!host || typeof host.appendChild !== "function") return null;
    var card = d.createElement("div");
    card.className = className || "vm-edit-result-card";
    card.innerHTML = html;
    host.appendChild(card);
    return card;
  }

  function progressCard(message, hostId) {
    var card = appendCard(
      '<div class="vm-edit-progress"><span class="vm-edit-progress-spinner">' + spinnerIcon() +
      '</span><span class="vm-edit-progress-copy">' + esc(message || "Starting your edit…") + '</span></div>',
      "vm-edit-result-card vm-edit-pending", hostId);
    return {
      node: card,
      progress: function (job) {
        if (!card) return;
        var stage = job && Array.isArray(job.edit_plan)
          ? job.edit_plan.filter(function (s) { return s && s.status === "done"; }).length : 0;
        var total = job && Array.isArray(job.edit_plan) ? job.edit_plan.length : 0;
        var copy = card.querySelector ? card.querySelector(".vm-edit-progress-copy") : null;
        if (copy) {
          copy.textContent = total
            ? "Editing your video… " + stage + "/" + total + " steps"
            : "Editing your video…";
        }
      },
      done: function (job) {
        if (!card) return;
        state.lastVideoUrl = job.final_video || "";
        card.className = "vm-edit-result-card";
        card.innerHTML = resultCardHtml(state.lastVideoUrl, job);
      },
      fail: function (message) {
        if (!card) return;
        card.className = "vm-edit-result-card vm-edit-failed";
        card.innerHTML = '<div class="vm-edit-progress-copy">Edit failed: ' + esc(message) + '</div>';
      }
    };
  }

  function poll(jobId, card) {
    return new Promise(function (resolve, reject) {
      var attempts = 0;
      function tick() {
        attempts += 1;
        if (attempts > MAX_POLLS) {
          reject(new Error("The edit is taking longer than expected."));
          return;
        }
        requestJson("/api/studio/job/" + encodeURIComponent(jobId))
          .then(function (data) {
            var job = data.job || data;
            if (job.final_video || job.status === "done") {
              card.done(job);
              resolve(job);
              return;
            }
            if (job.status === "failed" || job.status === "aborted" || job.status === "budget_capped") {
              reject(new Error(job.error || job.message || "The edit could not be completed."));
              return;
            }
            card.progress(job);
            setTimeout(tick, POLL_MS);
          })
          .catch(reject);
      }
      tick();
    });
  }

  function start(options) {
    var opts = options || {};
    var hostId = opts.hostId || "";
    if (state.photo && state.photoEdit && !state.video) return startPhoto(opts);
    if (!state.video) return Promise.reject(new Error("Attach a video to edit."));
    var card = progressCard("Starting your edit…", hostId);
    var fd;
    try { fd = buildFormData(); } catch (e) { card.fail(e.message); return Promise.reject(e); }
    if (hostId) fd.append("result_host", hostId);
    return requestJson("/api/editing/run", { method: "POST", body: fd }).then(function (data) {
      var job = data.job || {};
      state.jobId = job.job_id || "";
      if (!state.jobId) throw new Error(data.message || "The edit could not be started.");
      card.progress(job);
      return poll(state.jobId, card);
    }).catch(function (e) {
      card.fail(e && e.message ? e.message : String(e));
      throw e;
    });
  }

  /* Photo-only edits use the local compositor. Stickers, emojis and captions
     never reach an image-generation provider. */
  function startPhoto(options) {
    var opts = options || {};
    var hostId = opts.hostId || "";
    if (!state.photo || !state.photo.file) return Promise.reject(new Error("Attach a photo to edit."));
    var card = progressCard("Placing your changes…", hostId);
    var fd = new FormData();
    fd.append("photo", state.photo.file, cleanName(state.photo.name));
    fd.append("instruction", state.instruction || "Polish this photo.");
    if (state.sticker && state.sticker.url) {
      fd.append("sticker_url", state.sticker.url);
      fd.append("sticker_name", state.sticker.name || "sticker");
    }
    fd.append("sticker_pos", normalizePlacement(state.placement));
    if (hostId) fd.append("result_host", hostId);
    return requestJson("/api/editing/photo", { method: "POST", body: fd }).then(function (data) {
      var job = data.job || {};
      if (!job.final_image) throw new Error(data.message || "The photo edit could not be finished.");
      state.lastVideoUrl = job.final_image;
      card.done({ status: "done", final_video: job.final_image, edit_plan: [] });
      return job;
    }).catch(function (e) {
      card.fail(e && e.message ? e.message : String(e));
      throw e;
    });
  }

  /* Preview-chip entry point: no typing, no clarification turn. It prepares the
     shared AutoCut brief from the tapped attachment (plus its companion media)
     and posts straight to the same /api/editing/run job as a typed edit. */
  function autoEdit(attachmentId, attachments) {
    var atts = Array.isArray(attachments) ? attachments : [];
    var plan = prepare(autoEditBrief(), atts, {
      autoEdit: true,
      preferAttachmentId: attachmentId
    });
    if (plan.error) return Promise.reject(new Error(plan.error));
    if (!plan.active) return Promise.reject(new Error("Attach a video to edit."));
    return start();
  }

  /* Server-side semantic intent. Attachment presence plus meaning decides
     create / modify / full_replace; command words are not routing triggers. */
  function classify(text, attachments, options) {
    var opts = options || {};
    var atts = Array.isArray(attachments) ? attachments : [];
    var payload = {
      message: String(text || ""),
      has_video: opts.hasVideo || atts.some(function (a) { return a && a.kind === "video"; }),
      has_image: opts.hasImage || atts.some(function (a) { return a && a.kind === "image"; }),
      has_audio: opts.hasAudio || atts.some(function (a) { return a && a.kind === "audio"; }),
      use_llm: opts.useLlm !== false
    };
    return requestJson("/api/crew/classify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    }).then(function (data) {
      return data && data.intent ? data : null;
    }).catch(function () { return null; });
  }

  function withSpinner(button, action) {
    if (button && typeof win().VMWithDownloadSpinner === "function") {
      return win().VMWithDownloadSpinner(button, action);
    }
    return Promise.resolve(typeof action === "function" ? action() : null);
  }

  function download(button) {
    return withSpinner(button, function () {
      if (!state.lastVideoUrl) return false;
      var d = doc();
      if (!d || typeof d.createElement !== "function") {
        if (win().open) win().open(state.lastVideoUrl, "_blank");
        return true;
      }
      var link = d.createElement("a");
      link.href = state.lastVideoUrl;
      link.download = (cleanName(state.fileName).replace(/\.[^.]+$/, "") || "valleymind-edit") + ".mp4";
      (d.body || d.documentElement).appendChild(link);
      if (typeof link.click === "function") link.click();
      if (link.parentNode) link.parentNode.removeChild(link);
      return true;
    });
  }

  function regenerate(button) {
    return withSpinner(button, function () { return start(); });
  }

  function reset() {
    state.video = null;
    state.photo = null;
    state.fileName = "";
    state.media = [];
    state.instruction = "";
    state.awaiting = false;
    state.autoEdit = false;
    state.photoEdit = false;
    state.sticker = null;
    state.placement = "br";
    state.jobId = "";
    state.lastVideoUrl = "";
  }

  function init() {
    initPicker();
    var d = doc();
    if (!d || typeof d.addEventListener !== "function") return;
    d.addEventListener("click", function (event) {
      var picker = byId("vmStickerPicker");
      var plus = byId("plusBtn");
      if (!picker || !event || !event.target) return;
      if (picker.style && picker.style.display !== "block") return;
      if (picker.contains && picker.contains(event.target)) return;
      if (plus && plus.contains && plus.contains(event.target)) return;
      closeStickerPicker();
    });
    var stickerInput = byId("chatStickerInput");
    if (stickerInput && typeof stickerInput.addEventListener === "function") {
      stickerInput.addEventListener("change", function (event) {
        uploadStickers(event.target.files);
        event.target.value = "";
      });
    }
  }

  var API = {
    VERSION: "chat-edit-9",
    PLACEMENTS: PLACEMENTS,
    ENTRY_POINTS: entryPoints(),
    AUTO_EDIT_BRIEF: autoEditBrief(),
    NATURAL_EDIT_PHRASES: naturalEditPhrases(),
    NATURAL_EDIT_PATTERN: naturalEditPattern(),
    state: state,
    init: init,
    prepare: prepare,
    marker: marker,
    isAutoEdit: isAutoEdit,
    isNaturalEdit: isNaturalEdit,
    isConfirmation: isConfirmation,
    isDetailed: isDetailed,
    isConcrete: isConcrete,
    autoEdit: autoEdit,
    classify: classify,
    startPhoto: startPhoto,
    normalizePlacement: normalizePlacement,
    setPlacement: setPlacement,
    selectSticker: selectSticker,
    refreshStickers: refreshStickers,
    uploadStickers: uploadStickers,
    toggleStickerPicker: toggleStickerPicker,
    openStickerPicker: toggleStickerPicker,
    closeStickerPicker: closeStickerPicker,
    renderPicker: renderPicker,
    buildFormData: buildFormData,
    resultCardHtml: resultCardHtml,
    start: start,
    poll: poll,
    download: download,
    regenerate: regenerate,
    reset: reset
  };

  win().VMChatEdit = API;
  // Backwards-compatible no-op for any old inline hook that still calls in.
  win().VMEditing = {
    launch: function () { if (typeof win().openStudio === "function") win().openStudio(); },
    hide: function () {},
    reset: reset,
    status: function () {},
    onShow: function () {}
  };

  if (typeof doc() !== "undefined") {
    if (doc().readyState === "loading") {
      doc().addEventListener("DOMContentLoaded", init);
    } else {
      init();
    }
  }
}());
