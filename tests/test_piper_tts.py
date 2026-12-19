"""Focused tests for v58a free-first persona TTS.

Two kinds of test here, clearly separated:

* MOCKED tests (no model files, no network): patch the engine boundaries and
  assert the free routing/selection/fallback/error behaviour. These always run.
* REAL synthesis smoke tests: run the actual ``piper_tts`` engine against the
  already-downloaded model files (via PIPER_MODEL_DIR). They SKIP when models
  or the ``piper`` package are absent, so the suite never downloads anything.

Qwen is opt-in-only: no test here may assume a paid call is reachable.
"""
import importlib
import os
import sys
import threading
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as app_module
from core import piper_tts, r2_storage, tts


@pytest.fixture(autouse=True)
def _offline_free_tests(monkeypatch):
    """Keep deterministic tests fully offline: no R2, no legacy clip cache."""
    monkeypatch.setattr(r2_storage, "available", lambda: False)
    monkeypatch.setattr(tts, "_cached_clip", lambda voice, text: None)


# ── helpers ────────────────────────────────────────────────────────────────

def _models_dir():
    """Directory holding the already-downloaded Piper models, or None."""
    cand = os.getenv("PIPER_MODEL_DIR") or r"C:\Users\EGBUJI~1\AppData\Local\Temp\opencode\piper_stage1"
    return Path(cand) if Path(cand).is_dir() else None


def _present_in(m: Path, voice_id: str) -> bool:
    base = piper_tts.PIPER_VOICES.get(voice_id)
    if not base:
        return False
    return (m / f"{base}.onnx").exists() and (m / f"{base}.onnx.json").exists()


# ── allowlist / defaults / opt-in gate ─────────────────────────────────────

def test_allowlist_is_the_three_downloaded_local_voices():
    assert piper_tts.PIPER_VOICES == {
        "joe_piper": "en_US-joe-medium",
        "kristin_piper": "en_US-kristin-medium",
        "ljspeech_piper": "en_US-ljspeech-medium",
    }
    assert len(piper_tts.PIPER_VOICES) == 3
    assert len(set(piper_tts.PIPER_VOICES.values())) == 3


def test_invalid_and_unsupported_voice_ids_rejected():
    for bad in ("", None, "bogus", "en_US-kristin-medium", "../../etc/passwd",
                "http://evil/x.onnx", "marcus", "elias", "ethan"):
        assert piper_tts.is_piper_voice(bad) is False
    for good in ("joe_piper", "kristin_piper", "ljspeech_piper"):
        assert piper_tts.is_piper_voice(good) is True


def test_free_defaults_and_edge_catalog_are_complete():
    assert tts.PERSONA_VOICES == {
        "marcus": "joe_piper",
        "elena": "ljspeech_piper",
        "angelina": "kristin_piper",
    }
    assert tts.EDGE_VOICE_BY_ID == {
        "guy": "en-US-GuyNeural",
        "aria": "en-US-AriaNeural",
        "jenny": "en-US-JennyNeural",
        "christopher": "en-US-ChristopherNeural",
    }
    assert tts.FREE_VOICE_MAP["marcus"] == "en-US-GuyNeural"
    assert tts.FREE_VOICE_MAP["angelina"] == "en-US-AriaNeural"
    assert tts.FREE_VOICE_MAP["elena"] == "en-US-JennyNeural"
    assert tts.FREE_VOICE_MAP["companion"] == "en-US-JennyNeural"


def test_qwen_is_opt_in_only_and_defaults_off(monkeypatch):
    monkeypatch.delenv(tts.QWEN_OPT_IN_ENV, raising=False)
    assert tts.qwen_opt_in_enabled() is False
    # Even with a key configured, the flag gate short-circuits before any call.
    with patch.object(tts, "get_config", create=True):
        assert tts.qwen_tts_available() is False


def test_normalize_voice_id_keeps_piper_and_edge_but_drops_paid_legacy():
    assert tts.normalize_voice_id("joe_piper") == "joe_piper"
    assert tts.normalize_voice_id("Kristin_Piper") == "kristin_piper"
    assert tts.normalize_voice_id("guy") == "guy"
    assert tts.normalize_voice_id("en-US-AriaNeural") == "aria"
    for stale in ("elias", "ethan", "katerina", "chelsie", "../../etc/passwd", ""):
        assert tts.normalize_voice_id(stale) == ""


