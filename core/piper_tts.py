"""Piper TTS — the primary FREE engine for every persona (Render + local).

Models are never committed to git. On Render they are fetched lazily to the
ephemeral /tmp/piper directory: first from Cloudflare R2
(assets/piper-models/<file>), then (for the official rhasspy voices) from the
pinned v1.0.0 Hugging Face source. Local dev keeps using PIPER_MODEL_DIR / the
already-downloaded stage directory.

Safety properties:

* Explicit allowlist — only the three supported voice ids map to model files.
  A client can never name a path, a URL, or an arbitrary model.
* Lazy loading — no model loads at import or at app startup.
* One model resident — a single slot with gc.collect() on eviction, so a 512 MB
  Render instance never holds two ~64 MB models at once.
* Free-only — Piper failures report honestly and fall back to edge-tts in
  core/tts.py; no paid provider is ever called from this module.
"""
from __future__ import annotations

import gc
import os
import tempfile
import threading
import time
from pathlib import Path

from core.config import PROJECT_ROOT
from core.tts import (
    TTS_FOLDER, _atomic_write_bytes, _cache_to_r2, _clean_text, _is_valid_wav,
    _r2_tts_key, _serve_url, _tts_cache_name,
)


# ── Allowlist ──────────────────────────────────────────────────────────────
# Voice id (what settings store) -> model basename on disk. Only these are
# supported for now; a client can never name a path, a URL, or an arbitrary
# model. All three models are already downloaded locally:
#   joe_piper      -> en_US-joe-medium      (male)
#   kristin_piper  -> en_US-kristin-medium  (female)
#   ljspeech_piper -> en_US-ljspeech-medium (female)
# Model files are NEVER bundled in the repo. Local dev uses PIPER_MODEL_DIR /
# memory_data/piper / the staged opencode temp dir. Render has ephemeral disk,
# so with no local model it uses /tmp/piper and fetches on demand (R2 first).
PIPER_VOICES: dict[str, str] = {
    "joe_piper":      "en_US-joe-medium",
    "kristin_piper":  "en_US-kristin-medium",
    "ljspeech_piper": "en_US-ljspeech-medium",
}


def _runtime_model_dir() -> Path:
    configured = os.getenv("PIPER_MODEL_DIR")
    if configured:
        return Path(configured)
    return Path(tempfile.gettempdir()) / "piper"


def _resolve_piper_model_dir() -> Path:
    env_dir = os.getenv("PIPER_MODEL_DIR")
    if env_dir:
        return Path(env_dir)
    default_dir = PROJECT_ROOT / "memory_data" / "piper"
    if any(default_dir.glob("en_US-*-medium.onnx")):
        return default_dir
    stage_dir = Path(os.getenv("LOCALAPPDATA", "") or "") / "Temp" / "opencode" / "piper_stage1"
    if not stage_dir.exists():
        stage_dir = Path("/tmp/opencode/piper_stage1")
    if any(stage_dir.glob("en_US-*-medium.onnx")):
        return stage_dir
    return _runtime_model_dir()


PIPER_MODEL_DIR = _resolve_piper_model_dir()

# R2 object prefix for the uploaded .onnx + .onnx.json files.
PIPER_MODEL_PREFIX = os.getenv("PIPER_MODEL_PREFIX", "assets/piper-models").strip("/")
# Optional official fallback for all three voices, pinned to the v1.0.0 tag.
PIPER_OFFICIAL_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US"
PIPER_OFFICIAL_PATHS = {
    "joe_piper": "joe/medium",
    "kristin_piper": "kristin/medium",
    "ljspeech_piper": "ljspeech/medium",
}
PIPER_ALLOW_OFFICIAL_DOWNLOAD = os.getenv("PIPER_ALLOW_OFFICIAL_DOWNLOAD", "1").strip().lower() in {
    "1", "true", "yes", "on",
}
PIPER_MODEL_TIMEOUT = int(os.getenv("PIPER_MODEL_DOWNLOAD_TIMEOUT", "120"))

