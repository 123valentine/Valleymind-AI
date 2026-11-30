"""Storage routing for Massive Editing uploads.

The rendering engine lives in :mod:`core.video_edit`; this module is the thin
upload gateway used by the Massive Editing routes. It deliberately stores no
bytes itself: uploads are staged in a short-lived temporary file and handed to
the existing media manager, which writes to object storage when credentials are
configured and falls back to temporary local storage only when they are unset.

Keeping this boundary in one place makes the storage decision testable and
keeps Render's disk/memory free of bundled stickers, reaction clips and other
heavy media assets.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from typing import Any
from urllib.parse import urlparse

from core import r2_storage

_KINDS = ("image", "video", "audio")

# Chat-side sticker placement vocabulary. The picker uses human labels while the
# render engine uses compact corner codes; normalising in one place keeps both
# surfaces in agreement.
_STICKER_POSITION_ALIASES = {
    "tl": "tl", "top left": "tl", "upper left": "tl", "top-left": "tl",
    "tr": "tr", "top right": "tr", "upper right": "tr", "top-right": "tr",
    "bl": "bl", "bottom left": "bl", "lower left": "bl", "bottom-left": "bl",
    "br": "br", "bottom right": "br", "lower right": "br", "bottom-right": "br",
    "center": "center", "centre": "center", "middle": "center",
}
_POSITION_EXPRESSIONS = {
    "tl": lambda m: (str(m), str(m)),
    "tr": lambda m: (f"main_w-overlay_w-{m}", str(m)),
    "bl": lambda m: (str(m), f"main_h-overlay_h-{m}"),
    "br": lambda m: (f"main_w-overlay_w-{m}", f"main_h-overlay_h-{m}"),
    "center": lambda m: ("(main_w-overlay_w)/2", "(main_h-overlay_h)/2"),
}


def normalize_sticker_position(value: Any, default: str = "br") -> str:
    """Return the canonical ``tl|tr|bl|br|center`` code for a placement label.

    Accepts compact codes plus the chat picker labels (``Top Left``,
    ``Upper Right``, ``Lower Left``, ``Lower Right``, ``Center``), with or without
    hyphens. Unknown values fall back to ``default`` (also normalised).
    """
    fallback = str(default or "br").strip().lower()
    fallback = _STICKER_POSITION_ALIASES.get(fallback, "br")
    raw = re.sub(r"[\s_\-]+", " ", str(value or "").strip().lower())
    return _STICKER_POSITION_ALIASES.get(raw, fallback)


def sticker_overlay_expressions(value: Any, margin: int = 24) -> tuple[str, str]:
    """FFmpeg ``overlay=x:y`` expressions for a canonical placement label."""
    try:
        m = max(0, int(margin))
    except (TypeError, ValueError):
        m = 24
    return _POSITION_EXPRESSIONS[normalize_sticker_position(value)](m)


def _manual_num(value: Any, default: float, low: float, high: float) -> float:
    """Clamp an optional override number; malformed values use ``default``."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    if n != n:  # NaN
        return default
    return max(low, min(high, n))


def parse_manual_overrides(raw: Any) -> dict:
    """Decode optional JSON ``manual`` overrides from /api/editing/run.

    The workspace always sends a manual payload, but a default payload is a
    no-op.  Return {} for missing, malformed or default-only input so the normal
    prompt-to-video job stays fully automated.  Non-default presentation values
    are mapped onto the engine's manual vocabulary where one exists.
    """
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        data = raw
    else:
        try:
            data = json.loads(str(raw))
        except (TypeError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}

    out: dict = {}
    speed = _manual_num(data.get("speed"), 1.0, 0.5, 2.0)
    if abs(speed - 1.0) > 0.001:
        out["speed"] = round(speed, 2)

    curve = str(data.get("speed_curve") or "").strip()
    if curve and curve.lower() != "linear":
        out["speed_curve"] = curve[:40]

    for field in ("ramp_in", "ramp_out"):
        value = _manual_num(data.get(field), 0.0, 0.0, 10.0)
        if value > 0:
            out[field] = round(value, 2)

    trim = data.get("trim")
    if not isinstance(trim, dict):
        trim = {"start": data.get("trim_start"), "end": data.get("trim_end")}
    start = _manual_num(trim.get("start"), 0.0, 0.0, 1e6)
    end_raw = trim.get("end")
    end = None if end_raw in (None, "", 0, "0") else _manual_num(end_raw, 0.0, 0.0, 1e6)
    if start > 0 or (end is not None and end > 0):
        out["trim"] = {"start": round(start, 3),
                       "end": None if end is None else round(max(start, end), 3)}

    if data.get("beat_sync") is True:
        out["beat_sync"] = True

    effects = data.get("effects")
    if isinstance(effects, list):
        names = [str(e).strip() for e in effects if str(e or "").strip()]
        if names:
            out["effects"] = names[:20]

    canvas = data.get("canvas")
    if isinstance(canvas, dict):
        aspect = str(canvas.get("aspect") or "").strip()
        if aspect in ("9:16", "16:9", "1:1"):
            out["canvas"] = {"aspect": aspect}

    for field in ("overlay", "transition", "sticker_text", "sticker_anim"):
        value = str(data.get(field) or "").strip()
        if value:
            out[field] = value[:120]

    return out


def storage_backend() -> str:
    """Return the active backend name: ``"r2"`` or ``"temporary"``."""
    return "r2" if r2_storage.available() else "temporary"


def object_storage_ready() -> bool:
    """True when durable object storage is configured."""
    return storage_backend() == "r2"


def store_upload(
    manager: Any,
    path: str,
    kind: str,
    *,
    prompt: str = "",
    category: str = "",
    chat_id: str = "",
) -> dict | None:
    """Route one staged upload through the supplied media manager.

    ``manager`` is injected so routes can keep using their cached manager and
    tests can substitute a fake. Raises ``ValueError`` for unsupported kinds;
    the media manager owns the actual storage fallback policy.
    """
    kind = str(kind or "").strip().lower()
    if kind not in _KINDS:
        raise ValueError(f"Unsupported media kind: {kind}")
    label = str(prompt or "Massive Editing upload")[:200]
    scope = str(chat_id or "edit")

    if kind == "image":
        return manager.save_image(path, prompt=label, provider="MassiveEditing",
                                  chat_id=scope)
    if kind == "video":
        return manager.save_video(path, prompt=label, provider="MassiveEditing",
                                  chat_id=scope)
    return manager.save_media(path, media_type="audio", prompt=label,
                              provider="MassiveEditing", chat_id=scope,
                              library="edit", category=category or "music")


