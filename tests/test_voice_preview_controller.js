// Focused mock-only verification for the centralized Voice preview controller.
// Runs in Node with stubbed DOM/fetch/audio; no browser or backend required.
//   node tests/test_voice_preview_controller.js
const fs = require("fs");
const path = require("path");
const vm = require("vm");

let passed = 0;
let failed = 0;
function t(name, cond) {
  if (cond) { passed++; console.log("PASS: " + name); }
  else { failed++; console.log("FAIL: " + name); }
}
const tick = () => new Promise((r) => setImmediate(r));

const ROOT = path.resolve(__dirname, "..");
const CONTROLLER_SRC = fs.readFileSync(
  path.join(ROOT, "static", "vm_voice_preview_controller.js"), "utf8"
);
const SETTINGS_SRC = fs.readFileSync(
  path.join(ROOT, "static", "settings.js"), "utf8"
);

// --- Browser-ish globals ----------------------------------------------------
global.window = global;
const events = [];
const els = {};
function makeEl(id) {
  return {
    id: id, textContent: "", innerHTML: "", style: {}, disabled: false,
    dataset: {}
  };
}
["vmPvStatus-guy", "vmPvSave-guy", "vmPvBtn-guy",
 "vmPvStatus-aria", "vmPvSave-aria", "vmPvBtn-aria",
 "vmPvStatus-persona-marcus", "vmPvSave-persona-marcus", "vmPvBtn-persona-marcus",
 "vmVoiceTabStatus"].forEach((id) => { els[id] = makeEl(id); });

let audioEl = null;
let playMode = "resolve"; // resolve | not-allowed
function makeAudio() {
  return {
    style: {}, src: "", currentTime: 0, preload: "", events: {},
    setAttribute() {},
    addEventListener(name, fn) { this.events[name] = fn; },
    pause() { events.push("pause"); },
    play() {
      events.push("play:" + String(this.src).slice(0, 24));
      if (playMode === "not-allowed" && String(this.src).indexOf("data:") !== 0) {
        return Promise.reject(Object.assign(new Error("blocked"), { name: "NotAllowedError" }));
      }
      return Promise.resolve();
    }
  };
}
global.document = {
  body: { appendChild() {} },
  documentElement: { appendChild() {} },
  getElementById(id) { return els[id] || null; },
  createElement(tag) {
    if (tag === "audio") { audioEl = makeAudio(); return audioEl; }
    return makeEl(tag);
  }
};
global.apiUrl = (p) => "https://example.com" + p;
global.authHeaders = (h) => h;
global.VM_PERSONA_PREVIEW_TEXT = "Hey, it's good to see you again. This is a quick preview of how I sound.";
const orbStates = [];
global._vmApplyOrbVoice = (voice, opts) => orbStates.push(voice + ":" + opts.state);
global._vmPreviewSaveHtml = (voiceId, prefix) =>
  '<button id="save-' + prefix + '">Save to Marcus</button>';

let fetchCalls = [];
let pending = [];
let fetchMode = "pending";
function setFetch(mode) { fetchMode = mode; fetchCalls = []; pending = []; }
global.fetch = function (url, opts) {
  fetchCalls.push({ url: String(url), opts: opts || {} });
  events.push("fetch");
  if (fetchMode === "pending") {
    return new Promise((resolve, reject) => { pending.push({ resolve, reject }); });
  }
  if (fetchMode === "abort") {
    return Promise.reject(Object.assign(new Error("aborted"), { name: "AbortError" }));
  }
  if (fetchMode === "502") {
    return Promise.resolve({
      ok: false, status: 502,
      json: async () => ({ status: "error", message: "tts failed" })
    });
  }
  return Promise.resolve({
    ok: true, status: 200,
    json: async () => ({ url: "/tts/clip.mp3", engine: "edge_tts_free" })
  });
};

// Load the shipped controller exactly as the browser does (classic script).
vm.runInThisContext(CONTROLLER_SRC, { filename: "vm_voice_preview_controller.js" });
const C = global.VMVoicePreviewController;

function slot(prefix, key, voiceId, label) {
  return {
    key: key, voiceId: voiceId, persona: "marcus", label: label,
    statusId: "vmPvStatus-" + prefix, saveId: "vmPvSave-" + prefix,
    buttonId: "vmPvBtn-" + prefix, savePrefix: "cat_" + prefix
  };
}
const slotA = slot("guy", "catalog:en-US-GuyNeural", "guy", "Guy");
const slotB = slot("aria", "catalog:en-US-AriaNeural", "aria", "Aria");
const slotP = slot("persona-marcus", "persona:marcus", "joe_piper", "Joe (local)");
function resetDom() {
  Object.keys(els).forEach((id) => { els[id].textContent = ""; els[id].innerHTML = ""; });
  events.length = 0;
  playMode = "resolve";
  orbStates.length = 0;
}

