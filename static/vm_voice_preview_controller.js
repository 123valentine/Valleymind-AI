/* Settings -> Voice preview controller.
 *
 * ONE controller owns preview state for every card/slot:
 *   activePreviewKey  - "catalog:<voice>" or "persona:<personaKey>"
 *   status            - idle | loading | playing | error
 *   activeAbortController - aborts the in-flight /api/tts fetch
 *   one shared <audio> element - reused so gesture unlocking persists on
 *                                Android WebView / mobile Safari
 *
 * The click handler calls preview() synchronously: the shared audio element is
 * primed (and any suspended AudioContext resumed) BEFORE the async fetch starts.
 */
(function (root) {
  "use strict";

  var TIMEOUT_MS = 15000;
  // Tiny silent WAV used only to prime/unlock the shared element inside the
  // user gesture. It is never shown as a preview result.
  var PRIME_SRC = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=";
  var DEFAULT_TEXT = "Hey, it's good to see you again. This is a quick preview of how I sound.";

  var audio = null;
  var state = {
    activePreviewKey: null,
    status: "idle",
    activeAbortController: null,
    slot: null,
    objectUrl: null,
    timer: null,
    currentSrc: ""
  };

  function doc() { return root.document; }
  function getEl(id) {
    try { return doc() && doc().getElementById(id); } catch (e) { return null; }
  }

  function engineLabel(engine) {
    if (engine === "piper_local") return "local Piper";
    if (engine === "edge_tts_free") return "free Edge voice";
    if (engine === "qwen_tts") return "ValleyMind voice";
    if (engine === "browser") return "device speech";
    return engine || "voice";
  }

  function setStatus(slot, text) {
    var el = getEl(slot && slot.statusId);
    if (!el) return;
    try { el.innerHTML = ""; el.textContent = String(text || ""); }
    catch (e) { el.textContent = String(text || ""); }
  }
  function setSaveHtml(slot, html) {
    var el = getEl(slot && slot.saveId);
    if (el) el.innerHTML = html || "";
  }
  function setButton(slot, label) {
    var btn = getEl(slot && slot.buttonId);
    if (btn) {
      try { btn.textContent = label; } catch (e) {}
      try { btn.disabled = false; } catch (e) {}
    }
  }
  function setTabStatus(text) {
    var el = getEl("vmVoiceTabStatus");
    if (el) el.textContent = String(text || "");
  }
  function setOrb(voiceId, orbState) {
    try {
      if (typeof root._vmApplyOrbVoice === "function") {
        root._vmApplyOrbVoice(voiceId, { state: orbState });
      }
    } catch (e) {}
  }
  function revokeObjectUrl() {
    if (!state.objectUrl) return;
    try {
      if (root.URL && typeof root.URL.revokeObjectURL === "function") {
        root.URL.revokeObjectURL(state.objectUrl);
      }
    } catch (e) {}
    state.objectUrl = null;
  }

  function onEnded() {
    if (state.activePreviewKey) stopActive();
  }
  function onError() {
    if (state.activePreviewKey && state.slot) {
      fail(state.slot, "Preview error: audio could not be played");
    }
  }
  function onPlaying() {
    // play()'s resolved promise is authoritative; the event is only a safety
    // net for engines that emit "playing" slightly before the promise settles.
    if (state.activePreviewKey && state.status === "loading" && audio &&
        state.currentSrc && audio.src === state.currentSrc) {
      state.status = "playing";
      setButton(state.slot, "Stop");
    }
  }

  function ensureAudio() {
    if (audio) return audio;
    try {
      audio = doc().createElement("audio");
      audio.style = audio.style || {};
      audio.style.display = "none";
      audio.preload = "auto";
      try { audio.setAttribute("playsinline", ""); } catch (e) {}
      (doc().body || doc().documentElement).appendChild(audio);
      if (typeof audio.addEventListener === "function") {
        audio.addEventListener("ended", onEnded);
        audio.addEventListener("error", onError);
        audio.addEventListener("playing", onPlaying);
      } else if ("onended" in audio) {
        audio.onended = onEnded;
        audio.onerror = onError;
        audio.onplay = onPlaying;
      }
    } catch (e) {
      audio = null;
    }
    return audio;
  }

  function resumeAudioContexts() {
    var names = ["vmAudioContext", "_vmAudioContext", "vmAudioCtx", "_vmAudioCtx",
                 "audioContext", "_audioContext"];
    for (var i = 0; i < names.length; i++) {
      try {
        var ctx = root[names[i]];
        if (ctx && typeof ctx.resume === "function" && ctx.state === "suspended") {
          var p = ctx.resume();
          if (p && typeof p.catch === "function") p.catch(function () {});
        }
      } catch (e) {}
    }
  }

  // Synchronous: called inside the Preview click handler before any await.
  function primeAudio() {
    try {
      var el = ensureAudio();
      if (el && !el.__vmVoicePrimed) {
        el.__vmVoicePrimed = true;
        el.src = PRIME_SRC;
        try {
          var p = el.play();
          if (p && typeof p.catch === "function") p.catch(function () {});
        } catch (e) {}
      }
    } catch (e) {}
    try { resumeAudioContexts(); } catch (e) {}
  }

  function clearTimer() {
    if (state.timer) {
      try { (root.clearTimeout || clearTimeout)(state.timer); } catch (e) {}
      state.timer = null;
    }
  }

  // Stop everything. By default the owning card is reset to idle (status text,
  // save buttons and button label all cleared).
  function stopActive(opts) {
    opts = opts || {};
    var slot = state.slot;
    var key = state.activePreviewKey;

    if (key && state.activeAbortController) {
      try { state.activeAbortController.abort(); } catch (e) {}
    }
    clearTimer();
    try { if (audio) { audio.pause(); audio.currentTime = 0; } } catch (e) {}
    revokeObjectUrl();

    if (slot && !opts.preserveStatus) {
      setStatus(slot, "");
      setSaveHtml(slot, "");
      setButton(slot, "Preview");
    }
    if (key && slot && slot.voiceId) setOrb(slot.voiceId, "idle");

    state.activePreviewKey = null;
    state.status = "idle";
    state.activeAbortController = null;
    state.slot = null;
    state.currentSrc = "";
    if (!opts.preserveStatus) setTabStatus("");
    return true;
  }

  // Terminal non-playing state: keep the explanatory message visible but give
  // up ownership so the next tap starts a fresh preview.
  function fail(slot, message) {
    if (state.activePreviewKey !== slot.key) return;
    setStatus(slot, message);
    setSaveHtml(slot, "");
    setButton(slot, "Preview");
    setTabStatus("");
    setOrb(slot.voiceId, "idle");
    clearTimer();
    state.status = "error";
    state.activePreviewKey = null;
    state.activeAbortController = null;
    state.slot = null;
    state.currentSrc = "";
  }

  function handlePlayError(err, slot) {
    var message = (err && err.name === "NotAllowedError")
      ? "Tap Preview again to play audio."
      : "Preview error: could not play audio";
    fail(slot, message);
  }

  async function playUrl(data, slot) {
    var el = ensureAudio();
    if (!el) { fail(slot, "Preview error: audio unavailable"); return; }

    revokeObjectUrl();
    var src = String(data.url || "");
    if (src.indexOf("blob:") === 0) state.objectUrl = src;
    try {
      el.pause();
      el.currentTime = 0;
      el.src = src;
      state.currentSrc = src;
    } catch (e) {
      fail(slot, "Preview error: audio unavailable");
      return;
    }

    var p;
    try { p = el.play(); }
    catch (err) { handlePlayError(err, slot); return; }
    try { if (p && typeof p.then === "function") await p; }
    catch (err) { handlePlayError(err, slot); return; }

    // A newer preview (or Stop) took ownership while play() was pending.
    if (state.activePreviewKey !== slot.key) return;

    state.status = "playing";
    setButton(slot, "Stop");
    var note = (data.fallback_from === "piper_local" && data.engine !== "piper_local")
      ? (slot.label + " unavailable - played " + engineLabel(data.engine) + " instead")
      : ("Playing " + slot.label + " - " + engineLabel(data.engine));
    setStatus(slot, note);
    try {
      setSaveHtml(slot, typeof root._vmPreviewSaveHtml === "function"
        ? root._vmPreviewSaveHtml(slot.voiceId, slot.savePrefix) : "");
    } catch (e) {}
    setTabStatus("Playing " + slot.label + " - " + engineLabel(data.engine));
    setOrb(slot.voiceId, "playing");
  }

  async function fetchAndPlay(slot, ctrl) {
    var res = null;
    var err = null;
    try {
      var headers = { "Content-Type": "application/json" };
      try {
        if (typeof root.authHeaders === "function") {
          headers = root.authHeaders(headers) || headers;
        }
      } catch (e) {}
      var endpoint = typeof root.apiUrl === "function" ? root.apiUrl("/api/tts") : "/api/tts";
      res = await root.fetch(endpoint, {
        method: "POST", credentials: "include", headers: headers,
        body: JSON.stringify({
          text: root.VM_PERSONA_PREVIEW_TEXT || DEFAULT_TEXT,
          persona: slot.persona || "marcus",
          voice: slot.voiceId
        }),
        signal: ctrl.signal
      });
    } catch (e) {
      err = e;
    }

    if (state.activePreviewKey !== slot.key) return; // superseded / stopped
    if (err) {
      if (err && err.name === "AbortError") {
        fail(slot, "Preview timed out. Tap Preview to try again.");
      } else {
        fail(slot, "Preview error: request failed");
      }
      return;
    }
    if (ctrl.signal && ctrl.signal.aborted) {
      fail(slot, "Preview timed out. Tap Preview to try again.");
      return;
    }

    var data = null;
    try { data = await res.json(); } catch (e) {}
    if (state.activePreviewKey !== slot.key) return;
    if (!res.ok || !data || !data.url) {
      var msg = (data && data.message)
        ? data.message
        : (res.status ? "Preview error (HTTP " + res.status + ")" : "Preview error: no audio returned");
      fail(slot, msg);
      return;
    }
    await playUrl(data, slot);
  }

  // Called from the Preview onclick. Returns true when a preview was started,
  // false when the active card was toggled to Stop.
  function preview(slot) {
    if (!slot || !slot.key) return false;
    // 1. Synchronous gesture work FIRST — no await before this point.
    primeAudio();

    // 2. Clicking the active, busy card toggles Stop.
    if (state.activePreviewKey === slot.key &&
        (state.status === "loading" || state.status === "playing")) {
      stopActive();
      return false;
    }

    // 3. Strict single-active rule: cancel and reset the previous slot.
    stopActive();

    state.activePreviewKey = slot.key;
    state.status = "loading";
    state.slot = slot;
    setStatus(slot, "Loading...");
    setSaveHtml(slot, "");
    setButton(slot, "Loading...");
    setTabStatus("Preparing " + slot.label + " preview...");
    setOrb(slot.voiceId, "loading");

    var ctrl = (typeof root.AbortController === "function")
      ? new root.AbortController()
      : { abort: function () {}, signal: { aborted: false } };
    state.activeAbortController = ctrl;
    // AbortController + setTimeout (NOT AbortSignal.timeout) for WebView support.
    state.timer = (root.setTimeout || setTimeout)(function () {
      try { ctrl.abort(); } catch (e) {}
    }, TIMEOUT_MS);

    // Intentionally not awaited: the click handler returns immediately.
    fetchAndPlay(slot, ctrl);
    return true;
  }

  function getState() {
    return {
      activePreviewKey: state.activePreviewKey,
      status: state.status,
      hasAbortController: !!state.activeAbortController
    };
  }

  root.VMVoicePreviewController = {
    preview: preview,
    stopActive: stopActive,
    getState: getState,
    ensureAudio: ensureAudio,
    primeAudio: primeAudio,
    TIMEOUT_MS: TIMEOUT_MS
  };
  // Hook used by closeSettings()/section switching in settings.js.
  root._vmVoicePreviewStop = stopActive;
})(typeof window !== "undefined" ? window : globalThis);