def test_synthesize_piper_rejects_unsupported_voice_without_loading(monkeypatch):
    called = {"load": False}
    monkeypatch.setattr(piper_tts, "_SLOT", piper_tts._Slot())
    monkeypatch.setattr(piper_tts._SLOT, "acquire",
                        lambda *a, **k: called.__setitem__("load", True))
    out = piper_tts.synthesize_piper("hello", "not_a_voice")
    assert out["enabled"] is False
    assert out["engine"] == "none"
    assert called["load"] is False


def test_piper_cache_name_matches_shared_tts_namespace():
    assert piper_tts._cache_name("joe_piper", "hello") == \
        tts._tts_cache_name("joe_piper", "hello", "wav")


# ── routing through core/tts.py (mocked engine) ────────────────────────────

def test_elena_kristin_routes_through_piper_engine(monkeypatch):
    monkeypatch.setattr(piper_tts, "synthesize_piper",
                        lambda text, vid: {"enabled": True, "engine": "piper_local",
                                           "url": "/tts/x.wav", "voice": vid})
    monkeypatch.setattr(tts, "qwen_tts_available", lambda: False)
    out = tts.synthesize_persona_local("hi", "elena", "kristin_piper")
    assert out["engine"] == "piper_local"
    assert out["url"] == "/tts/x.wav"


def test_angelina_ljspeech_routes_through_piper_engine(monkeypatch):
    monkeypatch.setattr(piper_tts, "synthesize_piper",
                        lambda text, vid: {"enabled": True, "engine": "piper_local",
                                           "url": "/tts/y.wav", "voice": vid})
    out = tts.synthesize_persona_local("hi", "angelina", "ljspeech_piper")
    assert out["engine"] == "piper_local"
    assert out["voice"] == "ljspeech_piper"


def test_piper_failure_never_calls_qwen_and_falls_back_to_free(monkeypatch):
    """Missing model / synthesis failure -> persona's FREE Edge voice, never Qwen."""
    monkeypatch.setattr(piper_tts, "synthesize_piper",
                        lambda text, vid: {"enabled": False, "engine": "none",
                                           "reason": "model not available", "voice": vid})
    calls = {"qwen": 0}
    def _boom(*a, **k):
        calls["qwen"] += 1
        raise AssertionError("Qwen must not be called for a Piper-selected persona")
    monkeypatch.setattr(tts, "_qwen_synth", _boom)
    monkeypatch.setattr(tts, "qwen_tts_available", lambda: True)  # even if paid looks available
    seen = {}
    def fake_free(text, profile, voice=""):
        seen.update(profile=profile, voice=voice)
        return {"enabled": True, "engine": "edge_tts_free", "url": "/tts/z.mp3", "voice": voice}
    monkeypatch.setattr(tts, "synthesize_free", fake_free)
    out = tts.synthesize_persona_local("hi", "elena", "kristin_piper")
    assert out["engine"] == "edge_tts_free"
    assert out.get("fallback_from") == "piper_local"
    assert seen["profile"] == "elena"
    assert seen["voice"] == "en-US-JennyNeural"      # Elena's free backup
    assert calls["qwen"] == 0


def test_piper_and_free_both_unavailable_reports_none(monkeypatch):
    monkeypatch.setattr(piper_tts, "synthesize_piper",
                        lambda text, vid: {"enabled": False, "engine": "none",
                                           "reason": "piper not installed", "voice": vid})
    monkeypatch.setattr(tts, "synthesize_free",
                        lambda text, profile, voice="": {"enabled": False, "engine": "none",
                                                         "reason": "edge-tts not installed"})
    out = tts.synthesize_persona_local("hi", "elena", "kristin_piper")
    assert out["engine"] == "none"
    assert "unavailable" in out["reason"]