async function main() {
  t("controller exposes one shared audio element", typeof C.ensureAudio === "function" &&
    typeof global._vmVoicePreviewStop === "function");
  t("fetch timeout is 15s via AbortController+setTimeout", C.TIMEOUT_MS === 15000 &&
    CONTROLLER_SRC.includes("AbortController") && CONTROLLER_SRC.includes("setTimeout") &&
    !/AbortSignal\.timeout\s*\(/.test(CONTROLLER_SRC));

  // 1. Gesture priming happens synchronously before the fetch begins.
  resetDom(); setFetch("pending");
  C.preview(slotA);
  const primeIdx = events.findIndex((e) => e.indexOf("play:") === 0);
  const fetchIdx = events.indexOf("fetch");
  t("preview primes shared audio BEFORE fetch", primeIdx !== -1 && fetchIdx !== -1 && primeIdx < fetchIdx);
  t("preview starts in loading state", C.getState().status === "loading" &&
    C.getState().activePreviewKey === slotA.key && els["vmPvBtn-guy"].textContent === "Loading...");
  t("one AbortController owns the in-flight preview", C.getState().hasAbortController === true &&
    !!fetchCalls[0].opts.signal);

  // 2. Starting voice B cancels/resets voice A (strict single-active rule).
  C.preview(slotB);
  t("starting B aborts A's fetch", pending.length === 2 && fetchCalls[0].opts.signal.aborted === true &&
    fetchCalls[1].opts.signal.aborted === false);
  t("A reset to idle; B owns the state", els["vmPvStatus-guy"].textContent === "" &&
    els["vmPvSave-guy"].innerHTML === "" && els["vmPvBtn-guy"].textContent === "Preview" &&
    C.getState().activePreviewKey === slotB.key && els["vmPvStatus-aria"].textContent === "Loading...");
  C.stopActive();

  // 3. Stop toggle while loading resets to idle immediately.
  resetDom(); setFetch("pending");
  C.preview(slotA);
  const started = C.preview(slotA);
  t("clicking active card toggles Stop", started === false &&
    C.getState().status === "idle" && C.getState().activePreviewKey === null);
  t("stop clears loading UI", els["vmPvStatus-guy"].textContent === "" &&
    els["vmPvBtn-guy"].textContent === "Preview" && els["vmVoiceTabStatus"].textContent === "");

  // 4. Successful play sets playing status and renders only on owning slot.
  resetDom(); setFetch("ok");
  C.preview(slotA);
  await tick(); await tick();
  t("playing only after play() resolves", C.getState().status === "playing" &&
    els["vmPvBtn-guy"].textContent === "Stop" && els["vmPvStatus-guy"].textContent.startsWith("Playing"));
  t("save buttons scoped to active card", els["vmPvSave-guy"].innerHTML.includes("save-cat_guy") &&
    els["vmPvSave-aria"].innerHTML === "" && els["vmPvStatus-aria"].textContent === "");
  t("tab status synced", els["vmVoiceTabStatus"].textContent.startsWith("Playing"));

  // 5. audio "ended" and "error" reset immediately (never stuck on Playing).
  audioEl.events.ended();
  t("ended resets state and owning card", C.getState().status === "idle" &&
    C.getState().activePreviewKey === null && els["vmPvStatus-guy"].textContent === "" &&
    els["vmPvBtn-guy"].textContent === "Preview");
  resetDom(); setFetch("ok");
  C.preview(slotA); await tick(); await tick();
  audioEl.events.error();
  t("error resets state (shows honest message)", C.getState().activePreviewKey === null &&
    els["vmPvStatus-guy"].textContent.includes("Preview error") &&
    els["vmPvBtn-guy"].textContent === "Preview");

  // 6. play() NotAllowedError shows retry hint, never "Playing...".
  resetDom(); setFetch("ok"); playMode = "not-allowed";
  C.preview(slotA); await tick(); await tick();
  t("NotAllowedError shows tap-again hint", els["vmPvStatus-guy"].textContent ===
    "Tap Preview again to play audio.");
  t("NotAllowedError never claims Playing", !els["vmPvStatus-guy"].textContent.includes("Playing") &&
    C.getState().status !== "playing" && C.getState().activePreviewKey === null);

  // 7. AbortError / HTTP error are reported and clear loading state.
  resetDom(); setFetch("abort");
  C.preview(slotA); await tick(); await tick();
  t("AbortError clears loading state", C.getState().activePreviewKey === null &&
    els["vmPvStatus-guy"].textContent.includes("timed out"));
  resetDom(); setFetch("502");
  C.preview(slotA); await tick(); await tick();
  t("backend error JSON is surfaced", els["vmPvStatus-guy"].textContent === "tts failed" &&
    C.getState().activePreviewKey === null);

  // 8. Persona slot uses its own status/save row, catalog slot stays untouched.
  resetDom(); setFetch("ok");
  C.preview(slotP); await tick(); await tick();
  t("persona preview uses persona slot", els["vmPvStatus-persona-marcus"].textContent.startsWith("Playing") &&
    els["vmPvSave-persona-marcus"].innerHTML.includes("save-cat_persona-marcus") &&
    els["vmPvStatus-guy"].textContent === "" && els["vmPvStatus-aria"].innerHTML === "");
  t("persona controller key is persona:<key>", C.getState().activePreviewKey === "persona:marcus");

  // 9. Closing Settings / leaving Voice tab hooks stop the controller.
  t("closeSettings stops previews", /window\.closeSettings[\s\S]{0,240}_vmVoicePreviewStop/.test(SETTINGS_SRC));
  t("leaving Voice tab stops previews", /function switchSettingsSection[\s\S]{0,260}_vmVoicePreviewStop/.test(SETTINGS_SRC));
  global._vmVoicePreviewStop();
  t("stop hook resets state", C.getState().status === "idle" && C.getState().activePreviewKey === null &&
    els["vmPvStatus-persona-marcus"].textContent === "" && els["vmVoiceTabStatus"].textContent === "");

  C.stopActive();
  console.log("\nVOICE PREVIEW CONTROLLER: " + passed + " passed, " + failed + " failed");
  process.exit(failed ? 1 : 0);
}
main().catch((err) => { console.error(err); process.exit(1); });