def store_library_asset(
    manager: Any,
    path: str,
    *,
    kind: str,
    category: str,
    name: str = "",
) -> dict | None:
    """Store a user's sticker/reaction/audio asset in the per-user library."""
    kind = str(kind or "").strip().lower()
    if kind not in _KINDS:
        raise ValueError(f"Unsupported media kind: {kind}")
    category = str(category or "sfx").strip().lower() or "sfx"
    if hasattr(manager, "save_asset"):
        return manager.save_asset(path, kind=kind, category=category,
                                  name=str(name or "")[:80])
    return manager.save_media(path, media_type=kind, prompt=str(name or "")[:200],
                              provider="MassiveEditing", library="edit",
                              category=category,
                              chat_id=f"edit_assets_{getattr(manager, 'user_id', 'unknown')}")


# ── Just-in-Time asset composition ──────────────────────────────────────────
# Nothing in this section bundles media. Search results are downloaded straight
# into the per-edit TemporaryDirectory below, used by ffmpeg, then deleted with
# the directory. Providers are chosen from environment keys at run time; a
# missing key simply yields no extra asset and never breaks the edit.

_NIGERIAN_RE = re.compile(
    r"\b(nigeria|nigerian|nollywood|ngege|pidgin|lagos|abuja|igbo|yoruba|hausa|"
    r"owambe|davido|burna|wizkid|sabi|biko|jinja|senator|efcc|baba|mama)\b",
    re.IGNORECASE,
)
_AFRICAN_RE = re.compile(
    r"\b(africa|african|ghana|kenya|uganda|tanzania|zimbabwe|south africa|"
    r"african comedy|afrobeats)\b", re.IGNORECASE,
)
_REACTION_RE = re.compile(
    r"\b(reaction|react|meme|funny|comedy|comic|hilarious|laugh|laughing|"
    r"shocked|shock|gasp|dramatic|drama|wtf|no way|clutch|cry|crying)\b",
    re.IGNORECASE,
)
_MUSIC_RE = re.compile(
    r"\b(music|song|track|soundtrack|beat|beats|bgm|phonk|hip ?hop|afrobeats|"
    r"energetic|hype|vibe|dance|dancing|background music|royalty.free)\b",
    re.IGNORECASE,
)
_MUSIC_ASSET_RE = re.compile(
    r"\b(music|song|soundtrack|bgm|beat|instrumental|audio track)\b", re.IGNORECASE)

_NIGERIAN_REACTION_QUERIES = (
    "Nigerian funny reaction meme",
    "Ngege funny reaction",
    "Nollywood shocked reaction",
    "African man laughing meme",
    "Nigerian comic reaction clip",
    "African woman laughing meme",
)
_UNIVERSAL_REACTION_QUERIES = (
    "funny reaction meme",
    "shocked reaction clip",
    "dramatic reaction meme",
    "laughing reaction clip",
    "excited reaction meme",
)

_FULL_CLIP_MAX_SECONDS = 3.5
_TRIM_MIN_SECONDS = 2.0
_TRIM_MAX_SECONDS = 3.0


def temporary_edit_dir(prefix: str = "vm_edit_"):
    """A self-cleaning workspace for every downloaded/derived edit asset.

    Callers keep the ``TemporaryDirectory`` object alive for the render, then
    call ``cleanup()``. Nothing written through this helper can survive the
    edit, so Render's disk and object storage stay free of cached media.
    """
    return tempfile.TemporaryDirectory(prefix=prefix)