PIPER_ENGINE = "piper_local"
PIPER_MAX_CHARS = int(os.getenv("PIPER_MAX_CHARS", "1200"))
# Piper medium models run comfortably on CPU; synthesis is near-realtime locally
# (measured ~0.4-0.5 RTF on Windows). Cap the wait so a pathological input can
# never wedge a request thread.
PIPER_SYNTH_TIMEOUT = int(os.getenv("PIPER_SYNTH_TIMEOUT", "60"))


def voice_available() -> bool:
    """True when the ``piper`` package can run in this process. Never raises."""
    try:
        import piper  # noqa: F401
        return True
    except Exception:
        return False


def is_piper_voice(voice_id: str) -> bool:
    """Whether *voice_id* is one of the supported local Piper voices."""
    return str(voice_id or "").strip().lower() in PIPER_VOICES


def _model_paths(voice_id: str) -> tuple[Path, Path] | None:
    base = PIPER_VOICES.get(str(voice_id or "").strip().lower())
    if not base:
        return None
    model = PIPER_MODEL_DIR / f"{base}.onnx"
    config = PIPER_MODEL_DIR / f"{base}.onnx.json"
    return model, config


def model_files_present(voice_id: str) -> bool:
    """Whether both the .onnx and its .onnx.json exist on disk (no download)."""
    paths = _model_paths(voice_id)
    if not paths:
        return False
    model, config = paths
    return model.exists() and model.stat().st_size > 0 and config.exists()


