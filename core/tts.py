import asyncio
import hashlib
import os
import re
import time
from pathlib import Path

from core.config import PROJECT_ROOT
from core import r2_storage
from core.cost_control import provider_blocked, record_error, record_success


TTS_FOLDER = PROJECT_ROOT / "memory_data" / "tts"


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write *data* to *path* atomically (temp file + os.replace)."""
    import tempfile
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _is_valid_mp3(data: bytes) -> bool:
    """Minimal MP3 sanity check: an ID3 tag or an MPEG audio frame sync.

    edge-tts can fail/rate-limit and still leave a zero-byte or HTML file; never
    cache or return such bytes as audio.
    """
    if not data or len(data) < 4:
        return False
    if data[:3] == b"ID3":
        return len(data) >= 11
    # 11 sync bits; version bits 01 are reserved and never valid MPEG audio.
    return data[0] == 0xFF and (data[1] & 0xE0) == 0xE0 and (data[1] & 0x18) != 0x08


def _is_valid_wav(data: bytes) -> bool:
    """Minimal RIFF/WAVE header check for Piper/Qwen output."""
    return bool(data) and len(data) >= 44 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def _safe_filename() -> str:
    return f"marcus_{int(time.time() * 1000)}.mp3"


def _clean_text(text: str) -> str:
    text = re.sub(r"`{1,3}.*?`{1,3}", " ", text, flags=re.DOTALL)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


DEFAULT_VOICE = "en-US-GuyNeural"


async def _edge_to_file(text: str, output_path: Path, voice: str = DEFAULT_VOICE):
    import edge_tts

    communicate = edge_tts.Communicate(text, voice or DEFAULT_VOICE)
    await communicate.save(str(output_path))


def speak_marcus(text: str, voice: str = DEFAULT_VOICE) -> dict:
    """
    Optional Marcus-only local TTS.

    Generate Marcus speech through the existing local TTS hook.

    Edge TTS is preferred because it produces a browser-playable audio file.
    If it is unavailable or fails, the frontend can fall back to Chrome/browser
    speech synthesis using the returned reason.
    """
    text = _clean_text(text)
    if not text:
        return {"enabled": False, "spoken": False, "reason": "empty text"}

    try:
        TTS_FOLDER.mkdir(parents=True, exist_ok=True)
        filename = _safe_filename()
        output_path = TTS_FOLDER / filename
        asyncio.run(asyncio.wait_for(_edge_to_file(text[:1600], output_path, voice), timeout=15))
        if output_path.exists() and output_path.stat().st_size > 0:
            print(f"[TTS] Edge TTS generated: {filename}")
            return {
                "enabled": True,
                "spoken": False,
                "engine": "edge_tts",
                "url": f"/tts/{filename}",
            }
        raise RuntimeError("Edge TTS did not create an audio file")
    except Exception as exc:
        print(f"[WARNING] Edge TTS failed, browser speech fallback required: {exc}")

    try:
        import pyttsx3

        engine = pyttsx3.init()
        engine.say(text)
        engine.runAndWait()
        print("[TTS] pyttsx3 spoke locally")
        return {"enabled": True, "spoken": True, "engine": "pyttsx3"}
    except ImportError:
        return {
            "enabled": True,
            "spoken": False,
            "engine": "browser",
            "reason": "edge_tts failed and pyttsx3 is not installed",
        }
    except Exception as exc:
        print(f"[WARNING] Marcus local TTS failed, browser speech fallback required: {exc}")
        return {"enabled": True, "spoken": False, "engine": "browser", "reason": str(exc)}


# ── Persona TTS via Qwen (qwen3-tts-flash) ─────────────────────────────────
# Consistent, server-generated voices so a persona sounds identical on every
# device. Browser speechSynthesis picks the device's default voice, which is why
# Marcus sounded female on mobile and male on desktop. Audio is cached in R2 by a
# hash of model+voice+text, so the same line is never synthesised — or paid for —
# twice. Spend is both gated and recorded against the shared studio budget cap.

PERSONA_VOICES = {
    "marcus":   os.getenv("TTS_VOICE_MARCUS", "joe_piper"),
    "elena":    os.getenv("TTS_VOICE_ELENA", "ljspeech_piper"),
    "angelina": os.getenv("TTS_VOICE_ANGELINA", "kristin_piper"),
}
QWEN_TTS_MODEL = os.getenv("QWEN_TTS_MODEL", "qwen3-tts-flash")
_DASHSCOPE_BASE = os.getenv("DASHSCOPE_BASE", "https://dashscope-intl.aliyuncs.com").rstrip("/")
QWEN_TTS_URL = f"{_DASHSCOPE_BASE}/api/v1/services/aigc/multimodal-generation/generation"
# qwen3-tts-flash returns 24kHz WAV (verified against the API: RIFF, audio/x-wav).
_TTS_EXT = "wav"
_TTS_CT = "audio/wav"
# Paid Qwen is OFF by default. It is reached only when a user explicitly selects
# a legacy Qwen voice AND TTS_QWEN_OPT_IN=1 AND the Alibaba key/R2 are available.
# Every other path is free: R2 clip cache -> Piper -> edge-tts -> device speech.
TTS_PRICE_PER_CHAR = float(os.getenv("QWEN_TTS_PRICE_PER_CHAR", "0.00002759"))
TTS_MAX_CHARS = int(os.getenv("QWEN_TTS_MAX_CHARS", "1200"))
_R2_TTS_PREFIX = "assets/tts"
QWEN_OPT_IN_ENV = "TTS_QWEN_OPT_IN"
QWEN_LEGACY_VOICES = frozenset({"elias", "ethan", "katerina", "chelsie"})
EDGE_VOICE_BY_ID = {
    "guy": "en-US-GuyNeural",
    "aria": "en-US-AriaNeural",
    "jenny": "en-US-JennyNeural",
    "christopher": "en-US-ChristopherNeural",
}
EDGE_VOICE_IDS = frozenset(EDGE_VOICE_BY_ID)
EDGE_NAME_TO_ID = {name.lower(): vid for vid, name in EDGE_VOICE_BY_ID.items()}
# One cache namespace for every free engine: <hash>.wav (Piper) / <hash>.mp3
# (edge-tts). This is what makes an R2 cache hit engine-independent and free.
_CACHE_SALT = "vm-free-tts-v1"


def voice_for_persona(persona: str) -> str:
    return PERSONA_VOICES.get((persona or "").strip().lower(), PERSONA_VOICES["marcus"])


def is_edge_voice(voice_id: str) -> bool:
    """True for a catalog Edge id OR its full en-US-...Neural name."""
    v = str(voice_id or "").strip().lower()
    return v in EDGE_VOICE_BY_ID or v in EDGE_NAME_TO_ID


def edge_voice_id(voice_id: str) -> str:
    """Canonical catalog id ('guy', 'aria', ...) for an Edge id or full name."""
    v = str(voice_id or "").strip().lower()
    if v in EDGE_VOICE_BY_ID:
        return v
    return EDGE_NAME_TO_ID.get(v, "")


def normalize_voice_id(voice_id: str) -> str:
    """Return a supported free voice id, or '' for stale/paid/unknown ids.

    Used by the server when reading saved persona_voices and when validating a
    single-voice preview. A client can never name a path, URL, or model file.
    """
    from core import piper_tts
    v = str(voice_id or "").strip().lower()
    if piper_tts.is_piper_voice(v) or v in EDGE_VOICE_BY_ID:
        return v
    return edge_voice_id(v)


def qwen_opt_in_enabled() -> bool:
    """Default OFF — no Alibaba call can happen until this is explicitly set."""
    return os.getenv(QWEN_OPT_IN_ENV, "0").strip().lower() in {"1", "true", "yes", "on"}


def qwen_tts_available() -> bool:
    """Opt-in paid path. Requires flag + Alibaba key + R2 + central cost switch."""
    from core.config import get_config
    if not qwen_opt_in_enabled():
        return False
    if provider_blocked("alibaba"):
        return False
    return bool(get_config().alibaba_api_key) and r2_storage.available()


def _cache_name(voice: str, text: str) -> str:
    """Legacy Qwen-only cache name (kept for previously paid cached clips)."""
    h = hashlib.sha256(f"{QWEN_TTS_MODEL}|{voice}|{text}".encode("utf-8")).hexdigest()
    return f"{h}.{_TTS_EXT}"


def _tts_cache_name(voice: str, text: str, ext: str) -> str:
    h = hashlib.sha256(f"{_CACHE_SALT}|{voice}|{text}".encode("utf-8")).hexdigest()
    return f"{h}.{ext.lstrip('.')}"


def _r2_tts_key(name: str) -> str:
    return f"{_R2_TTS_PREFIX}/{name}"


def _cached_clip(voice: str, text: str) -> dict | None:
    """Return a free cached clip for this voice+text from local disk or R2."""
    for ext, engine in (("wav", "piper_local"), ("mp3", FREE_ENGINE)):
        name = _tts_cache_name(voice, text, ext)
        path = TTS_FOLDER / name
        if path.exists() and path.stat().st_size > 0:
            return {"enabled": True, "engine": engine, "url": _serve_url(name),
                    "voice": voice, "cached": True, "characters": 0}
        try:
            if r2_storage.available() and r2_storage.object_exists(_r2_tts_key(name)):
                return {"enabled": True, "engine": engine, "url": _serve_url(name),
                        "voice": voice, "cached": True, "characters": 0}
        except Exception as exc:
            print(f"[TTS] R2 cache lookup skipped for {name}: {exc}")
    return None


def _cache_to_r2(name: str, local_path: Path, content_type: str) -> bool:
    """Best-effort R2 mirror of a free clip. Never fails the synthesis."""
    try:
        if not r2_storage.available():
            return False
        key = _r2_tts_key(name)
        if r2_storage.object_exists(key):
            return True
        r2_storage.upload_bytes(key, local_path.read_bytes(), content_type)
        return True
    except Exception as exc:
        print(f"[TTS] R2 cache upload skipped for {name}: {exc}")
        return False


def _serve_url(name: str) -> str:
    return f"/tts/{name}"


def _browser_fallback(reason: str, voice: str = "") -> dict:
    return {"enabled": True, "engine": "browser", "url": "", "reason": reason, "voice": voice}


def synthesize_persona(text: str, persona: str = "marcus", voice_override: str = "") -> dict:
    """Speak *text* in *persona*'s voice — free-first, zero Alibaba by default.

    Priority (no paid call unless explicitly opted in):
      1. R2/local assets/tts clip cache  -> return immediately, zero synthesis
      2. Piper (model fetched lazily from R2 / official source when missing)
      3. edge-tts (free, zero-RAM neural backup for each persona)
      4. browser speechSynthesis (last resort)
    Paid Qwen is reachable ONLY for an explicitly selected legacy Qwen voice
    with TTS_QWEN_OPT_IN=1, a valid Alibaba key, and R2 available.
    """
    key = (persona or "").strip().lower() or "marcus"
    voice = str(voice_override or "").strip().lower() or voice_for_persona(key)
    text = _clean_text(text)
    if not text:
        return {"enabled": False, "engine": "none", "reason": "empty text", "voice": voice}

    # ── 1. Free cache hit: local disk OR R2, no synthesis and no cost ─────
    cached = _cached_clip(voice, text)
    if cached:
        return cached

    from core import piper_tts

    # ── 2. Piper, then free edge fallback ────────────────────────────────
    if piper_tts.is_piper_voice(voice):
        result = piper_tts.synthesize_piper(text, voice)
        result["voice"] = voice
        if result.get("enabled"):
            return result
        print(f"[VM TTS] engine=piper_local persona={key} voice={voice} "
              f"status=unavailable err={result.get('reason', 'unknown')} "
              f"(PIPER_MODEL_DIR={piper_tts.PIPER_MODEL_DIR}) -> free edge fallback")
        free = synthesize_free(text, key, voice=free_voice_for_profile(key))
        if free.get("enabled"):
            free["fallback_from"] = "piper_local"
            free["voice"] = voice
            return free
        return _browser_fallback("piper and edge tts unavailable", voice)

    # ── 3. Explicit free Edge voice assignment (exact picked id) ────────
    if voice in EDGE_VOICE_BY_ID:
        exact_name = EDGE_VOICE_BY_ID[voice]
        free = synthesize_free(text, key, voice=exact_name)
        if free.get("enabled"):
            free["voice"] = voice
            free["edge_voice"] = exact_name
            return free
        return _browser_fallback("edge tts unavailable", voice)

    # ── 4. Paid path: opt-in flag + explicit legacy voice + key + R2 ─────
    if voice in QWEN_LEGACY_VOICES and qwen_tts_available():
        paid_text = text[:TTS_MAX_CHARS]
        name = _cache_name(voice, paid_text)
        r2_key = _r2_tts_key(name)
        local_path = TTS_FOLDER / name
        if local_path.exists() and local_path.stat().st_size > 0:
            return {"enabled": True, "engine": "qwen_tts", "url": _serve_url(name),
                    "voice": voice, "cached": True, "characters": 0, "cost": 0.0}
        try:
            if r2_storage.object_exists(r2_key):
                return {"enabled": True, "engine": "qwen_tts", "url": _serve_url(name),
                        "voice": voice, "cached": True, "characters": 0, "cost": 0.0}
        except Exception:
            pass
        chars = len(paid_text)
        cost = round(chars * TTS_PRICE_PER_CHAR, 6)
        try:
            import core.studio_jobs as sj
            if sj.remaining_budget() < cost:
                return _browser_fallback("tts budget cap reached", voice)
        except Exception as exc:
            print(f"[TTS] budget check skipped: {exc}")
        audio = _qwen_synth(paid_text, voice)
        if not audio:
            return _browser_fallback("qwen tts failed", voice)
        try:
            TTS_FOLDER.mkdir(parents=True, exist_ok=True)
            local_path.write_bytes(audio)
        except Exception as exc:
            print(f"[TTS] local cache write failed: {exc}")
        try:
            r2_storage.upload_bytes(r2_key, audio, _TTS_CT)
        except Exception as exc:
            print(f"[TTS] R2 cache upload failed: {exc}")
        try:
            import core.studio_jobs as sj
            sj.add_spend(cost)
        except Exception as exc:
            print(f"[TTS] spend record skipped: {exc}")
        return {"enabled": True, "engine": "qwen_tts", "url": _serve_url(name),
                "voice": voice, "cached": False, "characters": chars, "cost": cost}

    # ── 5. Stale paid id (no opt-in) / unknown id -> persona free voice ───
    free = synthesize_free(text, key, voice=free_voice_for_profile(key))
    if free.get("enabled"):
        return free
    return _browser_fallback("free tts unavailable", voice)


def _qwen_synth(text: str, voice: str):
    """Call qwen3-tts-flash and return the audio bytes (WAV), or None on failure."""
    import requests
    from core.config import get_config
    if provider_blocked("alibaba"):
        return None
    headers = {"Authorization": f"Bearer {get_config().alibaba_api_key}",
               "Content-Type": "application/json"}
    body = {"model": QWEN_TTS_MODEL, "input": {"text": text, "voice": voice}}
    try:
        r = requests.post(QWEN_TTS_URL, headers=headers, json=body, timeout=60)
        j = r.json()
    except Exception as exc:
        record_error("alibaba", exc=exc)
        print(f"[TTS] qwen request failed: {exc}")
        return None
    if r.status_code != 200:
        record_error("alibaba", status_code=r.status_code, body=str(j.get("message", ""))[:200])
        print(f"[TTS] qwen HTTP {r.status_code}: {str(j.get('message', ''))[:160]}")
        return None
    audio_url = ((j.get("output") or {}).get("audio") or {}).get("url")
    if not audio_url:
        print("[TTS] qwen response had no audio url")
        return None
    try:
        ar = requests.get(audio_url, timeout=60)
        if ar.status_code != 200 or not ar.content:
            return None
        record_success("alibaba")
        return ar.content
    except Exception as exc:
        print(f"[TTS] audio download failed: {exc}")
        return None


# ── Free persona voices via edge-tts ───────────────────────────────────────
# The four companion voice profiles are served by Microsoft Edge's free edge-tts
# engine — no API key, no per-character cost, no account. Audio is cached on
# local disk (sha256 of engine+voice+text) and served same-origin like the paid
# path, so the overlay gets a real MP3 whose amplitude the browser can analyse
# for genuine lip-sync.
#
# This is now the zero-cost PERSONA fallback for every free voice: Marcus keeps
# Guy, Angelina uses Aria, Elena uses Jenny. The companion keeps Jenny, matching
# the Settings dropdown default. Qwen is opt-in only (see qwen_tts_available).

FREE_ENGINE = "edge_tts_free"
FREE_VOICE_MAP = {
    "marcus":   "en-US-GuyNeural",
    "angelina": "en-US-AriaNeural",
    "elena":    "en-US-JennyNeural",
    # Settings' Companion row defaults to Jenny; keep server and dropdown aligned.
    "companion": "en-US-JennyNeural",
}
FREE_DEFAULT_KEY = "companion"
FREE_MAX_CHARS = int(os.getenv("TTS_FREE_MAX_CHARS", "1200"))
# Chunk long text so edge-tts never stalls on an oversized single utterance.
_FREE_CHUNK_CHARS = 600


def free_voice_for_profile(profile: str) -> str:
    key = (profile or "").strip().lower()
    if key not in FREE_VOICE_MAP:
        key = FREE_DEFAULT_KEY
    return FREE_VOICE_MAP[key]


def free_tts_available() -> bool:
    """True when the free edge-tts engine can run in this process."""
    try:
        import edge_tts  # noqa: F401
        return True
    except Exception:
        return False


def _free_cache_name(voice: str, text: str) -> str:
    # Shared with Piper/R2 cache namespace so an R2 hit is engine-independent.
    return _tts_cache_name(voice, text, "mp3")


async def _edge_save(text: str, output_path: Path, voice: str):
    import edge_tts
    communicate = edge_tts.Communicate(text, voice or FREE_VOICE_MAP[FREE_DEFAULT_KEY])
    await communicate.save(str(output_path))


def _edge_synth_to_bytes(text: str, voice: str) -> "bytes | None":
    """Synthesise *text* with edge-tts, returning MP3 bytes (or None)."""
    import asyncio
    import tempfile
    chunks = [text[i:i + _FREE_CHUNK_CHARS] for i in range(0, len(text), _FREE_CHUNK_CHARS)] or [text]
    parts = []
    for chunk in chunks:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "chunk.mp3"
            try:
                asyncio.run(asyncio.wait_for(_edge_save(chunk, out, voice), timeout=30))
            except Exception as exc:
                print(f"[TTS] free edge synthesis failed: {exc}")
                return None
            if not out.exists() or out.stat().st_size == 0:
                return None
            parts.append(out.read_bytes())
    if not parts:
        return None
    audio = b"".join(parts)
    return audio if _is_valid_mp3(audio) else None


def synthesize_free(text: str, profile: str = FREE_DEFAULT_KEY, voice: str = "") -> dict:
    """Speak *text* with the free edge-tts engine in the chosen profile.

    ``voice`` optionally pins the exact Edge voice (used when a user assigned a
    specific free voice to a persona). Audio is cached locally AND mirrored to
    R2 assets/tts so repeat lines cost nothing on a fresh Render instance.
    """
    key = (profile or "").strip().lower() or FREE_DEFAULT_KEY
    voice = str(voice or "").strip() or free_voice_for_profile(key)
    text = _clean_text(text)
    if not text:
        return {"enabled": False, "engine": "none", "reason": "empty text", "voice": voice}
    if not free_tts_available():
        return {"enabled": False, "engine": "none", "reason": "edge-tts not installed", "voice": voice}

    text = text[:FREE_MAX_CHARS]
    name = _free_cache_name(voice, text)
    local_path = TTS_FOLDER / name
    r2_key = _r2_tts_key(name)

    if local_path.exists() and local_path.stat().st_size > 0:
        _cache_to_r2(name, local_path, "audio/mpeg")
        return {"enabled": True, "engine": FREE_ENGINE, "url": _serve_url(name),
                "voice": voice, "profile": key, "cached": True, "characters": 0}
    try:
        if r2_storage.available() and r2_storage.object_exists(r2_key):
            return {"enabled": True, "engine": FREE_ENGINE, "url": _serve_url(name),
                    "voice": voice, "profile": key, "cached": True, "characters": 0}
    except Exception as exc:
        print(f"[TTS] R2 cache lookup skipped for {name}: {exc}")

    audio = _edge_synth_to_bytes(text, voice)
    if not audio or not _is_valid_mp3(audio):
        return {"enabled": False, "engine": "none", "reason": "free tts failed", "voice": voice}

    try:
        _atomic_write_bytes(local_path, audio)
    except Exception as exc:
        print(f"[TTS] free cache write failed: {exc}")
        return {"enabled": False, "engine": "none", "reason": "cache write failed", "voice": voice}
    _cache_to_r2(name, local_path, "audio/mpeg")

    return {"enabled": True, "engine": FREE_ENGINE, "url": _serve_url(name),
            "voice": voice, "profile": key, "cached": False, "characters": len(text)}


# ── Local Piper personas (free, per-persona) ───────────────────────────────
# Piper is the primary free engine. If its model cannot load (missing on disk /
# R2 / official source), the free edge-tts voice assigned to that persona takes
# over. This path NEVER calls Qwen, even when a paid key is configured.

def synthesize_persona_local(text: str, persona: str, voice_id: str) -> dict:
    """Speak *text* for *persona* using the selected local Piper *voice_id*.

    Piper success -> {engine:'piper_local', ...}
    Piper failure -> free edge fallback {engine:'edge_tts_free', ...}, or
                     {engine:'none', reason} if edge is also unavailable.
    """
    from core import piper_tts
    key = (persona or "").strip().lower() or FREE_DEFAULT_KEY
    if piper_tts.is_piper_voice(voice_id):
        result = piper_tts.synthesize_piper(text, voice_id)
        if result.get("enabled"):
            return result
        reason = result.get("reason", "piper unavailable")
        print(f"[TTS] piper unavailable for {key} ({reason}); free fallback")
    # Piper unavailable/failed — fall back to this persona's FREE Edge voice.
    fallback = synthesize_free(text, key, voice=free_voice_for_profile(key))
    if fallback.get("enabled"):
        fallback["fallback_from"] = "piper_local"
        return fallback
    return {"enabled": False, "engine": "none",
            "reason": "piper and free fallback both unavailable",
            "voice": voice_id}