def _boolish(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raw = str(value).strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off", ""):
        return False
    return default


def parse_jit_overrides(raw: Any) -> dict:
    """Decode optional just-in-time/autocut controls from a route payload."""
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        data = raw
    else:
        try:
            data = json.loads(str(raw))
        except (TypeError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}

    out: dict = {}
    for key in ("reactions", "semantic", "autocut"):
        if key in data:
            out[key] = _boolish(data.get(key), True)
    if "music" in data:
        value = data.get("music")
        if value is False or str(value).strip().lower() in ("0", "false", "no", "off"):
            out["music"] = False
        else:
            out["music"] = "auto"
    for key, low, high, default in (("per_beat", 1, 3, 2),
                                     ("max_reactions", 0, 6, 4)):
        if key in data:
            out[key] = int(_manual_num(data.get(key), default, low, high))
    if "duck_db" in data:
        out["duck_db"] = round(_manual_num(data.get("duck_db"), -20.0, -40.0, 0.0), 1)
    return out


def normalize_jit_overrides(raw: Any) -> dict:
    """Full, safe configuration for one edit (defaults never raise)."""
    cfg = {
        "autocut": True,
        "semantic": True,
        "reactions": True,
        "per_beat": 2,
        "max_reactions": 4,
        "music": "auto",
        "duck_db": -20.0,
    }
    cfg.update(parse_jit_overrides(raw))
    return cfg


def _dedupe(items) -> list:
    seen, out = set(), []
    for item in items:
        key = str(item).strip()
        if key and key.lower() not in seen:
            seen.add(key.lower())
            out.append(key)
    return out


def reaction_queries(brief: str = "", beat: dict | None = None,
                     analysis: dict | None = None, limit: int = 3) -> list[str]:
    """Deterministic director vocabulary used as the LLM fallback.

    Nigerian/African comedy briefs deliberately front-load culturally specific
    reaction queries; universal beats use the general reaction vocabulary.
    """
    beat = beat or {}
    context = " ".join(str(part or "") for part in (
        brief, beat.get("reason"), beat.get("kind"),
        (analysis or {}).get("context") if isinstance(analysis, dict) else ""))
    limit = max(1, min(3, int(limit or 1)))
    if _NIGERIAN_RE.search(context) or _AFRICAN_RE.search(context):
        pool = _NIGERIAN_REACTION_QUERIES + _UNIVERSAL_REACTION_QUERIES
    else:
        pool = _UNIVERSAL_REACTION_QUERIES + _NIGERIAN_REACTION_QUERIES[:1]
    return _dedupe(pool)[:limit]


def director_reaction_queries(brief: str = "", beat: dict | None = None,
                              analysis: dict | None = None,
                              limit: int = 3) -> list[str]:
    """AI Director pass: context-specific search queries for one comedy/drama
    beat. Always falls back to :func:`reaction_queries` — a planning failure can
    never stop the render.
    """
    limit = max(1, min(3, int(limit or 1)))
    fallback = reaction_queries(brief, beat, analysis, limit)
    try:
        from core.brain import _call_llm_cluster
        context = str((analysis or {}).get("context") or "") if isinstance(analysis, dict) else ""
        system = (
            "You are the AI Director for a short-form video editor. For ONE "
            "comedy or drama beat, return 1-3 short web search queries for "
            "reaction clips that fit the beat. Queries must describe the "
            "reaction, not a provider, and must be safe for work. Return strict "
            'JSON only: {"queries":["...","..."]}.'
        )
        user = (
            f"USER BRIEF: {str(brief or '')[:600]}\n"
            f"BEAT: {json.dumps(beat or {}, ensure_ascii=False)[:400]}\n"
            f"CLIP CONTEXT: {context[:400]}\n"
            f"LOCAL FLAVOUR: if the brief is Nigerian/African comedy, include "
            f"queries such as 'Nigerian funny reaction meme', 'Ngege funny "
            f"reaction', 'Nollywood shocked reaction' or 'African man laughing "
            f"meme'. Otherwise use universal reaction queries."
        )
        raw, _ = _call_llm_cluster(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            timeout=20)
        match = re.search(r"\{.*\}", str(raw or ""), re.DOTALL)
        data = json.loads(match.group(0)) if match else {}
        queries = [str(q).strip()[:120] for q in (data.get("queries") or [])
                   if str(q or "").strip()]
        combined = _dedupe(queries + fallback)
        # Never lose the culturally specific route when the LLM ignores it.
        joined = " ".join(combined).lower()
        if (_NIGERIAN_RE.search(joined) or _AFRICAN_RE.search(joined)):
            required = [q for q in _NIGERIAN_REACTION_QUERIES[:4] if q.lower() in joined]
            if not required:
                combined = _dedupe(fallback[:2] + combined)
        return combined[:limit]
    except Exception:
        return fallback[:limit]


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        n = float(value)
        return n if n == n else default
    except (TypeError, ValueError):
        return default


def overlaps_speech(start: float, end: float, words: list, epsilon: float = 0.02) -> bool:
    """True when [start, end] intersects any word's spoken time."""
    for w in words or []:
        try:
            ws, we = float(w["start"]), float(w["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if we < ws:
            we = ws
        if we > start + epsilon and ws < end - epsilon:
            return True
    return False


def reactions_requested(brief: str = "", analysis: dict | None = None,
                        beats: list | None = None, setting: Any = True) -> bool:
    """Whether the brief/vibe calls for just-in-time reaction cutaways."""
    if setting is False or str(setting).strip().lower() in ("0", "false", "no", "off"):
        return False
    text = " ".join(str(part or "") for part in (
        brief,
        (analysis or {}).get("context") if isinstance(analysis, dict) else ""))
    if _REACTION_RE.search(text) or _NIGERIAN_RE.search(text) or _AFRICAN_RE.search(text):
        return True
    return bool(beats)


def dialogue_pauses(words: list, *, min_pause: float = 1.6,
                    max_pause: float = 3.2) -> list[dict]:
    """Speech-free windows between word-level timestamps.

    ``anchor`` is the previous word's end: mapping that to the trimmed output
    timeline lands exactly on the join between two kept segments, so a cutaway
    can never begin in the middle of a word.
    """
    ordered = []
    for w in words or []:
        ws = _as_float(w.get("start") if isinstance(w, dict) else None, -1.0)
        we = _as_float(w.get("end") if isinstance(w, dict) else None, ws + 0.2)
        if ws < 0:
            continue
        ordered.append((ws, max(ws, we)))
    ordered.sort()
    if not ordered:
        return []

    pauses = []
    if ordered[0][0] >= min_pause:
        pauses.append({"start": 0.0, "end": round(min(ordered[0][0] - 0.05, max_pause), 3),
                       "anchor": 0.0, "kind": "pause", "reason": "intro pause"})

    def _window(gap_start: float, gap_end: float, anchor: float, reason: str):
        start = round(gap_start + 0.05, 3)
        end = round(min(gap_end - 0.05, start + min(max_pause, 2.6)), 3)
        if end - start >= 0.8:
            pauses.append({"start": start, "end": end, "anchor": round(anchor, 3),
                           "kind": "pause", "reason": reason})

    for (_, previous_end), (next_start, _) in zip(ordered, ordered[1:]):
        if next_start - previous_end >= min_pause:
            _window(previous_end, next_start, previous_end, "dialogue pause")
    last = ordered[-1][1]
    # Tail silence has no known end; use the pause length only when it is safe.
    if last > 0 and max_pause - last >= min_pause:
        _window(last, last + min(max_pause, 2.6), last, "outro pause")
    return pauses


def beat_drop_windows(analysis: dict | None, words: list,
                      limit: int = 4) -> list[dict]:
    """High-energy beat/reaction moments anchored to the nearest safe pause."""
    pauses = dialogue_pauses(words)
    if not pauses:
        return []
    out = []
    for moment in (analysis or {}).get("moments") or []:
        if not isinstance(moment, dict):
            continue
        kind = str(moment.get("kind") or "").lower()
        if kind not in ("peak", "reaction", "goal", "reveal", "joke") \
                and str(moment.get("energy") or "").lower() != "high":
            continue
        at = _as_float(moment.get("at"), -1.0)
        if at < 0:
            continue
        nearest = min(pauses, key=lambda p: abs((p["start"] + p["end"]) / 2 - at))
        center = (nearest["start"] + nearest["end"]) / 2
        if abs(center - at) > 3.0:
            continue  # no safe pause near the beat; never cut over active speech
        out.append(dict(nearest, kind="beat_drop",
                        reason=f"{kind or 'beat'} drop anchored to a dialogue pause"))
        if len(out) >= max(0, limit):
            break
    return out


def reaction_windows(words: list, analysis: dict | None = None,
                     limit: int = 4) -> list[dict]:
    """Semantic cutaway anchors: dialogue pauses first, then beat drops."""
    limit = max(0, int(limit or 0))
    if not limit:
        return []
    pauses = dialogue_pauses(words)
    beats = beat_drop_windows(analysis, words, limit=limit)
    chosen, used = [], []
    for candidate in pauses + beats:
        if overlaps_speech(candidate["start"], candidate["end"], words):
            continue
        if any(abs(candidate["anchor"] - u) < 1.0 for u in used):
            continue
        chosen.append(candidate)
        used.append(candidate["anchor"])
        if len(chosen) >= limit:
            break
    return chosen


def clip_trim_window(duration: float, energy: list | None = None,
                     *, target: float = 2.5) -> dict:
    """Full clip when <=3.5s; otherwise the highest-energy 2-3s window.

    ``energy`` is an optional ``[(seconds, level), ...]`` curve. With no curve
    the centre window is used, which is deterministic and never random.
    """
    duration = max(0.0, _as_float(duration))
    target = max(_TRIM_MIN_SECONDS, min(_TRIM_MAX_SECONDS, _as_float(target, 2.5)))
    if duration <= _FULL_CLIP_MAX_SECONDS:
        return {"start": 0.0, "end": round(duration, 3), "duration": round(duration, 3),
                "full": True, "trimmed": False}
    target = min(target, duration)
    curve = []
    for point in energy or []:
        if isinstance(point, dict):
            curve.append((_as_float(point.get("t", point.get("at"))),
                          _as_float(point.get("v", point.get("energy", point.get("value"))))))
        elif isinstance(point, (list, tuple)) and len(point) >= 2:
            curve.append((_as_float(point[0]), _as_float(point[1])))
    best = 0.0
    if curve:
        scored = []
        for start in [i * 0.25 for i in range(int((duration - target) / 0.25) + 1)]:
            window = [v for t, v in curve if start <= t <= start + target]
            scored.append((sum(window) / max(1, len(window)), start))
        best = max(scored)[1] if scored else max(0.0, (duration - target) / 2)
    else:
        best = max(0.0, (duration - target) / 2)
    end = min(duration, best + target)
    return {"start": round(best, 3), "end": round(end, 3),
            "duration": round(end - best, 3), "full": False, "trimmed": True}


def needs_royalty_free_music(brief: str = "", analysis: dict | None = None,
                             media_assets: list | None = None,
                             setting: Any = "auto") -> bool:
    """Fetch music only when the clip has none and the vibe asks for it."""
    if setting is False or str(setting).strip().lower() in ("0", "false", "no", "off"):
        return False
    analysis = analysis if isinstance(analysis, dict) else {}
    if analysis.get("has_music") is True or analysis.get("music") is True:
        return False
    nested = analysis.get("audio") if isinstance(analysis.get("audio"), dict) else {}
    if nested.get("music") is True or nested.get("has_music") is True:
        return False
    for asset in media_assets or []:
        if not isinstance(asset, dict):
            continue
        if str(asset.get("type", "")).lower() != "audio":
            continue
        if _MUSIC_ASSET_RE.search(str(asset.get("name") or "")):
            return False
    text = str(brief or "")
    if setting is True or str(setting).strip().lower() in ("1", "yes", "on", "force"):
        return True
    return bool(_MUSIC_RE.search(text))


def merge_windows(windows: list, gap: float = 0.12) -> list[dict]:
    """Merge nearby time windows (word-level captions → speech phrases)."""
    items = []
    for w in windows or []:
        try:
            items.append((round(float(w["start"]), 3), round(float(w["end"]), 3)))
        except (KeyError, TypeError, ValueError):
            continue
    items.sort()
    out: list[dict] = []
    for start, end in items:
        if out and start <= out[-1]["end"] + gap:
            out[-1]["end"] = max(out[-1]["end"], end)
        else:
            out.append({"start": start, "end": end})
    return out


def music_duck_filter(speech_windows: list | None, gain_db: float = -20.0) -> str:
    """FFmpeg gain filter that ducks music -20dB only while speech is present."""
    windows = merge_windows(speech_windows)
    if not windows:
        return "volume=1.0"
    try:
        db = max(-40.0, min(0.0, float(gain_db)))
    except (TypeError, ValueError):
        db = -20.0
    enable = "+".join(
        f"between(t,{w['start']:.3f},{w['end']:.3f})" for w in windows)
    return f"volume={db:g}dB:enable='{enable}'"


def semantic_sticker_geometry(width: int, height: int, placement: str = "br",
                              *, scale: float = 0.22, face_box=None,
                              caption_safe: bool = True) -> dict:
    """20-26%-of-width sticker geometry with face/caption-safe padding."""
    w = max(64, int(width or 1080))
    h = max(64, int(height or 1920))
    frac = max(0.20, min(0.26, _as_float(scale, 0.22)))
    margin = max(12, int(w * 0.035))
    caption_margin = max(margin, int(h * 0.14)) if caption_safe else margin
    pos = normalize_sticker_position(placement)
    x, y = sticker_overlay_expressions(pos, margin)
    if pos in ("bl", "br"):
        y = f"main_h-overlay_h-{caption_margin}"
    face = None
    if isinstance(face_box, dict):
        face = tuple(_as_float(face_box.get(k), -1.0)
                     for k in ("x", "y", "w", "h"))
    elif isinstance(face_box, (list, tuple)) and len(face_box) >= 4:
        face = tuple(_as_float(v) for v in face_box[:4])
    if face and face[0] >= 0 and face[1] >= 0 and face[2] > 0 and face[3] > 0:
        fx1, fy1, fw, fh = face
        fx2, fy2 = fx1 + fw, fy1 + fh
        if pos in ("tl", "tr", "center"):
            y = f"{max(0, int(fy2)) + margin}"
        elif pos in ("bl", "br"):
            y = f"{max(0, int(fy1))}-overlay_h-{margin}"
        if pos == "tl" or pos == "bl":
            x = f"{max(0, int(fx2)) + margin}"
        elif pos == "tr" or pos == "br":
            x = f"min(main_w-overlay_w-{margin},{max(0, int(fx1))}-overlay_w-{margin})"
    return {"position": pos, "scale": round(frac, 3), "margin": margin,
            "x": x, "y": y}


def reaction_frame_filter(width: int, height: int, label_in: str, label_out: str,
                          *, trim_start: float = 0.0,
                          trim_end: float | None = None,
                          blur_sigma: int = 18) -> list[str]:
    """Aspect-safe full-frame cutaway: blurred fill + centred sharp foreground."""
    w, h = max(64, int(width or 1080)), max(64, int(height or 1920))
    tag = re.sub(r"[^A-Za-z0-9_]", "", label_out) or "react"
    source = label_in
    filters: list[str] = []
    if trim_end and float(trim_end) > float(trim_start):
        filters.append(
            f"[{label_in}]trim=start={float(trim_start):.3f}:end={float(trim_end):.3f},"
            f"setpts=PTS-STARTPTS[{tag}trim]")
        source = f"{tag}trim"
    filters.append(f"[{source}]split=2[{tag}fg][{tag}bg]")
    filters.append(
        f"[{tag}bg]scale={w}:{h}:force_original_aspect_ratio=increase,"
        f"crop={w}:{h},gblur=sigma={max(1, int(blur_sigma))},"
        f"eq=brightness=-0.04:saturation=0.7[{tag}bg2]")
    filters.append(
        f"[{tag}fg]scale={w}:{h}:force_original_aspect_ratio=decrease[{tag}fg2]")
    filters.append(
        f"[{tag}bg2][{tag}fg2]overlay=(W-w)/2:(H-h)/2:shortest=1,setsar=1[{label_out}]")
    return filters


def _http_json(url: str, params: dict | None = None,
               headers: dict | None = None) -> dict:
    import requests
    response = requests.get(url, params=params or {}, headers=headers or {}, timeout=12)
    response.raise_for_status()
    payload = response.json()
    return payload if isinstance(payload, dict) else {}


def _download_asset(url: str, dest: str) -> bool:
    import requests
    response = requests.get(url, timeout=45, stream=True)
    if response.status_code != 200:
        return False
    with open(dest, "wb") as handle:
        for chunk in response.iter_content(chunk_size=65536):
            if chunk:
                handle.write(chunk)
    return os.path.getsize(dest) > 0


def _asset_suffix(url: str, default: str = ".mp4") -> str:
    ext = os.path.splitext(urlparse(str(url or "")).path)[1].lower()
    return ext if ext in (".mp4", ".webm", ".gif", ".mov", ".mp3", ".m4a", ".wav", ".ogg") else default


def reaction_provider_order() -> list[str]:
    """Configured JIT reaction providers, in preference order."""
    order = []
    if os.getenv("TENOR_API_KEY", "").strip():
        order.append("tenor")
    if os.getenv("GIPHY_API_KEY", "").strip():
        order.append("giphy")
    if os.getenv("PIXABAY_API_KEY", "").strip():
        order.append("pixabay")
    if os.getenv("JIT_YTDLP_BIN", "").strip():
        order.append("ytdlp")
    return order


def music_provider_order() -> list[str]:
    """Configured royalty-free music providers, in preference order."""
    order = []
    if os.getenv("PIXABAY_API_KEY", "").strip():
        order.append("pixabay_music")
    if os.getenv("FREESOUND_API_KEY", "").strip() or os.getenv("FREESOUND_ACCESS_TOKEN", "").strip():
        order.append("freesound")
    return order


def _provider_clips(provider: str, query: str, limit: int) -> list[tuple[str, str]]:
    limit = max(1, min(3, int(limit or 1)))
    if provider == "tenor":
        data = _http_json("https://api.tenor.com/v2/search", {
            "q": query, "key": os.getenv("TENOR_API_KEY", "").strip(),
            "limit": limit, "media_filter": "mp4"})
        out = []
        for item in data.get("results") or []:
            media = (item.get("media_formats") or {}).get("mp4") or {}
            url = media.get("url") or ""
            if not url and item.get("media"):
                url = ((item["media"][0].get("mp4") or {}).get("url") or "")
            if url:
                out.append((url, "tenor"))
        return out[:limit]
    if provider == "giphy":
        data = _http_json("https://api.giphy.com/v1/gifs/search", {
            "api_key": os.getenv("GIPHY_API_KEY", "").strip(),
            "q": query, "limit": limit})
        out = []
        for item in data.get("data") or []:
            images = item.get("images") or {}
            url = ((images.get("original_mp4") or {}).get("mp4") or
                   (images.get("mp4") or {}).get("mp4") or "")
            if url:
                out.append((url, "giphy"))
        return out[:limit]
    if provider == "pixabay":
        data = _http_json("https://pixabay.com/api/videos/", {
            "key": os.getenv("PIXABAY_API_KEY", "").strip(),
            "q": query, "per_page": limit})
        out = []
        for item in data.get("hits") or []:
            videos = item.get("videos") or {}
            url = ((videos.get("medium") or {}).get("url") or
                   (videos.get("small") or {}).get("url") or "")
            if url:
                out.append((url, "pixabay"))
        return out[:limit]
    if provider == "ytdlp":
        import subprocess
        binary = os.getenv("JIT_YTDLP_BIN", "").strip()
        command = [binary, "--no-warnings", "--print", "url",
                   f"ytsearch{limit}:{query}"]
        result = subprocess.run(command, capture_output=True, text=True, timeout=45)
        return [(line.strip(), "ytdlp") for line in (result.stdout or "").splitlines()
                if line.strip().startswith("http")][:limit]
    return []


def fetch_reaction_clips(queries: list, dest_dir: str, *, per_query: int = 1,
                         max_total: int = 3) -> list[dict]:
    """Download 1-3 matching short clips into the temp workspace only."""
    os.makedirs(dest_dir, exist_ok=True)
    order = reaction_provider_order()
    if not order:
        return []
    out: list[dict] = []
    seen = set()
    for query in queries or []:
        if len(out) >= max(1, min(3, int(max_total or 1))):
            break
        for provider in order:
            try:
                candidates = _provider_clips(provider, str(query), per_query)
            except Exception as exc:
                print(f"[JIT] reaction search skipped ({provider}): {type(exc).__name__}")
                continue
            for url, licence in candidates[:max(1, min(3, int(per_query or 1)))]:
                if url in seen or len(out) >= max_total:
                    continue
                dest = os.path.join(dest_dir, f"jit_reaction_{len(out)}{_asset_suffix(url)}")
                try:
                    if not _download_asset(url, dest):
                        continue
                except Exception as exc:
                    print(f"[JIT] reaction download skipped: {type(exc).__name__}")
                    continue
                seen.add(url)
                out.append({"path": dest, "query": str(query), "provider": provider,
                            "license": licence})
    return out[:max_total]


def _provider_music(provider: str, query: str, limit: int = 3) -> list[tuple[str, str, str]]:
    limit = max(1, min(3, int(limit or 1)))
    if provider == "pixabay_music":
        data = _http_json("https://pixabay.com/api/audio/", {
            "key": os.getenv("PIXABAY_API_KEY", "").strip(),
            "q": query, "type": "music", "page_size": limit})
        out = []
        for item in data.get("hits") or []:
            url = item.get("url") or ""
            if url:
                out.append((url, str(item.get("title") or "royalty-free music"),
                            "royalty-free"))
        return out[:limit]
    if provider == "freesound":
        token = (os.getenv("FREESOUND_ACCESS_TOKEN", "") or
                 os.getenv("FREESOUND_API_KEY", "")).strip()
        data = _http_json("https://freesound.org/apiv2/search/text/", {
            "query": query,
            "filter": 'license:"Creative Commons 0" duration:[0 TO 120]',
            "page_size": limit},
            headers={"Authorization": f"Bearer {token}"})
        out = []
        for item in data.get("results") or []:
            previews = item.get("previews") or {}
            url = previews.get("preview-hq-mp3") or previews.get("preview") or ""
            if url:
                out.append((url, str(item.get("name") or "royalty-free music"),
                            "creative-commons-0"))
        return out[:limit]
    return []


def fetch_royalty_free_music(brief: str, dest_dir: str,
                             query: str = "") -> dict | None:
    """Fetch one royalty-free track into the temp workspace only."""
    query = str(query or "upbeat royalty free background music").strip()[:120]
    os.makedirs(dest_dir, exist_ok=True)
    for provider in music_provider_order():
        try:
            candidates = _provider_music(provider, query)
        except Exception as exc:
            print(f"[JIT] music search skipped ({provider}): {type(exc).__name__}")
            continue
        for url, title, licence in candidates:
            dest = os.path.join(dest_dir, f"jit_music{_asset_suffix(url, '.mp3')}")
            try:
                if _download_asset(url, dest):
                    return {"path": dest, "title": title, "license": licence,
                            "query": query, "provider": provider}
            except Exception as exc:
                print(f"[JIT] music download skipped: {type(exc).__name__}")
    return None


def media_duration(path: str) -> float:
    """Probe a downloaded clip/audio file without persisting anything."""
    try:
        from core.video_assembly import ffmpeg_exe, _probe_duration
        return max(0.0, float(_probe_duration(ffmpeg_exe(), path)[1] or 0.0))
    except Exception:
        return 0.0


# ── Unified Studio crew: Angelina → Marcus → Elena ───────────────────────────
# Creation uses the LTX text-to-video provider for each short scene and FFmpeg
# for the final hold/stitch. Modification of uploaded media is always
# deterministic: the uploaded bytes stay in the editing engine and are never
# handed back to a generative video model.

CREW_PROFILES = {
    "angelina": {"persona": "Angelina", "role": "Writer — production brief",
                 "stage": "writing"},
    "marcus": {"persona": "Marcus", "role": "Director — camera and scene continuations",
               "stage": "directing"},
    "elena": {"persona": "Elena", "role": "Editor — five-second holds and stitch",
              "stage": "storyboard"},
}
LTX_CREATION_SPACE = "Lightricks/LTX-2.5"
CREW_HOLD_SECONDS = 5.0
_CAMERA_SEQUENCE = (
    ("wide establishing", "Hold the framing long enough to read the setting."),
    ("medium push-in", "Continue the subject's motion and wardrobe from the previous shot."),
    ("close reaction", "Match eyeline and light direction; land on the emotional beat."),
    ("overhead reveal", "Keep the same location logic while changing the angle."),
    ("tracking follow", "Carry the last shot's movement into a clean exit."),
    ("locked-off title", "Let the final frame breathe before the cut."),
)
_CREATE_NOUN_RE = re.compile(
    r"\b(story|scene|trailer|clip|film|movie|video|montage|ad|commercial|"
    r"from\s+scratch|new\s+piece|shot\s+list)\b", re.IGNORECASE,
)


def clean_creative_brief(message: Any) -> str:
    """Strip chat transport markers and collapse whitespace for crew prompts."""
    text = str(message or "")
    text = re.sub(r"\[VIDEO_ATTACHED:[^\]]*\]", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:2000]


def _crew_intent(message: str, intent: Any = None) -> str:
    if isinstance(intent, dict):
        value = str(intent.get("intent") or "")
    else:
        value = str(intent or "")
    if value in ("create", "modify", "full_replace"):
        return value
    try:
        from core.brain import classify_video_intent
        return str(classify_video_intent(message, use_llm=False).get("intent") or "create")
    except Exception:
        return "create" if _CREATE_NOUN_RE.search(str(message or "")) else "modify"


def angelina_production_brief(
    message: str, *, intent: Any = None, media_kinds: list | None = None,
) -> dict:
    """Angelina's stage: turn the user's request into a usable production brief."""
    brief = clean_creative_brief(message)
    resolved = _crew_intent(message, intent)
    kinds = [str(k).lower() for k in (media_kinds or [])]
    notes = []
    if "video" in kinds or "image" in kinds:
        notes.append("Preserve the uploaded source; do not invent a replacement story.")
    if resolved == "create":
        notes.append("Write a compact visual beat sheet with a clear hook and payoff.")
    elif resolved == "full_replace":
        notes.append("Restage the subject completely while stating exactly what stays identical.")
    else:
        notes.append("Describe only the requested changes to the existing media.")
    if not brief:
        brief = "A short, polished ValleyMind creative piece."
    return {
        "persona": CREW_PROFILES["angelina"]["persona"],
        "stage": CREW_PROFILES["angelina"]["stage"],
        "brief": brief,
        "intent": resolved,
        "notes": notes,
        "media_kinds": kinds,
    }


def marcus_continuations(
    brief: str, *, scene_count: int = 3, hold_seconds: float = CREW_HOLD_SECONDS,
) -> list[dict]:
    """Marcus's stage: camera/scene continuations with explicit linking notes."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", str(brief or ""))
                 if s.strip()]
    shots: list[dict] = []
    count = max(1, min(6, int(scene_count or 3)))
    for index in range(count):
        framing, direction = _CAMERA_SEQUENCE[index % len(_CAMERA_SEQUENCE)]
        source = sentences[index % len(sentences)] if sentences else "the established subject"
        continuity = (
            "Continuity from the previous shot: same subject, wardrobe and light direction."
            if index else "Establish the subject, location and palette for every later shot."
        )
        shots.append({
            "number": index + 1,
            "title": f"Shot {index + 1}",
            "action": source[:240],
            "framing": framing,
            "camera": direction,
            "continuity": continuity,
            "duration_seconds": float(hold_seconds),
            "prompt": (
                f"{source}. {framing}. {direction} {continuity} "
                f"Single continuous {hold_seconds:g}-second shot, no text overlay."
            )[:800],
        })
    return shots


def elena_hold_plan(
    shots: list[dict], *, hold_seconds: float = CREW_HOLD_SECONDS,
) -> dict:
    """Elena's stage: five-second holds joined with a low-memory FFmpeg cut."""
    clips = []
    for shot in shots or []:
        entry = dict(shot) if isinstance(shot, dict) else {"prompt": str(shot)}
        entry["hold_seconds"] = float(hold_seconds)
        entry["hold"] = True
        clips.append(entry)
    return {
        "persona": CREW_PROFILES["elena"]["persona"],
        "stage": CREW_PROFILES["elena"]["stage"],
        "clip_seconds": float(hold_seconds),
        "stitch_mode": "hard_cut",
        "clips": clips,
    }


def build_crew_plan(
    message: str, *, intent: Any = None, media_kinds: list | None = None,
    scene_count: int = 3, hold_seconds: float = CREW_HOLD_SECONDS,
) -> dict:
    """One plan shared by Studio and Main Chat; no provider names in copy."""
    angelina = angelina_production_brief(message, intent=intent, media_kinds=media_kinds)
    resolved = angelina["intent"]
    if resolved == "create":
        shots = marcus_continuations(
            angelina["brief"], scene_count=scene_count, hold_seconds=hold_seconds)
        elena = elena_hold_plan(shots, hold_seconds=hold_seconds)
        return {
            "intent": resolved,
            "route": "create",
            "provider_space": LTX_CREATION_SPACE,
            "stages": [angelina,
                       {"persona": "Marcus", "stage": "directing", "shots": shots},
                       elena],
            "shots": shots,
            "clips": elena["clips"],
        }
    operations = []
    text = str(message or "")
    if reaction_queries(text):
        operations.append("reaction-cutaways")
    if needs_royalty_free_music(text):
        operations.append("royalty-free-music")
    if re.search(r"\b(stickers?|emojis?|overlays?|captions?|subtitles?|titles?|texts?)\b", text, re.I):
        operations.append("local-overlay")
    try:
        from core.brain import is_cpu_faceswap_request
        if is_cpu_faceswap_request(text):
            operations.append("cpu-faceswap")
    except Exception:
        pass
    if clip_trim_window(30.0):
        operations.append("semantic-trim")
    return {
        "intent": resolved,
        "route": "modify",
        "no_generative_video": True,
        "no_generative_overlay": True,
        "stages": [angelina,
                   {"persona": "Marcus", "stage": "directing",
                    "notes": ["Preserve the uploaded frames.",
                              "Place changes on dialogue pauses and visual beats."]},
                   {"persona": "Elena", "stage": "storyboard",
                    "operations": operations, "duck_db": -20.0}],
        "operations": operations,
        "duck_db": -20.0,
    }


def _hold_clip(src: str, dest: str, seconds: float = CREW_HOLD_SECONDS) -> bool:
    """Pad or trim one generated clip to an exact hold length for the stitch."""
    from core.video_assembly import ffmpeg_exe
    exe = ffmpeg_exe()
    if not exe:
        return False
    duration = media_duration(src)
    filt = ("fps=24,scale=1280:720:force_original_aspect_ratio=decrease,"
            "pad=1280:720:(ow-iw)/2:(oh-ih)/2")
    if duration < seconds:
        filt += f",tpad=stop_mode=clone:stop_duration={seconds - duration:.3f}"
    cmd = [exe, "-y", "-loglevel", "error", "-i", src, "-vf", filt,
           "-t", f"{float(seconds):.3f}", "-an", "-c:v", "libx264",
           "-preset", "veryfast", "-pix_fmt", "yuv420p", dest]
    try:
        return subprocess.run(cmd, timeout=180, capture_output=True).returncode == 0
    except Exception as exc:
        print(f"[CREW] hold failed: {exc}")
        return False


def run_crew_create(
    message: str, output_path: str, *, dispatcher=None, intent: Any = None,
    scene_count: int = 3, hold_seconds: float = CREW_HOLD_SECONDS,
    on_progress=None,
) -> dict:
    """Generate short LTX shots, hold each to ~5s, then stitch with FFmpeg.

    Every downloaded clip lives only in a TemporaryDirectory. The final file is
    copied to ``output_path`` before cleanup, so Render never accumulates JIT
    media. Tests inject a fake dispatcher and never touch a real provider.
    """
    from core import video_assembly
    plan = build_crew_plan(
        message, intent=intent, media_kinds=[], scene_count=scene_count,
        hold_seconds=hold_seconds,
    )
    if plan["route"] != "create":
        raise ValueError("run_crew_create requires a creation request")
    if dispatcher is None:
        from core.video_dispatcher import get_video_dispatcher
        dispatcher = get_video_dispatcher()
    with temporary_edit_dir(prefix="vm_crew_") as work:
        held: list[str] = []
        for index, shot in enumerate(plan["shots"], start=1):
            if on_progress:
                on_progress({"stage": "generating", "shot": index,
                             "total": len(plan["shots"])})
            task = dispatcher.generate(
                shot["prompt"], duration_seconds=hold_seconds,
                preferred_provider=LTX_CREATION_SPACE,
            )
            url = str(getattr(task, "video_url", "") or "")
            if not url:
                raise RuntimeError(f"Shot {index} did not produce a clip")
            raw = os.path.join(work, f"shot_{index}_raw.mp4")
            candidate = url
            if candidate.startswith("/static/"):
                from core.config import PROJECT_ROOT
                candidate = str(PROJECT_ROOT / candidate.lstrip("/"))
            if os.path.isabs(candidate) and os.path.exists(candidate):
                shutil.copy(candidate, raw)
            elif not _download_asset(url, raw):
                raise RuntimeError(f"Shot {index} could not be saved")
            held_path = os.path.join(work, f"shot_{index}_hold.mp4")
            if not _hold_clip(raw, held_path, hold_seconds):
                shutil.copy(raw, held_path)
            held.append(held_path)
        joined = os.path.join(work, "crew_final.mp4")
        if len(held) == 1:
            shutil.copy(held[0], joined)
        else:
            ok, error = video_assembly.assemble(held, joined, "hard_cut")
            if not ok:
                raise RuntimeError(error or "The crew could not join the shots")
        os.makedirs(os.path.dirname(os.path.abspath(output_path)) or ".", exist_ok=True)
        shutil.copy(joined, output_path)
    return {"plan": plan, "output_path": output_path, "provider_space": LTX_CREATION_SPACE}


def plan_crew_modification(
    message: str, *, intent: Any = None, media_kinds: list | None = None,
) -> dict:
    """Return the deterministic modification plan used for uploaded media."""
    return build_crew_plan(message, intent=intent, media_kinds=media_kinds or ["video"])


def edit_photo_composite(
    photo_path: str, instruction: str, *, out_path: str | None = None,
    work_dir: str | None = None, sticker_path: str | None = None,
    placement: str = "br", caption: str = "",
) -> dict:
    """Deterministic Pillow composition for uploaded photos.

    Overlays, stickers, emojis and captions never reach an image-generation
    model. If ``work_dir`` is omitted a self-cleaning TemporaryDirectory owns
    the intermediate image; ``out_path`` receives the finished composite.
    """
    from PIL import Image, ImageDraw, ImageFont
    instruction = str(instruction or "")
    supplied = caption or ""
    if not supplied:
        match = re.search(r'(?:caption|title|text)\s*:\s*["“]?([^"”\n]{1,120})', instruction, re.I)
        if match:
            supplied = match.group(1).strip()
    operations: list[str] = []
    ctx = None
    temporary_output = ""
    if work_dir:
        root = work_dir
        os.makedirs(root, exist_ok=True)
    else:
        ctx = temporary_edit_dir(prefix="vm_photo_")
        root = ctx.name
    try:
        with Image.open(photo_path) as source:
            image = source.convert("RGBA")
        if re.search(r"\b(?:bright|brighter|enhance|pop|glow)\b", instruction, re.I):
            from PIL import ImageEnhance
            image = ImageEnhance.Brightness(image).enhance(1.08)
            image = ImageEnhance.Contrast(image).enhance(1.06)
            operations.append("brightness+contrast")
        if sticker_path and os.path.exists(sticker_path):
            with Image.open(sticker_path) as sticker_src:
                sticker = sticker_src.convert("RGBA")
            max_w, max_h = int(image.width * 0.28), int(image.height * 0.28)
            ratio = min(max_w / max(1, sticker.width), max_h / max(1, sticker.height), 1.0)
            sticker = sticker.resize((max(1, int(sticker.width * ratio)),
                                      max(1, int(sticker.height * ratio))))
            pos = normalize_sticker_position(placement)
            margin = 24
            if pos == "tl":
                x, y = margin, margin
            elif pos == "tr":
                x, y = image.width - sticker.width - margin, margin
            elif pos == "bl":
                x, y = margin, image.height - sticker.height - margin
            elif pos == "center":
                x = (image.width - sticker.width) // 2
                y = (image.height - sticker.height) // 2
            else:
                x, y = image.width - sticker.width - margin, image.height - sticker.height - margin
            x = max(0, min(image.width - sticker.width, x))
            y = max(0, min(image.height - sticker.height, y))
            image.alpha_composite(sticker, (x, y))
            operations.append("sticker")
        if supplied:
            layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(layer)
            try:
                font = ImageFont.truetype("arial.ttf", max(18, image.height // 16))
            except OSError:
                font = ImageFont.load_default()
            text = supplied[:120]
            box = draw.textbbox((0, 0), text, font=font)
            tw, th = box[2] - box[0], box[3] - box[1]
            margin = max(8, image.height // 40)
            x = max(margin, (image.width - tw) // 2)
            y = max(margin, image.height - th - margin * 2)
            draw.rectangle((x - margin, y - margin, x + tw + margin, y + th + margin),
                           fill=(0, 0, 0, 150))
            draw.text((x, y), text, font=font, fill=(255, 255, 255, 255))
            image = Image.alpha_composite(image, layer)
            operations.append("caption")
        target = out_path
        if not target:
            # Without a supplied workspace, intermediates self-clean but the
            # finished composite must survive for the caller to save it.
            if work_dir:
                target = os.path.join(root, "photo_composite.png")
            else:
                handle, target = tempfile.mkstemp(
                    prefix="vm_photo_out_", suffix=".png")
                os.close(handle)
                temporary_output = target
        os.makedirs(os.path.dirname(os.path.abspath(target)) or ".", exist_ok=True)
        image.convert("RGB").save(target)
        return {"path": target, "caption": supplied, "placement": normalize_sticker_position(placement),
                "operations": operations, "size": list(image.size)}
    except Exception:
        if temporary_output:
            try:
                os.remove(temporary_output)
            except OSError:
                pass
        raise
    finally:
        if ctx is not None:
            ctx.cleanup()


# ── CPU Studio worker seam ─────────────────────────────────────────────────
# Generative work that Pillow/FFmpeg cannot do goes to the lightweight
# Hugging Face CPU Space. Everything additive (stickers, emojis, captions,
# cutaways, trims, music ducking) stays in the deterministic engine above.
CPU_STUDIO_ROUTES = ("cpu_generate", "cpu_edit", "cpu_faceswap")


def _write_output(data: bytes, output_path: str) -> dict:
    target = os.path.abspath(output_path)
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    with open(target, "wb") as handle:
        handle.write(data)
    return {"path": target, "bytes": len(data)}


def cpu_generate_image(prompt: str, output_path: str, *,
                       size: tuple[int, int] = (768, 768), steps: int = 5) -> dict:
    """Synthesise a still image on the CPU worker and save it locally."""
    from core import hf_connectors
    result = _write_output(
        hf_connectors.cpu_generate(prompt, size=size, steps=steps), output_path)
    result.update({"route": "cpu_generate", "prompt": prompt})
    return result


def cpu_edit_image(prompt: str, source_path: str, output_path: str, *,
                   strength: float = 0.65, steps: int = 5) -> dict:
    """Whole-photo generative restage through the CPU I2I pipeline."""
    from core import hf_connectors
    with open(source_path, "rb") as handle:
        original = handle.read()
    result = _write_output(
        hf_connectors.cpu_edit_image(
            prompt, original, strength=strength, steps=steps), output_path)
    result.update({"route": "cpu_edit", "prompt": prompt})
    return result


def cpu_faceswap_video(video_path: str, face_path: str, output_path: str, *,
                       fps: int = 12, max_frames: int = 600) -> dict:
    """Swap the target face onto uploaded video frames, keeping its audio."""
    from core import hf_connectors
    with open(video_path, "rb") as handle:
        video = handle.read()
    with open(face_path, "rb") as handle:
        face = handle.read()
    result = _write_output(
        hf_connectors.cpu_faceswap_video(
            video, face, fps=fps, max_frames=max_frames), output_path)
    result.update({"route": "cpu_faceswap", "audio": "copied"})
    return result


def run_cpu_studio(message: str, *, output_path: str,
                   video_path: str | None = None, face_path: str | None = None,
                   route: str | None = None) -> dict:
    """Semantic dispatcher shared by Studio and Main Chat.

    The route defaults to the brain's attachment-aware decision; callers may
    pass an explicit route for their own dedicated API endpoints.
    """
    if route is None:
        from core.brain import classify_cpu_media_request
        route = str(classify_cpu_media_request(
            message, has_video=bool(video_path), has_image=bool(face_path))["route"])
    if route not in CPU_STUDIO_ROUTES:
        raise ValueError("That request stays in the deterministic editor.")
    if route == "cpu_generate":
        return cpu_generate_image(message, output_path)
    if route == "cpu_edit":
        if not face_path:
            raise ValueError("A target photo is required for a generative edit.")
        return cpu_edit_image(message, face_path, output_path)
    if not video_path or not face_path:
        raise ValueError("Face swapping needs both a video and a target face photo.")
    return cpu_faceswap_video(video_path, face_path, output_path)