def _stream_to_file(path: Path, chunks) -> None:
    """Write streamed bytes atomically, a chunk at a time (bounded RAM)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    try:
        with tmp.open("wb") as fh:
            for chunk in chunks:
                if chunk:
                    fh.write(chunk)
        tmp.replace(path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass


def ensure_model_files(voice_id: str) -> bool:
    """Ensure the .onnx + .onnx.json exist locally; fetch lazily if missing.

    Order: local disk -> R2 assets/piper-models/<file> -> pinned official
    rhasspy/piper-voices v1.0.0 source (all three voices). Both downloads are
    streamed in 1 MB chunks so Render's 512 MB RAM stays flat.
    """
    paths = _model_paths(voice_id)
    if not paths:
        return False
    model, config = paths
    if model_files_present(voice_id):
        return True

    try:
        from core import r2_storage
        if r2_storage.available():
            for path in (model, config):
                if path.exists() and path.stat().st_size > 0:
                    continue
                key = f"{PIPER_MODEL_PREFIX}/{path.name}"
                if not r2_storage.object_exists(key):
                    print(f"[PIPER] R2 model object missing: {key}")
                    continue
                body = r2_storage.client().get_object(
                    Bucket=r2_storage.bucket(), Key=key)["Body"]
                _stream_to_file(path, iter(lambda: body.read(1 << 20), b""))
                print(f"[PIPER] fetched {path.name} from R2 ({path.stat().st_size} bytes)")
    except Exception as exc:
        print(f"[PIPER] R2 model fetch failed for {voice_id}: {exc}")

    if model_files_present(voice_id):
        return True

    official_rel = PIPER_OFFICIAL_PATHS.get(voice_id)
    if not official_rel:
        print(f"[PIPER] {voice_id} has no official v1.0.0 source; "
              f"upload it to {PIPER_MODEL_PREFIX}/")
        return False
    if not PIPER_ALLOW_OFFICIAL_DOWNLOAD:
        print(f"[PIPER] official fallback disabled for {voice_id} "
              "(PIPER_ALLOW_OFFICIAL_DOWNLOAD=0)")
        return False

    try:
        import requests
        for path in (model, config):
            if path.exists() and path.stat().st_size > 0:
                continue
            url = f"{PIPER_OFFICIAL_BASE}/{official_rel}/{path.name}"
            with requests.get(url, stream=True, timeout=PIPER_MODEL_TIMEOUT) as resp:
                resp.raise_for_status()
                _stream_to_file(path, resp.iter_content(chunk_size=1 << 20))
            print(f"[PIPER] fetched {path.name} from official piper-voices "
                  f"v1.0.0 ({path.stat().st_size} bytes)")
    except Exception as exc:
        print(f"[PIPER] official model download failed for {voice_id}: {exc}")
    return model_files_present(voice_id)


# ── Single-slot, lazily-loaded model cache ─────────────────────────────────
class _Slot:
    """Holds at most one loaded PiperVoice and serialises load/synth/evict.

    Only one model is ever resident. A synthesis registers an in-flight use so
    the model cannot be evicted mid-synthesis; a request for a *different* voice
    waits (briefly, bounded) for the active synthesis to finish before swapping,
    rather than failing outright.
    """

    def __init__(self):
        self._voice_id: str | None = None
        self._voice = None
        self._lock = threading.RLock()
        # Signalled whenever _active drops to 0 (a synth finished / model freed).
        self._idle = threading.Condition(self._lock)
        self._active = 0  # number of in-flight syntheses on the current model
        # onnxruntime inference on one PiperVoice is serialised: concurrent
        # synthesize() calls on the SAME instance thrash the session and balloon
        # memory. One synthesis at a time per loaded model — matching how the
        # Round Table actually plays (sequentially) — keeps memory flat.
        self._synth_lock = threading.Lock()

    def _load_locked(self, voice_id: str):
        """Load (or return cached) the model. Caller holds _lock."""
        if self._voice_id == voice_id and self._voice is not None:
            return self._voice
        import piper
        paths = _model_paths(voice_id)
        if not paths:
            raise ValueError(f"unsupported piper voice: {voice_id}")
        model, config = paths
        if not (model.exists() and model.stat().st_size > 0 and config.exists()):
            raise FileNotFoundError(f"piper model missing for {voice_id}")
        # Free the previous model BEFORE loading a different one. Render's free
        # tier has 512 MB; two resident medium voices can push it into OOM.
        if self._voice is not None and self._voice_id != voice_id:
            print(f"[PIPER] evicting {self._voice_id} before loading {voice_id}")
            self._voice = None
            self._voice_id = None
            gc.collect()
        voice = piper.PiperVoice.load(str(model), str(config))
        self._voice = voice
        self._voice_id = voice_id
        return voice

    def acquire(self, voice_id: str, wait: float | None = None):
        """Return a loaded voice and register an in-flight use of it.

        If a *different* voice is currently loaded and in use, wait up to *wait*
        seconds for it to go idle, then swap. Raises on unsupported/missing
        model, or TimeoutError if the current model never frees in time.
        """
        deadline = None if wait is None else (time.monotonic() + wait)
        with self._lock:
            while True:
                if self._voice_id == voice_id or self._voice is None or self._active == 0:
                    voice = self._load_locked(voice_id)
                    self._active += 1
                    return voice
                # A different model is resident AND in use — wait for idle.
                now = time.monotonic()
                if deadline is not None and now >= deadline:
                    raise TimeoutError("piper model busy")
                timeout = None if deadline is None else max(0.0, deadline - now)
                self._idle.wait(timeout=timeout)

    def release(self):
        with self._lock:
            if self._active > 0:
                self._active -= 1
            if self._active == 0:
                self._idle.notify_all()

    def loaded_voice_id(self) -> str | None:
        with self._lock:
            return self._voice_id

    def unload(self):
        """Drop the cached model (used by tests / explicit teardown)."""
        with self._lock:
            self._voice = None
            self._voice_id = None
            self._active = 0
            self._idle.notify_all()


_SLOT = _Slot()


def _cache_name(voice_id: str, text: str) -> str:
    # Shared namespace with core/tts._cached_clip so an R2 hit is engine-agnostic.
    return _tts_cache_name(voice_id, text, "wav")


def _synth_to_bytes(voice_id: str, text: str) -> bytes | None:
    """Synthesise *text* with the allowlisted Piper model, returning WAV bytes.

    Returns None on any failure (missing model, load error, synth error) — never
    raises, so the caller can fall back cleanly.
    """
    if not is_piper_voice(voice_id):
        return None
    if not voice_available():
        return None
    if not ensure_model_files(voice_id):
        return None
    try:
        import io
        import wave
        # Wait (bounded) for a different resident model to go idle, then swap.
        voice = _SLOT.acquire(voice_id, wait=float(PIPER_SYNTH_TIMEOUT))
    except Exception as exc:
        print(f"[PIPER] load failed for {voice_id}: {exc}")
        return None
    try:
        import piper
        buf = io.BytesIO()
        chunks = []
        sample_rate = None
        # Serialise inference on the loaded model (see _Slot._synth_lock).
        with _SLOT._synth_lock:
            for chunk in voice.synthesize(text, piper.SynthesisConfig()):
                if sample_rate is None:
                    sample_rate = chunk.sample_rate
                chunks.append(chunk.audio_int16_bytes)
        if sample_rate is None or not chunks:
            return None
        pcm = b"".join(chunks)
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm)
        return buf.getvalue()
    except Exception as exc:
        print(f"[PIPER] synthesis failed for {voice_id}: {exc}")
        return None
    finally:
        _SLOT.release()


def synthesize_piper(text: str, voice_id: str) -> dict:
    """Speak *text* with the local Piper *voice_id*.

    Returns a dict the frontend plays, matching the shape used elsewhere:
      success -> {enabled, engine:'piper_local', url, voice, cached, characters}
      failure -> {enabled:False, engine:'none', reason, voice}

    Never raises and never touches a paid provider.
    """
    vid = str(voice_id or "").strip().lower()
    if not is_piper_voice(vid):
        return {"enabled": False, "engine": "none", "reason": "unsupported voice", "voice": vid}
    text = _clean_text(text)
    if not text:
        return {"enabled": False, "engine": "none", "reason": "empty text", "voice": vid}
    if not voice_available():
        return {"enabled": False, "engine": "none", "reason": "piper not installed", "voice": vid}
    if not ensure_model_files(vid):
        return {"enabled": False, "engine": "none", "reason": "model not available", "voice": vid}

    text = text[:PIPER_MAX_CHARS]
    name = _cache_name(vid, text)
    local_path = TTS_FOLDER / name
    if local_path.exists() and local_path.stat().st_size > 0:
        _cache_to_r2(name, local_path, "audio/wav")
        return {"enabled": True, "engine": PIPER_ENGINE, "url": _serve_url(name),
                "voice": vid, "cached": True, "characters": 0}
    try:
        from core import r2_storage
        if r2_storage.available() and r2_storage.object_exists(_r2_tts_key(name)):
            return {"enabled": True, "engine": PIPER_ENGINE, "url": _serve_url(name),
                    "voice": vid, "cached": True, "characters": 0}
    except Exception as exc:
        print(f"[PIPER] R2 clip lookup skipped for {name}: {exc}")

    audio = _synth_to_bytes(vid, text)
    if not audio or not _is_valid_wav(audio):
        return {"enabled": False, "engine": "none", "reason": "piper synthesis failed", "voice": vid}
    try:
        _atomic_write_bytes(local_path, audio)
    except Exception as exc:
        print(f"[PIPER] cache write failed: {exc}")
        return {"enabled": False, "engine": "none", "reason": "cache write failed", "voice": vid}
    _cache_to_r2(name, local_path, "audio/wav")
    return {"enabled": True, "engine": PIPER_ENGINE, "url": _serve_url(name),
            "voice": vid, "cached": False, "characters": len(text)}