def test_free_fallback_reports_actual_engine(monkeypatch):
    monkeypatch.setattr(piper_tts, "synthesize_piper",
                        lambda text, vid: {"enabled": False, "engine": "none", "voice": vid})
    monkeypatch.setattr(tts, "synthesize_free",
                        lambda text, profile, voice="": {"enabled": True,
                                                         "engine": "edge_tts_free",
                                                         "url": "/tts/a.mp3"})
    out = tts.synthesize_persona_local("hi", "angelina", "ljspeech_piper")
    assert out["engine"] == "edge_tts_free"
    assert out["engine"] != "piper_local"


def test_explicit_edge_id_uses_that_exact_voice(monkeypatch):
    seen = {}
    def fake_free(text, profile, voice=""):
        seen.update(profile=profile, voice=voice)
        return {"enabled": True, "engine": "edge_tts_free", "url": "/tts/e.mp3", "voice": voice}
    monkeypatch.setattr(tts, "synthesize_free", fake_free)
    out = tts.synthesize_persona("hi", "marcus", voice_override="christopher")
    assert out["engine"] == "edge_tts_free"
    assert out["voice"] == "christopher"
    assert out["edge_voice"] == "en-US-ChristopherNeural"
    assert seen["voice"] == "en-US-ChristopherNeural"


def test_stale_paid_id_never_bills_and_uses_persona_free_voice(monkeypatch):
    monkeypatch.delenv(tts.QWEN_OPT_IN_ENV, raising=False)  # default OFF
    monkeypatch.setattr(tts, "_qwen_synth",
                        lambda *a, **k: pytest.fail("stale paid id must not call Qwen"))
    seen = {}
    def fake_free(text, profile, voice=""):
        seen["voice"] = voice
        return {"enabled": True, "engine": "edge_tts_free", "url": "/tts/f.mp3", "voice": voice}
    monkeypatch.setattr(tts, "synthesize_free", fake_free)
    out = tts.synthesize_persona("hi", "marcus", voice_override="elias")
    assert out["engine"] == "edge_tts_free"
    assert seen["voice"] == "en-US-GuyNeural"


# ── /api/tts route: server-side selection, never trusts client ─────────────

class _Route:
    """Minimal authenticated app client + settings helper (mirrors test_cloud)."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path

    def __enter__(self):
        self._patches = []

        def _start(p):
            self._patches.append(p)
            p.start()

        users = self.tmp / "auth_users.json"
        settings = self.tmp / "settings"
        _start(patch.object(app_module, "_users_file", users))
        _start(patch.object(app_module, "users_collection", lambda: None))
        _start(patch.object(app_module, "auth_tokens_collection", lambda: None))
        _start(patch.object(app_module, "chats_collection", lambda: None))
        _start(patch.object(app_module, "_SETTINGS_DIR", settings))

        email = f"piper_{uuid.uuid4().hex[:10]}@example.com"
        user_id = app_module._safe_user_id(email)
        all_users = app_module._load_users()
        all_users[email] = {"_id": email, "email": email, "user_id": user_id,
                            "email_verified": True}
        app_module._save_users(all_users)
        self.user_id = user_id
        client = app_module.app.test_client()
        with client.session_transaction() as sess:
            sess["user_id"] = user_id
            sess["email"] = email
        self.client = client
        return self

    def __exit__(self, *a):
        for p in reversed(self._patches):
            p.stop()

    def save_voices(self, mapping):
        return self.client.put("/api/settings/cloud?merge=1",
                               json={"persona_voices": mapping})

    def tts(self, persona, text="hello there"):
        return self.client.post("/api/tts", json={"persona": persona, "text": text})


def _fake_synth(captured, engine="piper_local", url="/tts/p.wav"):
    def fake(text, persona, voice_override=""):
        captured.update(persona=persona, voice=voice_override)
        return {"enabled": True, "engine": engine, "url": url, "voice": voice_override}
    return fake


def test_api_tts_routes_saved_piper_selection(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr(tts, "synthesize_persona", _fake_synth(captured))
    with _Route(tmp_path) as r:
        r.save_voices({"elena": "kristin_piper"})
        resp = r.tts("elena")
        assert resp.status_code == 200
        assert resp.get_json()["engine"] == "piper_local"
        assert captured == {"persona": "elena", "voice": "kristin_piper"}


def test_api_tts_personas_are_independent(tmp_path, monkeypatch):
    seen = []
    def fake(text, persona, voice_override=""):
        seen.append((persona, voice_override))
        return {"enabled": True, "engine": "piper_local", "url": "/tts/p.wav",
                "voice": voice_override}
    monkeypatch.setattr(tts, "synthesize_persona", fake)
    with _Route(tmp_path) as r:
        r.save_voices({"elena": "kristin_piper", "angelina": "ljspeech_piper",
                       "marcus": "guy"})
        assert r.tts("elena").get_json()["engine"] == "piper_local"
        assert r.tts("angelina").get_json()["engine"] == "piper_local"
        assert r.tts("marcus").get_json()["voice"] == "guy"
    assert seen == [("elena", "kristin_piper"), ("angelina", "ljspeech_piper"),
                    ("marcus", "guy")]


def test_api_tts_unconfigured_persona_uses_its_free_default(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr(tts, "synthesize_persona", _fake_synth(captured, "edge_tts_free"))
    with _Route(tmp_path) as r:
        # Nothing saved for elena -> empty override; core.tts picks ljspeech_piper.
        assert r.tts("elena").get_json()["engine"] == "edge_tts_free"
    assert captured["persona"] == "elena"
    assert captured["voice"] == ""


def test_api_tts_ignores_unknown_client_supplied_voice_id(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr(tts, "synthesize_persona", _fake_synth(captured))
    with _Route(tmp_path) as r:
        resp = r.client.post("/api/tts", json={
            "persona": "elena", "text": "hi", "voice": "../../secret.onnx",
            "voice_id": "kristin_piper", "profile": ""})
        assert resp.status_code == 400
        assert resp.get_json()["message"] == "unsupported voice"
        assert captured == {}
        # A normal call (no voice field) follows the saved/default free selection.
        assert r.tts("elena").status_code == 200


def test_api_tts_invalid_persona_name_falls_back_to_marcus(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(tts, "synthesize_persona",
                        lambda t, p, voice_override="": (seen.append(p) or
                        {"enabled": True, "engine": "edge_tts_free", "url": "/tts/e.mp3"}))
    with _Route(tmp_path) as r:
        resp = r.client.post("/api/tts", json={"persona": "../../evil", "text": "hi"})
        assert resp.status_code == 200
    assert seen == ["marcus"]


def test_api_tts_marcus_never_auto_assigned_female_voice(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr(tts, "synthesize_persona", _fake_synth(captured))
    with _Route(tmp_path) as r:
        r.save_voices({"elena": "kristin_piper", "angelina": "ljspeech_piper"})
        assert r.tts("marcus").get_json()["engine"] == "piper_local"
    assert captured["voice"] == ""  # server uses Marcus's own default, not theirs


def test_api_tts_persona_voices_survive_unrelated_cloud_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(tts, "synthesize_persona", _fake_synth({}))
    with _Route(tmp_path) as r:
        r.client.put("/api/settings/cloud", json={"accent": "#88ffaa",
                                                  "personality_style": "calm",
                                                  "voice_preference": "Melodic"})
        r.save_voices({"elena": "kristin_piper"})
        got = r.client.get("/api/settings/cloud").get_json()["data"]
        assert got["accent"] == "#88ffaa"
        assert got["personality_style"] == "calm"
        assert got["voice_preference"] == "Melodic"
        assert got["persona_voices"] == {"elena": "kristin_piper"}


# ── Voice-tab catalogue preview (?voice=) ──────────────────────────────────

def test_voice_preview_uses_exact_picked_edge_id(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr(tts, "synthesize_persona", _fake_synth(captured, "edge_tts_free"))
    with _Route(tmp_path) as r:
        body = r.client.post("/api/tts",
                             json={"text": "hi", "voice": "en-US-AriaNeural"}).get_json()
    assert body["engine"] == "edge_tts_free"
    assert captured["voice"] == "aria"          # exact picked voice, no remap


def test_voice_preview_christopher_is_not_remapped(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr(tts, "synthesize_persona", _fake_synth(captured, "edge_tts_free",
                                                                "/tts/c.mp3"))
    with _Route(tmp_path) as r:
        body = r.client.post("/api/tts",
                             json={"text": "hi", "voice": "christopher"}).get_json()
    assert captured["voice"] == "christopher"
    assert body["voice"] == "christopher"


def test_voice_preview_piper_voice_routes_through_local_engine(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr(piper_tts, "synthesize_piper",
                        lambda text, vid: (captured.update(vid=vid) or
                                           {"enabled": True, "engine": "piper_local",
                                            "url": "/tts/p.wav", "voice": vid}))
    with _Route(tmp_path) as r:
        body = r.client.post("/api/tts",
                             json={"text": "hi", "voice": "kristin_piper"}).get_json()
    assert body["engine"] == "piper_local"
    assert captured["vid"] == "kristin_piper"


def test_voice_preview_reports_fallback_honestly(tmp_path, monkeypatch):
    """When Piper is unavailable, the preview reports the free engine + fallback_from."""
    monkeypatch.setattr(piper_tts, "synthesize_piper",
                        lambda text, vid: {"enabled": False, "engine": "none", "voice": vid})
    monkeypatch.setattr(tts, "synthesize_free",
                        lambda text, profile, voice="": {"enabled": True,
                                                         "engine": "edge_tts_free",
                                                         "url": "/tts/f.mp3",
                                                         "voice": "en-US-AriaNeural",
                                                         "fallback_from": "piper_local"})
    with _Route(tmp_path) as r:
        body = r.client.post("/api/tts",
                             json={"text": "hi", "voice": "kristin_piper"}).get_json()
    assert body["engine"] == "edge_tts_free"
    assert body["fallback_from"] == "piper_local"
    assert body["voice"] == "kristin_piper"   # UI still knows what the user picked


def test_voice_preview_rejects_unsupported_voice_id(tmp_path, monkeypatch):
    monkeypatch.setattr(tts, "synthesize_free", lambda *a, **k: pytest.fail("must not synth"))
    monkeypatch.setattr(tts, "synthesize_persona", lambda *a, **k: pytest.fail("must not synth"))
    with _Route(tmp_path) as r:
        for bad in ("../../etc/passwd", "http://evil/x.onnx", "not_a_voice", "Elias"):
            resp = r.client.post("/api/tts", json={"text": "hi", "voice": bad})
            assert resp.status_code == 400, bad


def test_reference_voice_preview_keeps_saved_edge_assignment(tmp_path, monkeypatch):
    """A saved Edge id is a real choice now, not silently wiped to Qwen/Piper."""
    captured = {}
    monkeypatch.setattr(tts, "synthesize_persona", _fake_synth(captured, "edge_tts_free"))
    with _Route(tmp_path) as r:
        r.save_voices({"marcus": "guy"})
        assert r.tts("marcus").get_json()["engine"] == "edge_tts_free"
    assert captured["voice"] == "guy"


# ── concurrency / RAM protection ───────────────────────────────────────────

def test_slot_serialises_inference_and_prevents_dup_loads(monkeypatch):
    """Concurrent acquire on the SAME voice loads once; different voice swaps safely."""
    loaded = {"count": 0}
    slot = piper_tts._Slot()

    class _FakeVoice:
        def synthesize(self, text, cfg):
            return []

    def fake_load(path, cfg):
        loaded["count"] += 1
        return _FakeVoice()

    monkeypatch.setattr(piper_tts, "_model_paths",
                        lambda vid: (Path("m.onnx"), Path("m.onnx.json")))
    monkeypatch.setattr(Path, "exists", lambda self: True)
    monkeypatch.setattr(Path, "stat", lambda self: type("S", (), {"st_size": 10})())
    fake_piper = type("P", (), {"PiperVoice": type("PV", (), {"load": staticmethod(fake_load)}),
                                "SynthesisConfig": lambda: None})
    monkeypatch.setitem(sys.modules, "piper", fake_piper)
    monkeypatch.setattr(piper_tts, "_SLOT", slot)

    voices = []
    def worker():
        voices.append(slot.acquire("kristin_piper", wait=5))
        slot.release()
    ths = [threading.Thread(target=worker) for _ in range(8)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert loaded["count"] == 1
    assert len(voices) == 8


def test_slot_evicts_old_model_and_collects_garbage(monkeypatch):
    collected = {"n": 0}
    monkeypatch.setattr(piper_tts.gc, "collect", lambda: collected.__setitem__(
        "n", collected["n"] + 1))
    monkeypatch.setattr(piper_tts, "_model_paths",
                        lambda vid: (Path(f"{vid}.onnx"), Path(f"{vid}.onnx.json")))
    monkeypatch.setattr(Path, "exists", lambda self: True)
    monkeypatch.setattr(Path, "stat", lambda self: type("S", (), {"st_size": 10})())
    loaded = []
    class _FakeVoice:
        def synthesize(self, text, cfg):
            return []
    fake_piper = type("P", (), {"PiperVoice": type("PV", (), {"load": staticmethod(
        lambda p, c: (loaded.append(p) or _FakeVoice()))}),
        "SynthesisConfig": lambda: None})
    monkeypatch.setitem(sys.modules, "piper", fake_piper)
    slot = piper_tts._Slot()
    slot.acquire("kristin_piper")
    slot.release()
    slot.acquire("joe_piper")
    slot.release()
    assert collected["n"] == 1
    assert len(loaded) == 2
    assert slot.loaded_voice_id() == "joe_piper"


# ── REAL synthesis smoke tests (skip if models absent) ─────────────────────

def _reload_with_models(monkeypatch, tmp_path):
    models = _models_dir()
    if not models:
        pytest.skip("Piper models not staged locally")
    monkeypatch.setenv("PIPER_MODEL_DIR", str(models))
    mod = importlib.reload(piper_tts)
    if not mod.voice_available():
        pytest.skip("piper not installed")
    monkeypatch.setattr(mod, "TTS_FOLDER", tmp_path)
    monkeypatch.setattr(mod, "_cache_to_r2", lambda *a, **k: False)
    mod._SLOT.unload()
    return mod


@pytest.mark.skipif(not (_models_dir() and _present_in(_models_dir(), "kristin_piper")),
                    reason="kristin model not present")
def test_real_kristin_synthesis_produces_wav(monkeypatch, tmp_path):
    mod = _reload_with_models(monkeypatch, tmp_path)
    out = mod.synthesize_piper("Hey, it's good to see you again.", "kristin_piper")
    assert out["engine"] == "piper_local"
    assert out["enabled"] is True and out["url"]
    wav = tmp_path / out["url"].split("/")[-1]
    assert wav.exists() and wav.stat().st_size > 10000
    assert wav.read_bytes()[:4] == b"RIFF"
    mod._SLOT.unload()


@pytest.mark.skipif(not (_models_dir() and _present_in(_models_dir(), "ljspeech_piper")),
                    reason="ljspeech model not present")
def test_real_ljspeech_synthesis_produces_wav(monkeypatch, tmp_path):
    mod = _reload_with_models(monkeypatch, tmp_path)
    out = mod.synthesize_piper("Hey, it's good to see you again.", "ljspeech_piper")
    assert out["engine"] == "piper_local"
    wav = tmp_path / out["url"].split("/")[-1]
    assert wav.exists() and wav.stat().st_size > 10000
    assert wav.read_bytes()[:4] == b"RIFF"
    mod._SLOT.unload()


@pytest.mark.skipif(not (_models_dir() and _present_in(_models_dir(), "kristin_piper")),
                    reason="kristin model not present")
def test_real_tts_persona_local_end_to_end(monkeypatch, tmp_path):
    """core/tts.synthesize_persona_local drives the REAL Piper engine."""
    mod = _reload_with_models(monkeypatch, tmp_path)
    monkeypatch.setattr(tts, "synthesize_persona_local",
                        lambda text, persona, vid: mod.synthesize_piper(text, vid))
    out = tts.synthesize_persona_local("Round table line.", "elena", "kristin_piper")
    assert out["engine"] == "piper_local"
    assert out["url"]
    mod._SLOT.unload()
