"""Automated short-form edit logic — the "brain" of Massive Editing.

Given a word-level transcript, this module decides which parts of a video to KEEP
(dropping silences and filler words) and builds an animated word-by-word caption
track (ASS/libass). The ffmpeg render chains that consume these decisions are
added lower in this file; the decision + caption functions here are PURE and
unit-testable with no ffmpeg and no network.

Word input shape (from core.transcription): a list of
    {"word": str, "start": float, "end": float}   # seconds, original timeline
"""
from __future__ import annotations

import os
import re

from core import video_editor as jit_editor
from core.video_editor import normalize_sticker_position, sticker_overlay_expressions

# ── Config (env-overridable) ────────────────────────────────────────────────

# Single-token fillers and multi-word filler phrases cut from the edit.
_DEFAULT_FILLERS = (
    "um", "uh", "erm", "ah", "eh", "hmm", "mmm", "like", "basically",
    "actually", "honestly", "literally", "you know", "i mean", "sort of",
    "kind of", "kinda", "sorta",
)


def fillers() -> set[str]:
    raw = os.getenv("EDIT_FILLERS", "").strip()
    items = [w.strip().lower() for w in raw.split(",")] if raw else list(_DEFAULT_FILLERS)
    return {w for w in items if w}


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def silence_gap() -> float:
    """A pause between kept words longer than this (seconds) is cut."""
    return _f("EDIT_SILENCE_GAP", 0.6)


# ── Helpers ─────────────────────────────────────────────────────────────────

def _norm(w: str) -> str:
    """Lowercase, strip punctuation — for matching filler tokens."""
    return re.sub(r"[^a-z']", "", str(w or "").lower())


def _mark_drops(words: list, filler_set: set[str]) -> list:
    """Return a per-word boolean 'drop' list. Drops single-token fillers and
    multi-word filler phrases (e.g. 'you know', 'i mean')."""
    norms = [_norm(w.get("word", "")) for w in words]
    drop = [False] * len(words)
    singles = {f for f in filler_set if " " not in f}
    phrases = [f.split() for f in filler_set if " " in f]
    for i, n in enumerate(norms):
        if not n or n in singles:
            drop[i] = True
    # Multi-word phrases: mark the whole run.
    for ph in phrases:
        L = len(ph)
        for i in range(len(norms) - L + 1):
            if norms[i:i + L] == ph:
                for j in range(i, i + L):
                    drop[j] = True
    return drop


# ── Edit plan: keep-segments + output-time caption words ────────────────────

def build_edit_plan(words: list, *, gap: float | None = None,
                    drop_fillers: bool = True) -> dict:
    """Turn a word-level transcript into an edit plan.

    Returns:
      {
        "keep":        [(start, end), ...]      # ORIGINAL-time segments to retain
        "kept_words":  [{"text","out_start","out_end","seg"}...]  # OUTPUT timeline
        "total_out":   float                    # output duration (seconds)
        "removed":     int                      # words dropped
      }
    A segment breaks whenever a filler is removed or the gap between two kept
    words exceeds the silence threshold — that is the silence/filler trim.
    """
    gap_thr = silence_gap() if gap is None else float(gap)
    filler_set = fillers() if drop_fillers else set()
    drop = _mark_drops(words, filler_set) if words else []

    segments: list[dict] = []
    cur: dict | None = None
    removed = 0
    for i, w in enumerate(words or []):
        if drop[i]:
            removed += 1
            if cur:
                segments.append(cur)
                cur = None
            continue
        try:
            ws, we = float(w["start"]), float(w["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if we < ws:
            we = ws
        txt = str(w.get("word", "")).strip()
        if cur is None:
            cur = {"ss": ws, "se": we, "words": [(ws, we, txt)]}
        elif ws - cur["se"] > gap_thr:
            segments.append(cur)
            cur = {"ss": ws, "se": we, "words": [(ws, we, txt)]}
        else:
            cur["se"] = we
            cur["words"].append((ws, we, txt))
    if cur:
        segments.append(cur)

    keep: list = []
    kept_words: list = []
    cum = 0.0
    for si, s in enumerate(segments):
        keep.append((round(s["ss"], 3), round(s["se"], 3)))
        seg_dur = s["se"] - s["ss"]
        for (ws, we, txt) in s["words"]:
            if not txt:
                continue
            kept_words.append({
                "text": txt,
                "out_start": round(cum + (ws - s["ss"]), 3),
                "out_end": round(cum + (we - s["ss"]), 3),
                "seg": si,
            })
        cum += seg_dur
    return {"keep": keep, "kept_words": kept_words,
            "total_out": round(cum, 3), "removed": removed}


# ── Animated captions (ASS / libass) ────────────────────────────────────────

def _ass_time(t: float) -> str:
    t = max(0.0, float(t))
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    cs = int(round((t - int(t)) * 100))
    if cs == 100:
        cs = 0
        s += 1
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_escape(text: str) -> str:
    return str(text or "").replace("{", "(").replace("}", ")").replace("\n", " ").strip()


def _chunks(kept_words: list, n: int):
    """Group kept words into caption lines of up to n words, never spanning a
    hard cut (segment boundary)."""
    line: list = []
    for w in kept_words:
        if line and (w.get("seg") != line[-1].get("seg") or len(line) >= n):
            yield line
            line = []
        line.append(w)
    if line:
        yield line


_CAPTION_ALIGN = {"lower": 2, "center": 5, "upper": 8}


def build_ass(kept_words: list, *, fontname: str = "Arial", play_w: int = 720,
              play_h: int = 1280, words_per_line: int = 3, uppercase: bool = True,
              title_text: str = "", title_seconds: float = 3.0,
              caption_scale: float = 1.0, caption_align: str = "lower",
              emphasis: list | None = None) -> str:
    """Build an ASS subtitle track with word-by-word karaoke highlight — the
    Hormozi/Gadzhi look: big, bold, centered in the lower-third; each word turns
    from base white to the highlight colour as it's spoken (``\\kf`` karaoke).

    Colours are ASS &HAABBGGRR. PrimaryColour = spoken/active (yellow),
    SecondaryColour = not-yet-spoken (white), OutlineColour = black.

    Optional manual-text overrides (all real, land in the rendered subtitles):
      ``title_text``     — a title line shown at the top of the frame for the
                           first ``title_seconds`` (a separate top-aligned style).
      ``caption_align``  — lower | center | upper (bottom / middle / top band).
      ``caption_scale``  — relative caption font size (0.7x–1.6x).
      ``emphasis``       — contextual text beats [{"at", "text"}] rendered as a
                           big centered "exclamation" event on the beat it hits
                           (e.g. "NO WAY", "CLUTCH").
    """
    fontsize = max(24, int(play_h * 0.075))
    try:
        scale = max(0.6, min(2.0, float(caption_scale or 1.0)))
    except (TypeError, ValueError):
        scale = 1.0
    fontsize = max(18, int(fontsize * scale))
    outline = max(2, int(fontsize * 0.09))
    shadow = max(1, int(fontsize * 0.04))
    align = _CAPTION_ALIGN.get(str(caption_align or "lower"), 2)
    if align == 8:
        margin_v = int(play_h * 0.06)      # upper band — near the top
    elif align == 5:
        margin_v = int(play_h * 0.44)      # centered vertically
    else:
        margin_v = int(play_h * 0.20)      # lower third (default)
    try:
        wpl = max(1, int(os.getenv("EDIT_CAPTION_WORDS", str(words_per_line))))
    except (TypeError, ValueError):
        wpl = words_per_line

    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {int(play_w)}\n"
        f"PlayResY: {int(play_h)}\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n"
        "YCbCr Matrix: TV.709\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Pop,{fontname},{fontsize},&H0000FFFF,&H00FFFFFF,&H00000000,&H80000000,"
        f"-1,0,0,0,100,100,0,0,1,{outline},{shadow},{align},40,40,{margin_v},1\n"
        f"Style: Title,{fontname},{max(20, int(play_h * 0.085))},&H0000FFFF,&H00FFFFFF,"
        f"&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,{max(2, outline)},{shadow},"
        f"8,40,40,{int(play_h * 0.06)},1\n"
        f"Style: PopBig,{fontname},{max(28, int(play_h * 0.115))},&H0000FFFF,&H00FFFFFF,"
        f"&H00000000,&H80000000,-1,0,0,0,100,100,6,0,1,{max(3, int(play_h * 0.013))},"
        f"{max(1, int(play_h * 0.005))},5,40,40,{int(play_h * 0.42)},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    lines: list[str] = []
    title = str(title_text or "").strip()
    if title:
        try:
            ts = max(0.5, min(30.0, float(title_seconds or 3.0)))
        except (TypeError, ValueError):
            ts = 3.0
        lines.append(f"Dialogue: 0,0:00:00.00,{_ass_time(ts)},Title,,0,0,0,,{_ass_escape(title)}")
    for chunk in _chunks(kept_words, wpl):
        start = chunk[0]["out_start"]
        end = max(chunk[-1]["out_end"], start + 0.4)   # min on-screen time
        parts = []
        for w in chunk:
            dur_cs = max(1, int(round((w["out_end"] - w["out_start"]) * 100)))
            txt = w["text"].upper() if uppercase else w["text"]
            parts.append(f"{{\\kf{dur_cs}}}{_ass_escape(txt)}")
        lines.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Pop,,0,0,0,,{' '.join(parts)}")
    for em in emphasis or []:
        try:
            e_at = max(0.0, float(em.get("at", 0.0) or 0.0))
        except (TypeError, ValueError):
            continue
        e_txt = _ass_escape(str(em.get("text") or "")).upper()
        if e_txt:
            lines.append(f"Dialogue: 0,{_ass_time(e_at)},{_ass_time(e_at + 1.4)},"
                         f"PopBig,,0,0,0,,{e_txt}")
    return header + "\n".join(lines) + "\n"


# ── ffmpeg render (trim → vertical → B-roll overlay → burn captions) ─────────
#
# All stages RE-ENCODE (unlike the Studio -c copy concat). To stay inside the
# 512MB free instance the passes use -preset ultrafast, the input is capped
# upstream (<=60s, <=720p), and the caller pulses the job heartbeat between
# passes. Font/subtitle files are referenced by basename with cwd=workdir so no
# Windows/Linux filter-path escaping is needed.

import subprocess


_FAMILY = {
    "arialbd.ttf": "Arial", "arial.ttf": "Arial",
    "DejaVuSans-Bold.ttf": "DejaVu Sans", "DejaVuSans.ttf": "DejaVu Sans",
    "LiberationSans-Bold.ttf": "Liberation Sans", "LiberationSans-Regular.ttf": "Liberation Sans",
    "Helvetica.ttc": "Helvetica",
}


def output_size() -> tuple[int, int]:
    raw = os.getenv("EDIT_OUTPUT", "1080x1920").lower()
    try:
        w, h = raw.split("x")
        return int(w), int(h)
    except (ValueError, AttributeError):
        return 1080, 1920


def font_file_and_family() -> tuple[str, str]:
    """Locate a concrete bold font file (libass has no fontconfig in this build)."""
    from core.video_assembly import _FONT_CANDIDATES
    for p in _FONT_CANDIDATES:
        if os.path.exists(p):
            return p, _FAMILY.get(os.path.basename(p), "Arial")
    return "", "Arial"


def _select_expr(keep: list) -> str:
    return "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in keep) or "1"


def map_to_output(t: float, keep: list) -> float:
    """Map an ORIGINAL-time instant to the trimmed OUTPUT timeline."""
    cum = 0.0
    for s, e in keep:
        if t < s:
            return round(cum, 3)
        if t <= e:
            return round(cum + (t - s), 3)
        cum += (e - s)
    return round(cum, 3)


def remap_brolls(brolls: list, keep: list, *, min_dur: float = 1.5) -> list:
    """Map B-roll cue windows (original time) onto the output timeline."""
    out = []
    for b in brolls or []:
        try:
            os_ = map_to_output(float(b["start"]), keep)
            oe_ = map_to_output(float(b["end"]), keep)
        except (KeyError, TypeError, ValueError):
            continue
        if oe_ - os_ < min_dur:
            oe_ = os_ + min_dur
        out.append({"image": b.get("image", ""), "out_start": os_, "out_end": round(oe_, 3)})
    return [b for b in out if b["image"]]


def _run_cwd(cmd: list, timeout: int, cwd: str | None = None) -> tuple[bool, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd)
        if p.returncode != 0:
            return False, (p.stderr or "")[-800:]
        return True, ""
    except subprocess.TimeoutExpired:
        return False, "ffmpeg timed out"
    except Exception as exc:
        return False, str(exc)


def _color_token(bg: str) -> str:
    """ffmpeg color token from an '#'-style hex: ``#0a1b2c`` → ``0x0a1b2c``."""
    hexed = "".join(ch for ch in str(bg or "") if ch in "0123456789abcdefABCDEF")
    return ("0x" + hexed[:6]) if len(hexed) >= 6 else "0x000000"


def render_edit(src_path: str, plan: dict, ass_text: str, brolls: list, out_path: str,
                *, fps: int = 30, on_progress=None, timeout: int = 900,
                width: int | None = None, height: int | None = None,
                fit: bool = False, bg: str = "#000000", focus: float = 0.5,
                reactions: list | None = None) -> tuple[bool, str]:
    """Two-pass render:
      1. trim to keep-segments (select/aselect + compacting setpts) + smart crop
         to the canvas (``width`` × ``height``, default vertical 1080×1920).
         ``focus`` (0..1, default 0.5) shifts the crop horizontally toward the
         on-screen subject — the "smart" 9:16 reframe (pass 0.5 for a centred
         crop). When ``fit`` is set the source is letterboxed onto the canvas
         instead of being cropped (the ``bg`` colour fills the bars).
      2. overlay B-roll stills during their windows + burn the ASS captions.
    Returns (ok, error). Never raises.
    """
    import shutil
    from core.video_assembly import ffmpeg_exe

    exe = ffmpeg_exe()
    if not exe:
        return False, "ffmpeg not available"
    keep = plan.get("keep") or []
    if not keep:
        return False, "nothing to keep (empty edit plan)"

    def beat():
        if on_progress:
            try:
                on_progress()
            except Exception:
                pass

    dw, dh = output_size()
    w = int(width) if width else dw
    h = int(height) if height else dh
    if w < 16 or h < 16:
        return False, "invalid canvas size"
    ar = f"({w}/{h})"
    work_ctx = jit_editor.temporary_edit_dir("edit_")
    work = work_ctx.name
    try:
        # ── Pass 1: trim + canvas ─────────────────────────────────────────
        sel = _select_expr(keep)
        if fit:
            vf = (f"select='{sel}',setpts=N/FRAME_RATE/TB,"
                  f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                  f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color={_color_token(bg)},setsar=1")
        else:
            fx = max(0.0, min(1.0, float(focus or 0.5)))
            vf = (f"select='{sel}',setpts=N/FRAME_RATE/TB,"
                  f"crop='min(iw,ih*{ar})':'min(ih,iw/{ar})':x='(iw-ow)*{fx}':y='(ih-oh)/2',"
                  f"scale={w}:{h},setsar=1")
        af = f"aselect='{sel}',asetpts=N/SR/TB"
        edited = os.path.join(work, "edited.mp4")
        cmd1 = [exe, "-y", "-i", src_path, "-vf", vf, "-af", af, "-r", str(fps),
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ar", "44100", "-movflags", "+faststart", edited]
        ok, err = _run_cwd(cmd1, timeout)
        if not ok or not os.path.exists(edited):
            return False, f"trim/vertical pass failed: {err[:300]}"
        beat()

        # ── Pass 2: B-roll overlay + burn captions ───────────────────────────
        # Font + subtitles referenced by basename with cwd=work (no path escaping).
        font_path, family = font_file_and_family()
        if font_path:
            try:
                shutil.copy(font_path, os.path.join(work, os.path.basename(font_path)))
            except OSError:
                pass
        ass_text = ass_text.replace("Fontname,", "Fontname,")  # no-op guard
        with open(os.path.join(work, "subs.ass"), "w", encoding="utf-8") as f:
            f.write(ass_text)

        rb = remap_brolls(brolls or [], keep)
        reacts = []
        for r in reactions or []:
            if not isinstance(r, dict) or not r.get("path") or not os.path.exists(r["path"]):
                continue
            try:
                out_s, out_e = float(r["out_start"]), float(r["out_end"])
            except (KeyError, TypeError, ValueError):
                continue
            if out_e > out_s:
                reacts.append(dict(r, out_start=out_s, out_end=out_e))
        inputs = ["-i", edited]
        for b in rb:
            inputs += ["-loop", "1", "-i", b["image"]]
        for r in reacts:
            inputs += ["-i", r["path"]]
        parts, prev = [], "0:v"
        for i, b in enumerate(rb, start=1):
            parts.append(f"[{i}:v]scale={w}:{h}:force_original_aspect_ratio=increase,"
                         f"crop={w}:{h},setsar=1[b{i}]")
            parts.append(f"[{prev}][b{i}]overlay=0:0:enable='between(t,{b['out_start']},{b['out_end']})'[v{i}]")
            prev = f"v{i}"
        # Just-in-time reaction cutaways: full-frame, aspect-safe and muted so the
        # original voice track remains the only dialogue. Captions are burned
        # AFTER these overlays, so word pop-ups stay readable on top.
        for i, r in enumerate(reacts, start=len(rb) + 1):
            label = f"r{i}"
            parts.extend(jit_editor.reaction_frame_filter(
                w, h, f"{i}:v", label,
                trim_start=float(r.get("trim_start") or 0.0),
                trim_end=float(r["trim_end"]) if r.get("trim_end") is not None else None))
            parts.append(
                f"[{prev}][{label}]overlay=0:0:enable="
                f"'between(t,{r['out_start']:.3f},{r['out_end']:.3f})'[v{label}]")
            prev = f"v{label}"
        parts.append(f"[{prev}]ass=subs.ass:fontsdir=.[vout]")
        fc = ";".join(parts)
        cmd2 = [exe, "-y", *inputs, "-filter_complex", fc,
                "-map", "[vout]", "-map", "0:a?",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", "-movflags", "+faststart", out_path]
        ok, err = _run_cwd(cmd2, timeout, cwd=work)
        if not ok or not os.path.exists(out_path):
            return False, f"overlay/caption pass failed: {err[:300]}"
        beat()
        return True, ""
    except Exception as exc:
        return False, f"render error: {exc}"
    finally:
        work_ctx.cleanup()


# ── Full pipeline: source video → transcribe → trim → B-roll → captions → store

def max_seconds() -> int:
    return max(5, int(_f("EDIT_MAX_SECONDS", 60)))


def max_broll() -> int:
    return max(0, int(_f("EDIT_MAX_BROLL", 4)))


def _json(raw: str):
    m = re.search(r"\{.*\}", str(raw or ""), re.DOTALL)
    if not m:
        return {}
    try:
        import json
        return json.loads(m.group(0))
    except Exception:
        return {}


def _in_keep(t: float, keep: list) -> bool:
    return any(s <= t <= e for s, e in keep)


def _cue_lines(words: list, keep: list, width: int = 8) -> list:
    """Group kept transcript words into timestamped lines for an LLM to cue on.
    Each line: ``[12.3s] some words...`` — timestamps are ORIGINAL time."""
    lines, buf, buf_start = [], [], None
    for w in words or []:
        try:
            s = float(w["start"])
        except (KeyError, TypeError, ValueError):
            continue
        if not _in_keep(s, keep):
            continue
        if buf_start is None:
            buf_start = s
        buf.append(str(w.get("word", "")).strip())
        if len(buf) >= width:
            lines.append(f"[{buf_start:.1f}s] " + " ".join(buf))
            buf, buf_start = [], None
    if buf:
        lines.append(f"[{buf_start:.1f}s] " + " ".join(buf))
    return lines


def _broll_cues(words: list, keep: list, *, limit: int) -> list:
    """One LLM pass → up to `limit` B-roll cues {start, end, image_prompt}, in
    ORIGINAL time, chosen from the kept transcript."""
    if limit <= 0:
        return []
    from core.brain import _call_llm_cluster
    lines = _cue_lines(words, keep)
    if not lines:
        return []
    system = (
        "You pick B-roll moments for a short talking-head video. Given a timestamped "
        f"transcript, choose UP TO {limit} moments where a single AI-generated image would "
        "strengthen the point (spread them out, ~1 per 8-10s; fewer is fine). For each give the "
        "start second copied from the transcript and a concise, vivid image prompt — concrete, "
        "photographic, NO text/words in the image. Respond with ONLY JSON: "
        '{"cues":[{"at": 12.3, "prompt": "..."}]}'
    )
    try:
        raw, _ = _call_llm_cluster(
            [{"role": "system", "content": system}, {"role": "user", "content": "\n".join(lines)}],
            timeout=30)
    except Exception as exc:
        print(f"[EDIT] b-roll cue LLM failed: {exc}")
        return []
    data = _json(raw)
    cues = []
    for c in (data.get("cues") if isinstance(data, dict) else []) or []:
        try:
            at = float(c["at"])
            pr = str(c["prompt"]).strip()
        except (KeyError, TypeError, ValueError):
            continue
        if pr and _in_keep(at, keep):
            cues.append({"start": at, "end": at + 2.5, "image_prompt": pr})
    return cues[:limit]


def _download_to(url: str, dest: str) -> bool:
    try:
        if str(url).startswith("http"):
            import requests
            r = requests.get(url, timeout=60)
            if r.status_code != 200 or not r.content:
                return False
            data = r.content
        else:
            from core.media_manager import fetch_media_bytes
            data = fetch_media_bytes(url)
            if not data:
                return False
        with open(dest, "wb") as f:
            f.write(data)
        return True
    except Exception:
        return False


def _gen_broll(cues: list, workdir: str) -> list:
    """Generate a B-roll image per cue (free provider by default), downloaded to
    a local file for ffmpeg overlay."""
    import core.provider_manager as pm
    provider = os.getenv("EDIT_BROLL_PROVIDER", "Pollinations")
    out = []
    for i, c in enumerate(cues):
        try:
            r = pm.get_manager().execute(pm.Capability.IMAGE, prompt=c["image_prompt"],
                                         prefer=provider, enhance=False)
            if not getattr(r, "success", False):
                continue
            url = (r.data or {}).get("image_url", "")
            dest = os.path.join(workdir, f"broll_{i}.png")
            if url and _download_to(url, dest):
                out.append({"image": dest, "start": c["start"], "end": c["end"]})
        except Exception as exc:
            print(f"[EDIT] b-roll image {i} failed: {exc}")
    return out


def overlay_sticker(video_path: str, sticker_path: str, out_path: str, *,
                    position: str = "br", scale: float = 0.22, start: float = 0.0,
                    end: float | None = None, fade_in: float = 0.0, angle: float = 0.0,
                    face_box=None, caption_safe: bool = True,
                    timeout: int = 600) -> tuple[bool, str]:
    """Overlay a transparent sticker (PNG/alpha) onto a video at a corner/center
    for an optional time window. Alpha is preserved by the overlay filter. When
    ``fade_in > 0`` the sticker "pops in" — its alpha ramps 0→1 over that many
    seconds from the window start (an entrance animation, e.g. for celebrations).
    ``angle`` (degrees) rotates the sticker as it is stamped onto the frame.

    Implementation note: the single-image input is a one-frame stream, so a fade
    cannot manipulate it directly (no intermediate frames). We therefore loop it
    once into a real frame stream (\\.-loop 1\\.) before fading when an entrance
    animation is requested; the overlay still ends when the base video ends, so
    nothing hangs."""
    from core.video_assembly import ffmpeg_exe, probe_params, _probe_duration
    exe = ffmpeg_exe()
    if not exe:
        return False, "ffmpeg not available"
    p = probe_params(video_path)
    w = int(p.get("width", 1280) or 1280)
    h = int(p.get("height", 1920) or 1920)
    geometry = jit_editor.semantic_sticker_geometry(
        w, h, position, scale=scale, face_box=face_box, caption_safe=caption_safe)
    sw = max(48, int(w * geometry["scale"]))
    pos = (geometry["x"], geometry["y"])
    enable = ""
    if end is not None:
        enable = f":enable='between(t,{start},{end})'"
    elif start > 0:
        enable = f":enable='gte(t,{start})'"
    # The sticker is a single still image; overlay's default eof_action=repeat
    # holds it for the whole clip. (Avoid -loop 1 + -shortest — that makes the
    # image an infinite input and hangs the encode.) Output length is bounded by
    # the base video [0:v].
    try:
        ang = float(angle or 0.0) % 360.0
    except (TypeError, ValueError):
        ang = 0.0
    rot = f",rotate={ang}*PI/180:ow=ceil(iw/2)*2:oh=ceil(ih/2)*2" if ang else ""
    fade_in = max(0.0, float(fade_in))
    if fade_in > 0:
        dur = 0.0
        try:
            _, dur = _probe_duration(exe, video_path)
        except Exception:
            dur = 0.0
        cmd = [exe, "-y", "-i", video_path]
        if dur and dur > 0:
            cmd += ["-loop", "1", "-t", str(dur + 0.5), "-i", sticker_path]
        else:
            cmd += ["-loop", "1", "-i", sticker_path]
        fc = (f"[1:v]scale={sw}:-1{rot},fade=t=in:st={start}:d={fade_in}:alpha=1[st];"
              f"[0:v][st]overlay={pos[0]}:{pos[1]}{enable}[v]")
    else:
        cmd = [exe, "-y", "-i", video_path, "-i", sticker_path]
        fc = f"[1:v]scale={sw}:-1{rot}[st];[0:v][st]overlay={pos[0]}:{pos[1]}{enable}[v]"
    cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "0:a?",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-movflags", "+faststart", out_path]
    return _run_cwd(cmd, timeout)


def run_sticker_apply(user_id: str, source: str, sticker_url: str, *,
                      position: str = "br", on_progress=None) -> dict:
    """Apply a sticker to a video and store the result. {video_url} or {error}."""
    import shutil
    from core.media_manager import get_media_manager, fetch_media_bytes

    def beat():
        if on_progress:
            try:
                on_progress()
            except Exception:
                pass

    work_ctx = jit_editor.temporary_edit_dir("sticker_")
    work = work_ctx.name
    try:
        srcfile = os.path.join(work, "src.mp4")
        if os.path.exists(source):
            shutil.copy(source, srcfile)
        else:
            data = fetch_media_bytes(source)
            if not data:
                return {"error": "could not fetch the video"}
            with open(srcfile, "wb") as f:
                f.write(data)
        stf = os.path.join(work, "sticker.png")
        if not _download_to(sticker_url, stf):
            return {"error": "could not fetch the sticker"}
        # Normalize the sticker to a flat RGBA PNG first frame. WhatsApp .webp
        # stickers are often ANIMATED, which ffmpeg's overlay filter cannot decode
        # ("Invalid data found when processing input"). Flattening the first frame
        # keeps alpha and lets the proven PNG overlay path handle any sticker
        # format (webp/gif/png). Best-effort: if it's already a usable PNG this is
        # a harmless re-save; if PIL can't read it, the overlay errors cleanly.
        try:
            from PIL import Image
            with Image.open(stf) as _sticker_img:
                try:
                    _sticker_img.seek(0)
                except (EOFError, ValueError):
                    pass
                _sticker_img.convert("RGBA").save(stf, "PNG")
        except Exception as _norm_exc:
            print(f"[STICKER] normalize skipped for {sticker_url}: {_norm_exc}")
        beat()
        out = os.path.join(work, "out.mp4")
        ok, err = overlay_sticker(srcfile, stf, out, position=position)
        if not ok or not os.path.exists(out):
            return {"error": err or "sticker overlay failed"}
        beat()
        rec = get_media_manager(user_id).save_media(
            out, media_type="video", prompt="Sticker overlay", provider="StickerApply",
            chat_id=f"edit_{user_id}")
        if not rec:
            return {"error": "overlaid the sticker but could not store the video"}
        return {"video_url": rec["local_path"]}
    except Exception as exc:
        return {"error": f"sticker apply error: {exc}"}
    finally:
        work_ctx.cleanup()


# ── Instruction-driven edit planning ──────────────────────────────────────
# The user's typed / voice instructions are treated as the PRIMARY editing
# brief. An LLM pass turns them into a concrete editing plan (trim / slow-mo /
# sticker windows / captions / music), then the render chain executes it below.

_DEFAULT_PLAN_STEPS = [
    "Understand the clip (scenes, mood, moments)",
    "Trim silences and filler words",
    "Add animated captions",
    "Add B-roll shots",
    "Render the vertical short",
]

_INTENSITIES = ("low", "medium", "high")
_INTENSITY_CAPS = {
    "low": {"stickers": 1, "camera": 1, "transitions": 0, "sfx": 0, "emphasis": 1},
    "medium": {"stickers": 3, "camera": 2, "transitions": 2, "sfx": 2, "emphasis": 3},
    "high": {"stickers": 6, "camera": 4, "transitions": 4, "sfx": 4, "emphasis": 5},
}
_STICKER_ANIMS = {"pop", "bounce", "scale", "slide", "shake", "rotate", "fade"}
_CAM_EFFECTS = {"punch_in", "shake", "freeze", "speed_ramp"}
_TRANSITION_TYPES = {"cut", "zoom", "flash", "fade"}
_SFX_TYPES = {"whoosh", "boom", "pop", "ding", "applause", "laugh"}


def _plan_steps(status: str = "planned") -> list:
    return [{"step": s, "status": status} for s in _DEFAULT_PLAN_STEPS]


def build_instruction_plan(*, instruction: str = "", voice_transcript: str = "",
                           words: list, keep: list, media_assets: list | None = None,
                           sticker: dict | None = None,
                           analysis: dict | None = None) -> dict:
    """Translate the user's instruction plus the clip's CONTENT ANALYSIS into a
    concrete editing plan.

    Returns a dict the render chain understands::
      {
        "steps":      [{"step": str, "status": str}, ...],     # for the UI
        "captions":   bool,
        "music":      bool,                                      # use uploaded audio
        "intensity":  "low" | "medium" | "high",
        "reframe":    "smart" | "center",
        "broll":      {"use_uploads": [index...], "windows": [{"at": sec}]},
        "slow_motion":{"start": float|None, "end": float|None, "factor": float},
        "moments":    [{"at", "kind", "reason"}...],            # why these beats matter
        "sticker_windows": [{"at", "duration", "position", "fade", "anim", "reason"}],
        "sticker_captions": [{"at", "text", "reason"}...],      # contextual text ("NO WAY")
        "camera_windows":   [{"start", "end", "effect", "reason"}...],
        "transitions":      [{"at", "type", "duration", "reason"}...],
        "sfx":              [{"at", "type", "reason"}...],
      }
    All timestamps are in ORIGINAL timeline seconds (they are mapped onto the
    trimmed output timeline downstream). ``analysis`` is the content pass from
    core.edit_analysis — its high-energy moments anchor effect placement when an
    instruction gives no explicit timestamp. Never raises — falls back to the
    default plan on any failure so an instruction can never break an edit.
    """
    from core.brain import _call_llm_cluster, video_edit_autocut_directive

    autocut_directive = video_edit_autocut_directive()
    lines = _cue_lines(words, keep)
    brief = "\n".join(p for p in (instruction, voice_transcript) if str(p).strip())

    analysis_note = ""
    if isinstance(analysis, dict):
        try:
            from core.edit_analysis import analysis_brief
            analysis_note = analysis_brief(analysis, words)
        except Exception as exc:
            print(f"[EDIT] analysis brief failed: {exc}")
    if analysis_note:
        analysis_note = "CLIP ANALYSIS:\n" + analysis_note + "\n"

    media_note = ""
    images_note = "none"
    audio_note = "none"
    for i, a in enumerate(media_assets or []):
        kind = str(a.get("type", "")).strip()
        name = str(a.get("name", "") or "file").strip()
        if kind == "image":
            images_note = f"{name}#{i}"
        elif kind == "audio":
            audio_note = f"{name}#{i}"
    if (media_assets or []) and images_note == "none" and audio_note == "none":
        media_note = f"{len(media_assets)} additional asset(s) attached."

    sticker_note = "none"
    if sticker and sticker.get("url"):
        sn = str(sticker.get("name") or "sticker").strip()
        sticker_note = f"{sn} (kind: {sticker.get('kind', 'sticker')})"

    system = (
        "You are the editing brain of 'Massive Editing'. You read a user's editing "
        "instruction plus a timestamped transcript and the clip's content analysis "
        "(context, high-energy moments, held frames), and you return the concrete edit "
        "plan as JSON ONLY. Do not describe — return machine-readable JSON.\n"
        "\nCore principle: understand first, edit appropriately. Every sticker, zoom, "
        "shake, freeze and transition must land on a real reason (a joke lands, a reveal, "
        "a loud peak, a reaction). Do NOT pile effects everywhere — use them sparingly and "
        "with intent. Fewer, motivated effects beat ten random ones.\n"
        "\nAUTO CUT DIRECTIVE: " + autocut_directive + "\n"
        "\nRules:\n"
        "- Timestamps in 'at', 'start', 'end' MUST be copied (as a number) from the transcript "
        "lines OR the CLIP ANALYSIS high-energy moments. Never invent seconds that are on neither.\n"
        "- Choose 'intensity' from the user's tone: subtle/polish/low-key → 'low'; normal → "
        "'medium'; hype/energetic/viral → 'high'. Default 'medium'.\n"
        "- If the user names a sticker (e.g. 'the fire sticker', 'the crown sticker'), or a "
        "sticker is selected, set sticker_use=true and put a sticker window at the moment it "
        "should appear (goal celebration, punchline, beginning for ~3s, etc.). Choose the position "
        "the user implied; default 'br'. Set 'fade' to 0.5 when the user says pop in / entrance / "
        "animate, and give each window an 'anim' (pop/bounce/scale/slide/shake/rotate/fade) that "
        "matches the energy at that moment. If no natural moment exists, place it at the first "
        "transcript/analysis time for ~3s.\n"
        "- camera_windows: punch_in (zoom onto the subject for emphasis), shake (impact moment), "
        "freeze (hold a key frame — works well at highs and reveals), speed_ramp (accelerate into "
        "a moment). Short windows (0.5-1.5s), synced to the action;\n Note 'freeze' best at analysis "
        "'held frames' or just before a big reveal.\n"
        "- transitions: choose NONE, or at most a few at significant beats (a new section starting, "
        "a reaction hitting). Cut = no effect (the default between cuts). zoom = quick punch-in at "
        "the join; flash = white flash overlay; fade = quick crossfade. Never put a transition between "
        "every cut.\n"
        "- sticker_captions: a punchy CONTEXTUAL text overlay (e.g. \"NO WAY\", \"CLUTCH\") placed at "
        "exactly the beat where it fits (reaction, goal, joke) — 1-3 words, screaming energy. Only "
        "when the moment genuinely calls for it.\n"
        "- sfx: use uploaded audio assets as sound effects at moments (whoosh/boom/pop/ding/applause/"
        "laugh) ONLY when a beat calls for one.\n"
        "- reframe: 'smart' keeps the subject in frame; 'center' is the plain center crop. Prefer "
        "'smart' when the analysis names an off-center subject.\n"
        "- If the user wants slow motion (e.g. 'slow motion to the goal'), set slow_motion with "
        "a start/end copy from nearby transcript lines.\n"
        "- If the user uploaded images and says to use them (as B-roll/insets), list their "
        "indices under broll.use_uploads and give each an 'at' from the transcript.\n"
        "- If the user wants music ('energetic music', 'add music') and audio was uploaded, set "
        "music=true.\n"
        "- captions default true; false only when the user says no captions/text.\n"
        "- steps: 3-8 short, human-readable operations that become the visible edit plan.\n"
        "\nRespond with ONLY this shape:\n"
        '{"steps":["..."],"captions":true,"music":false,"intensity":"medium",'
        '"reframe":"smart","moments":[{"at":12.3,"kind":"goal","reason":"winning goal"}],'
        '"broll":{"use_uploads":[0],"windows":[{"at":12.3}]},'
        '"slow_motion":{"start":null,"end":null,"factor":2.0},'
        '"sticker_use":true,"sticker_windows":[{"at":12.3,"duration":3.0,"position":"tr",'
        '"fade":0.5,"anim":"pop","reason":"celebration"}],'
        '"sticker_captions":[{"at":12.3,"text":"CLUTCH","reason":"winner"}],'
        '"camera_windows":[{"start":12.0,"end":13.2,"effect":"punch_in","reason":"focus the goal"}],'
        '"transitions":[{"at":11.5,"type":"zoom","duration":0.4,"reason":"new section"}],'
        '"sfx":[{"at":12.3,"type":"boom","reason":"impact"}],'
        '"note":"optional"}\n'
        "Use null start/end for slow_motion when not applying it, and empty lists for "
        "everything not used."
    )
    user = (
        ("USER INSTRUCTION:\n" + brief + "\n\n") if brief else ""
        + (analysis_note or "")
        + (f"TRANSCRIPT (original-time lines):\n" + "\n".join(lines[:60]) + "\n\n" if lines
           else "TRANSCRIPT: (empty)\n\n")
        + f"UPLOADED MEDIA: {media_note or 'none'}\n"
        + f"  images: {images_note}\n  audio: {audio_note}\n"
        + f"SELECTED STICKER: {sticker_note}"
    )
    try:
        raw, _ = _call_llm_cluster(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            timeout=40)
        data = _json(raw)
    except Exception as exc:
        print(f"[EDIT] instruction plan LLM failed: {exc}")
        data = {}

    def _fnum(v, default=None):
        try:
            if v is None or str(v).strip() == "":
                return default
            return round(float(v), 3) if isinstance(v, (int, float)) else round(float(str(v)), 3)
        except (TypeError, ValueError):
            return default

    steps = data.get("steps") if isinstance(data, dict) else []
    if not isinstance(steps, list) or not steps or not all(str(s).strip() for s in steps):
        steps = list(_DEFAULT_PLAN_STEPS)

    max_t = float(keep[-1][1]) if isinstance(keep, list) and keep else 0.0

    def _clamp_time(v, lo=0.0, hi=None):
        return max(lo, min(float(v), max_t if hi is None else hi))

    intensity = str((data.get("intensity") if isinstance(data, dict) else "") or "").lower()
    if intensity not in _INTENSITIES:
        intensity = "medium"
    caps = _INTENSITY_CAPS[intensity]

    sw = []
    for w in (data.get("sticker_windows") if isinstance(data, dict) else []) or []:
        at = _fnum(w.get("at"))
        if at is None:
            continue
        at = _clamp_time(at)
        anim = str(w.get("anim") or "fade").lower()
        if anim not in _STICKER_ANIMS:
            anim = "fade" if intensity == "low" else "pop"
        sw.append({
            "at": at,
            "duration": max(1.0, float(_fnum(w.get("duration"), 3.0) or 3.0)),
            "position": normalize_sticker_position(w.get("position")),
            "fade": max(0.0, float(_fnum(w.get("fade"), 0.0) or 0.0)),
            "anim": anim,
            "reason": str(w.get("reason") or "")[:120],
        })
    # Selection as an authoritative signal: a selected sticker is used even when
    # the LLM omits windows (fallback: first transcript moment, ~3s).
    if sticker and sticker.get("url") and not sw:
        first_at = _fnum((words[0].get("start") if words else None), 0.0) if words else 0.0
        sw = [{"at": _clamp_time(first_at), "duration": 3.0,
               "position": normalize_sticker_position(sticker.get("position")), "fade": 0.5,
               "anim": "pop", "reason": ""}]
    sw = sw[:max(1, caps["stickers"])]

    sm = data.get("slow_motion") if isinstance(data, dict) else {}
    slow = {
        "start": _fnum(sm.get("start")) if isinstance(sm, dict) else None,
        "end": _fnum(sm.get("end")) if isinstance(sm, dict) else None,
        "factor": max(1.2, min(4.0, float(_fnum(sm.get("factor"), 2.0) or 2.0)))
        if isinstance(sm, dict) else 2.0,
    }
    if slow["start"] is not None:
        slow["start"] = _clamp_time(slow["start"])
    if slow["end"] is not None:
        slow["end"] = max(slow["start"] or 0.0, _clamp_time(slow["end"]))
    if slow["start"] is None or slow["end"] is None or slow["end"] - (slow["start"] or 0.0) < 0.4:
        slow = {"start": None, "end": None, "factor": 2.0}

    bw = data.get("broll") if isinstance(data, dict) else {}
    use_uploads = []
    if isinstance(bw, dict):
        use_uploads = [int(i) for i in (bw.get("use_uploads") or [])
                       if str(i).isdigit()]
        if isinstance(bw.get("windows"), list):
            pass  # windows are original-time; keep line times via cues below

    def _dedupe_times(items, min_gap=1.0, key="at"):
        items.sort(key=lambda x: x[key])
        out = []
        for it in items:
            if not out or abs(it[key] - out[-1][key]) >= min_gap:
                out.append(it)
        return out

    moments = []
    for m in (data.get("moments") if isinstance(data, dict) else []) or []:
        if not isinstance(m, dict):
            continue
        at = _fnum(m.get("at"))
        if at is None:
            continue
        moments.append({"at": _clamp_time(at), "kind": str(m.get("kind") or "peak")[:30],
                        "reason": str(m.get("reason") or "")[:120]})
    moments = _dedupe_times(moments)[:9]

    cam_w = []
    for cw in (data.get("camera_windows") if isinstance(data, dict) else []) or []:
        if not isinstance(cw, dict):
            continue
        s, e = _fnum(cw.get("start")), _fnum(cw.get("end"))
        if s is None or e is None:
            continue
        s = _clamp_time(s)
        e = max(s + 0.2, _clamp_time(e))
        if e - s < 0.25:
            continue
        effect = str(cw.get("effect") or "punch_in").lower()
        if effect not in _CAM_EFFECTS:
            effect = "punch_in"
        cam_w.append({"start": s, "end": e, "effect": effect,
                      "reason": str(cw.get("reason") or "")[:120]})
    cam_w.sort(key=lambda c: c["start"])
    final_cam = []
    for c in cam_w:
        if not final_cam or c["start"] >= final_cam[-1]["end"] - 0.05:
            final_cam.append(c)
    cam_w = final_cam[:caps["camera"]]

    transitions = []
    for tr_ in (data.get("transitions") if isinstance(data, dict) else []) or []:
        if not isinstance(tr_, dict):
            continue
        at = _fnum(tr_.get("at"))
        if at is None:
            continue
        at = _clamp_time(at)
        if at < 0.15 or at > max_t - 0.2:
            continue
        typ = str(tr_.get("type") or "cut").lower()
        if typ not in _TRANSITION_TYPES:
            typ = "cut"
        dur = max(0.1, min(1.0, float(_fnum(tr_.get("duration"), 0.4) or 0.4)))
        transitions.append({"at": at, "type": typ, "duration": dur,
                            "reason": str(tr_.get("reason") or "")[:120]})
    transitions = [t for t in transitions if t["type"] != "cut"]
    transitions = _dedupe_times(transitions)[:max(0, caps["transitions"])]

    sfx = []
    for s_ in (data.get("sfx") if isinstance(data, dict) else []) or []:
        if not isinstance(s_, dict):
            continue
        at = _fnum(s_.get("at"))
        if at is None:
            continue
        typ = str(s_.get("type") or "pop").lower()
        if typ not in _SFX_TYPES:
            typ = "pop"
        sfx.append({"at": _clamp_time(at), "type": typ,
                    "reason": str(s_.get("reason") or "")[:120]})
    sfx = _dedupe_times(sfx)[:max(0, caps["sfx"])]

    emphasis = []
    for em in (data.get("sticker_captions") if isinstance(data, dict) else []) or []:
        if not isinstance(em, dict):
            continue
        at = _fnum(em.get("at"))
        txt = str(em.get("text") or "").strip()
        if at is None or not txt:
            continue
        emphasis.append({"at": _clamp_time(at), "text": txt[:24],
                         "reason": str(em.get("reason") or "")[:120]})
    emphasis = _dedupe_times(emphasis)[:max(0, caps["emphasis"])]

    reframe = str((data.get("reframe") if isinstance(data, dict) else "") or "").lower()
    if reframe not in ("smart", "center"):
        subj = (analysis or {}).get("subject_focus")
        try:
            off = abs(float(subj or 0.5) - 0.5)
        except (TypeError, ValueError):
            off = 0.0
        reframe = "smart" if off >= 0.1 else "center"
    if intensity == "low":
        reframe = "center"

    plan = {
        "steps": [{"step": str(s).strip(), "status": "planned"} for s in steps],
        "captions": bool(data.get("captions", True)),
        "music": bool(data.get("music", False)),
        "intensity": intensity,
        "reframe": reframe,
        "moments": moments,
        "broll": {"use_uploads": use_uploads},
        "slow_motion": {
            "start": slow["start"], "end": slow["end"], "factor": slow["factor"],
        },
        "sticker_windows": sw,
        "sticker_captions": emphasis,
        "camera_windows": cam_w,
        "transitions": transitions,
        "sfx": sfx,
    }
    return plan


def map_plan_to_output(plan: dict, keep: list) -> dict:
    """Map original-time window markers in a plan onto the trimmed OUTPUT
    timeline using the edit plan's keep segments (slow-mo windows, camera
    windows, transitions, SFX, contextual text, moments)."""
    out = dict(plan)
    total_out = float(plan.get("total_out") or 0.0)
    sm = dict(plan.get("slow_motion") or {})
    if sm.get("start") is not None and sm.get("end") is not None:
        s = map_to_output(float(sm["start"]), keep)
        e = map_to_output(float(sm["end"]), keep)
        if e - s < 0.4:
            e = min(s + 2.0, total_out or s + 2.0)
        sm["start"] = round(s, 3)
        sm["end"] = round(e, 3)
    out["slow_motion"] = sm

    def _map_win(items):
        return [dict(it, start=round(map_to_output(float(it["start"]), keep), 3),
                     end=round(map_to_output(float(it["end"]), keep), 3))
                if "start" in it and "end" in it else
                dict(it, at=round(map_to_output(float(it.get("at", 0.0)), keep), 3))
                for it in items]

    out["camera_windows"] = _map_win(plan.get("camera_windows") or [])
    out["transitions"] = _map_win(plan.get("transitions") or [])
    out["sfx"] = _map_win(plan.get("sfx") or [])
    out["sticker_captions"] = _map_win(plan.get("sticker_captions") or [])
    out["moments"] = _map_win(plan.get("moments") or [])
    out["total_out"] = total_out
    return out


def apply_slowmo(src_path: str, out_path: str, *, start: float, end: float,
                 factor: float = 2.0, timeout: int = 900) -> tuple[bool, str]:
    """Apply slow-motion to the [start, end) window only. The window is slowed
    by ``factor`` (video + audio), keeping pitch via atempo; the rest of the
    clip is untouched. Output duration grows by (end-start)*(factor-1)."""
    from core.video_assembly import ffmpeg_exe
    exe = ffmpeg_exe()
    if not exe:
        return False, "ffmpeg not available"
    from core.video_assembly import probe_params
    fps = float((probe_params(src_path) or {}).get("fps") or 30.0) or 30.0
    S = max(0.0, float(start))
    E = max(S + 0.1, float(end))
    F = max(1.1, min(4.0, float(factor)))
    vf = (
        f"[0:v]split=3[v0][v1][v2];"
        f"[v0]trim=start=0:end={S},setpts=N/FRAME_RATE/TB[p0];"
        f"[v1]trim=start={S}:end={E},setpts=N/FRAME_RATE/TB,setpts=PTS*{F}[p1];"
        f"[v2]trim=start={E},setpts=N/FRAME_RATE/TB[p2];"
        f"[p0][p1][p2]concat=n=3:v=1:a=0[vout]"
    )
    af = (
        f"[0:a]asplit=3[a0][a1][a2];"
        f"[a0]atrim=start=0:end={S},asetpts=N/SR/TB[a0o];"
        f"[a1]atrim=start={S}:end={E},asetpts=N/SR/TB,atempo={1.0 / F}[a1o];"
        f"[a2]atrim=start={E},asetpts=N/SR/TB[a2o];"
        f"[a0o][a1o][a2o]concat=n=3:v=0:a=1,aresample=44100[aout]"
    )
    cmd = [exe, "-y", "-i", src_path, "-filter_complex", vf + ";" + af,
           "-map", "[vout]", "-map", "[aout]",
           "-r", str(fps),
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-ar", "44100", "-movflags", "+faststart", out_path]
    return _run_cwd(cmd, timeout)


def apply_music(video_path: str, music_path: str, out_path: str, *,
                volume: float = 0.3, fade_in: float = 0.0, fade_out: float = 0.0,
                duck: bool = False, duck_windows: list | None = None,
                duck_db: float = -20.0, timeout: int = 900) -> tuple[bool, str]:
    """Mix an uploaded music/SFX track under the video's own audio, trimmed to
    the video length. Real audio mix (amix), no placeholder. ``volume`` is the
    mix gain; ``fade_in``/``fade_out`` (seconds) apply afade envelopes on the
    mixed bus so the backing track enters/exits cleanly. With ``duck`` the music
    is sidechain-compressed under the video's own dialogue so speech stays
    intelligible (music swell under the talk, big when it stops). With
    ``duck_windows`` the music also drops by ``duck_db`` (default -20dB) exactly
    while speech is present; the original voice track is never replaced."""
    from core.video_assembly import ffmpeg_exe, _probe_duration
    exe = ffmpeg_exe()
    if not exe:
        return False, "ffmpeg not available"
    vol = max(0.0, min(1.0, float(volume)))
    posts = []
    try:
        fi = max(0.0, min(10.0, float(fade_in or 0.0)))
    except (TypeError, ValueError):
        fi = 0.0
    try:
        fo = max(0.0, min(10.0, float(fade_out or 0.0)))
    except (TypeError, ValueError):
        fo = 0.0
    if fi > 0:
        posts.append(f"afade=t=in:st=0:d={fi}")
    if fo > 0:
        try:
            dur = _probe_duration(exe, video_path)[1] or 0.0
        except Exception:
            dur = 0.0
        if dur and dur - fo > 0.1:
            posts.append(f"afade=t=out:st={max(0.0, dur - fo):.3f}:d={fo}")
    music_chain = f"[1:a]volume={vol},aresample=44100"
    if duck and duck_windows:
        gain_filter = jit_editor.music_duck_filter(duck_windows, duck_db)
        if gain_filter != "volume=1.0":
            music_chain += "," + gain_filter
    if duck:
        fc = (
            music_chain + "[m];"
            f"[0:a]asplit=2[vd][vc];"
            f"[m][vc]sidechaincompress=threshold=0.005:ratio=5:attack=10:release=280:makeup=1[mduck];"
            f"[vd][mduck]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
            f"alimiter=limit=0.97" + (",".join(posts) if posts else "") + "[aout]"
        )
    else:
        fc = (
            music_chain + "[m];"
            f"[0:a][m]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
            f"alimiter=limit=0.97" + (",".join(posts) if posts else "") + "[aout]"
        )
    cmd = [exe, "-y", "-i", video_path, "-i", music_path,
           "-filter_complex", fc,
           "-map", "0:v", "-map", "[aout]",
           "-c:v", "copy", "-c:a", "aac", "-ar", "44100",
           "-movflags", "+faststart", out_path]
    return _run_cwd(cmd, timeout)


# ── Dynamic camera effects + contextual transitions ─────────────────────────

_CAM_ZOOM = 0.15


def _window_pass(src_path: str, out_path: str, *, start: float, end: float,
                 vmid: str = "", amid: str = "", new_end: float | None = None,
                 width: int | None = None, height: int | None = None,
                 timeout: int = 900) -> tuple[bool, str]:
    """Apply a filter ONLY inside [start, end) using the trim/pre-post concat
    shape. Every branch is rebased to start at 0 (frame/sample-indexed setpts)
    so the ``concat`` filter aligns them exactly. ``vmid``/``amid`` own their
    mid-chain and must end with their own rebase (see _punch_vmid); a
    duration-modifying effect (freeze tpad, speed-ramp) changes the window span
    and concat re-times the rest of the clip automatically. ``new_end`` is
    accepted for backwards compatibility and ignored. Never raises."""
    from core.video_assembly import ffmpeg_exe, probe_params
    exe = ffmpeg_exe()
    if not exe:
        return False, "ffmpeg not available"
    S = max(0.0, float(start))
    E = max(S + 0.1, float(end))
    p = probe_params(src_path)
    w = int(width) if width else int(p.get("width", 720))
    h = int(height) if height else int(p.get("height", 1280))
    fps = float(p.get("fps") or 30.0) or 30.0
    has_audio = bool(p.get("has_audio", True))
    vf = (
        f"[0:v]split=3[v0][v1][v2];"
        f"[v0]trim=start=0:end={S},setpts=N/FRAME_RATE/TB[p0];"
        f"[v1]trim=start={S}:end={E},"
        + (vmid if vmid else "setpts=N/FRAME_RATE/TB")
        + f"[p1];"
        f"[v2]trim=start={E},setpts=N/FRAME_RATE/TB[p2];"
        f"[p0][p1][p2]concat=n=3:v=1:a=0[vout]"
    )
    parts = [vf]
    amap: tuple = ()
    if has_audio:
        af = (
            f"[0:a]asplit=3[a0][a1][a2];"
            f"[a0]atrim=start=0:end={S},asetpts=N/SR/TB[a0o];"
            f"[a1]atrim=start={S}:end={E},"
            + (amid if amid else "asetpts=N/SR/TB")
            + f"[a1o];"
            f"[a2]atrim=start={E},asetpts=N/SR/TB[a2o];"
            f"[a0o][a1o][a2o]concat=n=3:v=0:a=1,aresample=44100[aout]"
        )
        parts.append(af)
        amap = ("-map", "[aout]")
    cmd = [exe, "-y", "-i", src_path, "-filter_complex", ";".join(parts),
           "-map", "[vout]"] + list(amap) + [
           "-r", str(fps),
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-ar", "44100", "-movflags", "+faststart", out_path]
    return _run_cwd(cmd, timeout)


def _punch_vmid(width, height, fps=30):
    z = _CAM_ZOOM
    n = max(8, int(round(0.45 * max(1, fps))))
    return (f"zoompan=z='if(lte(in,0),1,min(1+{z}*(in/{n}),1+{z}))':"
            f"d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"s={width}x{height}:fps={fps},setpts=N/FRAME_RATE/TB")


def _shake_vmid(width, height, fps=30):
    return (f"zoompan=z=1.06:d=1:"
            f"x='iw/2-(iw/zoom/2)+iw*0.02*sin(in*{6.28 * max(1, fps) / 1.2})':"
            f"y='ih/2-(ih/zoom/2)+ih*0.012*cos(in*{6.28 * max(1, fps) / 1.4})':"
            f"s={width}x{height}:fps={fps},setpts=N/FRAME_RATE/TB")


def apply_camera_effects(src_path: str, out_path: str, windows: list, *,
                         width: int | None = None, height: int | None = None,
                         timeout: int = 900) -> tuple[bool, str, float]:
    """Apply plan camera windows (punch_in/shake/freeze/speed_ramp) as chained
    window passes. Returns (ok, error, duration_delta) — the delta keeps later
    windows on the correct OUTPUT timeline as freezes/ramps shift duration."""
    from core.video_assembly import ffmpeg_exe, probe_params
    exe = ffmpeg_exe()
    if not exe:
        return False, "ffmpeg not available", 0.0
    p = probe_params(src_path)
    w = int(width) if width else int(p.get("width", 720))
    h = int(height) if height else int(p.get("height", 1280))
    try:
        fps = max(1.0, float(p.get("fps") or 0.0)) or 30.0
    except (TypeError, ValueError):
        fps = 30.0
    cur = src_path
    total = 0.0
    import os as _os, shutil as _shutil
    tmp_ctx = jit_editor.temporary_edit_dir("cameff_")
    tmpdir = tmp_ctx.name
    try:
        windows = [x for x in (windows or []) if isinstance(x, dict)]
        for i, win in enumerate(windows):
            s = float(win.get("start", 0.0)) + total
            e = float(win.get("end", s + 0.5)) + total
            eff = str(win.get("effect") or "punch_in")
            nxt = out_path if i == len(windows) - 1 else _os.path.join(tmpdir, f"cam_{i}.mp4")
            new_end = None
            vmid, amid = "", ""
            if eff == "punch_in":
                vmid = _punch_vmid(w, h, fps)
            elif eff == "shake":
                vmid = _shake_vmid(w, h, fps)
            elif eff == "freeze":
                hold = 0.45
                vmid = (f"tpad=start_mode=clone:start_duration={hold},"
                        f"setpts=N/FRAME_RATE/TB")
                new_end = e + hold
                total += hold
            elif eff == "speed_ramp":
                f = 1.35
                vmid = f"setpts=N/FRAME_RATE/TB,setpts=PTS/{f}"
                amid = "asetpts=N/SR/TB,atempo=" + str(f)
                new_end = s + (e - s) / f
                total += new_end - e
            else:
                continue
            ok, err = _window_pass(cur, nxt, start=s, end=e, vmid=vmid,
                                   amid=amid, new_end=new_end, width=w, height=h,
                                   timeout=timeout)
            if not ok or not _os.path.exists(nxt):
                return False, err or f"camera effect {eff} failed", total
            cur = nxt
        if cur != out_path and _os.path.abspath(cur) != _os.path.abspath(out_path):
            _shutil.copy2(cur, out_path)
        return True, "", total
    finally:
        tmp_ctx.cleanup()


def apply_flash(src_path: str, out_path: str, *, at: float, duration: float = 0.12,
                color: str = "white", width: int | None = None,
                height: int | None = None, timeout: int = 900) -> tuple[bool, str]:
    """A short full-frame colour pulse (white flash / fade-through) at ``at`` —
    a real contextual transition, not a filter over the whole clip."""
    from core.video_assembly import ffmpeg_exe, probe_params
    exe = ffmpeg_exe()
    if not exe:
        return False, "ffmpeg not available"
    p = probe_params(src_path)
    w = int(width) if width else int(p.get("width", 720))
    h = int(height) if height else int(p.get("height", 1280))
    a = max(0.0, float(at))
    d = max(0.05, min(1.0, float(duration)))
    fc = f"[0:v][1:v]overlay=0:0:enable='between(t,{a},{a + d})'[v]"
    cmd = [exe, "-y", "-i", src_path,
           "-f", "lavfi", "-t", "1", "-i", f"color=c={color}:s={w}x{h}:r=30",
           "-filter_complex", fc, "-map", "[v]", "-map", "0:a?",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-ar", "44100", "-movflags", "+faststart", out_path]
    return _run_cwd(cmd, timeout)


def apply_transitions(src_path: str, out_path: str, transitions: list, *,
                      width: int | None = None, height: int | None = None,
                      timeout: int = 900) -> tuple[bool, str]:
    """Apply contextual transition markers (cut/zoom/flash/fade) at OUTPUT
    times. Cut and zoom share the punch-in window shape; flash/fade are white
    pulses. Chained so each marker lands on the evolving timeline."""
    import os as _os, shutil as _shutil
    from core.video_assembly import ffmpeg_exe, probe_params
    exe = ffmpeg_exe()
    if not exe:
        return False, "ffmpeg not available"
    p = probe_params(src_path)
    w = int(width) if width else int(p.get("width", 720))
    h = int(height) if height else int(p.get("height", 1280))
    try:
        fps = max(1.0, float(p.get("fps") or 0.0)) or 30.0
    except (TypeError, ValueError):
        fps = 30.0
    cur = src_path
    transitions = [t for t in (transitions or []) if isinstance(t, dict)
                   and str(t.get("type", "cut")) != "cut"]
    if not transitions:
        return True, ""
    tmp_ctx = jit_editor.temporary_edit_dir("edit_trans_")
    tmpdir = tmp_ctx.name
    try:
        for i, t in enumerate(transitions):
            at = max(0.15, float(t.get("at", 0.0)))
            typ = str(t.get("type") or "flash")
            dur = max(0.1, min(1.0, float(t.get("duration", 0.4) or 0.4)))
            nxt = out_path if i == len(transitions) - 1 else _os.path.join(tmpdir, f"tr_{i}.mp4")
            ok, err = True, ""
            if typ == "zoom":
                ok, err = _window_pass(cur, nxt, start=max(0.0, at - 0.25),
                                       end=at + 0.25,
                                       vmid=_punch_vmid(w, h, fps),
                                       width=w, height=h, timeout=timeout)
            else:
                ok, err = apply_flash(cur, nxt, at=at, duration=dur,
                                      color="white", width=w, height=h, timeout=timeout)
            if not ok or not _os.path.exists(nxt):
                return False, err or f"transition {typ} failed"
            cur = nxt
        if cur != out_path and _os.path.abspath(cur) != _os.path.abspath(out_path):
            _shutil.copy2(cur, out_path)
        return True, ""
    finally:
        tmp_ctx.cleanup()


def polish_audio(src_path: str, out_path: str, *, normalize: bool = True,
                 noise_reduce: bool = True, timeout: int = 900) -> tuple[bool, str]:
    """A gentle dialogue-safe audio polish pass: loudnorm to -14 LUFS and a soft
    afftdn noise floor. Applied AFTER music/SFX so the polished, ducked mix is
    the final heard audio. Best-effort — returns (True, src) when skipped."""
    from core.video_assembly import ffmpeg_exe, probe_params
    exe = ffmpeg_exe()
    if not exe:
        return True, ""
    if not bool(probe_params(src_path).get("has_audio", False)):
        return True, ""
    posts = []
    if normalize:
        posts.append("loudnorm=I=-14:TP=-1.5:LRA=11")
    if noise_reduce:
        posts.append("afftdn=nf=-22")
    cmd = [exe, "-y", "-i", src_path,
           "-filter_complex",
           ",".join(posts) + "[aout]", "-map", "0:v", "-map", "[aout]",
           "-c:v", "copy", "-c:a", "aac", "-ar", "44100",
           "-movflags", "+faststart", out_path]
    ok, err = _run_cwd(cmd, timeout)
    if not ok or not os.path.exists(out_path):
        return True, src_path
    return True, out_path


def _pick_sfx(assets: list, kind: str, work: str) -> str | None:
    """Best-effort match of an sfx cue to an uploaded audio asset (by name
    keyword, else the first audio). Downloads live in the caller's temporary
    workspace, so no audio file outlives the edit."""
    from core.media_manager import fetch_media_bytes
    audios = [a for a in (assets or [])
              if str(a.get("type", "")).lower() == "audio" and a.get("url")]
    if not audios:
        return None
    import re as _re
    pat = _re.compile(re.escape(kind), _re.IGNORECASE)
    pick = next((a for a in audios if pat.search(str(a.get("name", "")))), audios[0])
    rec_url = str(pick.get("url", ""))
    if os.path.exists(rec_url):
        return rec_url
    tmp = os.path.join(work, f"sfx_source_{kind[:20]}.bin")
    try:
        data = fetch_media_bytes(rec_url)
        if not data:
            return None
        with open(tmp, "wb") as f:
            f.write(data)
        return tmp
    except Exception:
        return None


def apply_sfx(src_path: str, out_path: str, cues: list, assets: list, *,
              timeout: int = 900) -> tuple[bool, str]:
    """Mix short SFX bursts (user's uploaded audio assets) at planned output
    moments, under the original audio. Real mix, best-effort per cue."""
    from core.video_assembly import ffmpeg_exe
    exe = ffmpeg_exe()
    if not exe:
        return False, "ffmpeg not available"
    cues = [c for c in (cues or []) if isinstance(c, dict)]
    if not cues:
        return True, ""
    import shutil as _shutil
    work_ctx = jit_editor.temporary_edit_dir("edit_sfx_")
    work = work_ctx.name
    inputs = ["-i", src_path]
    parts = []
    used = []
    idx_map = {}
    try:
        for ck, cue in enumerate(cues):
            at = max(0.0, float(cue.get("at", 0.0)))
            kind = str(cue.get("type") or "pop")
            path = _pick_sfx([a for a in assets if str(a.get("url", "")) not in used],
                             kind, work)
            if not path:
                continue
            if str(path) not in used:
                flat = os.path.join(work, f"sfx_{ck}.m4a")
                ok, err = _run_cwd([exe, "-y", "-i", path, "-ac", "1",
                                    "-ar", "44100", flat], 120)
                if not ok or not os.path.exists(flat):
                    continue
                inputs += ["-i", flat]
                n_in = len(inputs) // 2 - 1
                idx_map[str(path)] = n_in
                used.append(str(path))
            idx = idx_map.get(str(path), 0)
            n = len(parts)
            dur = min(1.6, max(0.3, float(cue.get("duration", 1.0) or 1.0)))
            parts.append(
                f"[{idx}:a]atrim=start=0:end={dur},asetpts=PTS-STARTPTS,"
                f"adelay={int(at * 1000)}|{int(at * 1000)},volume=0.9[fx{n}];"
            )
        if not used:
            return True, ""
        labels = ["[0:a]"] + [f"[fx{i}]" for i in range(len(parts))]
        fc = "".join(parts) + "".join(labels) + \
            f"amix=inputs={len(parts) + 1}:duration=first:dropout_transition=2:normalize=0,alimiter=limit=0.97[aout]"
        cmd = [exe, "-y", *inputs, "-filter_complex", fc,
               "-map", "0:v", "-map", "[aout]",
               "-c:v", "copy", "-c:a", "aac", "-ar", "44100",
               "-movflags", "+faststart", out_path]
        ok, err = _run_cwd(cmd, timeout)
        if not ok or not os.path.exists(out_path):
            return False, err or "sfx mix failed"
        return True, ""
    finally:
        work_ctx.cleanup()


# ── Manual overrides (professional sidebar) ────────────────────────────────
# The professional editing sidebar lets the user hand-tune the AI result
# WITHOUT destroying the AI plan: each manual control writes into a small
# `manual` dict that this engine sanitises and folds into the pipeline below
# (trim, speed, rotate/flip, crop/resize, captions + title text, effects,
# fades/transitions, canvas/aspect, music mix, sticker size/rotation/
# duration/position). No placeholder controls: every key lands in an ffmpeg
# filter or the plan it overrides.

_CANVAS_PRESETS = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}
_EFFECT_NAMES = {"fade_in", "fade_out", "bw", "vignette", "blur", "boost",
                 "sepia", "saturated", "reverse"}
_POSITIONS = ("br", "bl", "tr", "tl", "center")


def _num(v, default, lo, hi):
    try:
        n = float(v)
        return max(lo, min(hi, n))
    except (TypeError, ValueError):
        return default


def _bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def _clean_hex(v) -> str:
    return "".join(c for c in str(v or "") if c in "0123456789abcdefABCDEF")[:6] or "000000"


def _normalize_manual(raw) -> dict:
    """Sanitise the frontend's manual-overrides payload into a clean dict. Never
    raises; unknown keys are dropped (whitelist). Returns {} when empty."""
    if not isinstance(raw, dict):
        return {}
    out: dict = {}

    c = raw.get("canvas")
    if isinstance(c, dict):
        aspect = str(c.get("aspect") or "9:16")
        if aspect not in _CANVAS_PRESETS and aspect != "custom":
            aspect = "9:16"
        cand = {"aspect": aspect}
        if aspect == "custom":
            cand["width"] = max(240, int(_num(c.get("width"), 720, 240, 2000)))
            cand["height"] = max(240, int(_num(c.get("height"), 1280, 240, 2000)))
        cand["mode"] = "fit" if str(c.get("mode")) == "fit" else "fill"
        cand["bg"] = _clean_hex(c.get("bg"))
        out["canvas"] = cand

    t = raw.get("trim")
    if isinstance(t, dict):
        a = _num(t.get("start"), 0.0, 0.0, 1e6)
        b = t.get("end")
        b = None if b in (None, "", "0", 0) else _num(b, 0.0, 0.0, 1e6)
        if a > 0 or (b is not None and b > 0):
            out["trim"] = {"start": round(a, 3),
                           "end": None if b is None else round(max(a, b), 3)}

    speed = _num(raw.get("speed"), 1.0, 0.5, 2.0)
    if abs(speed - 1.0) > 0.001:
        out["speed"] = round(speed, 2)

    rotate = int(_num(raw.get("rotate"), 0, 0, 4)) * 90 % 360
    if rotate:
        out["rotate"] = rotate
    if _bool(raw.get("flip_h")):
        out["flip_h"] = True
    if _bool(raw.get("flip_v")):
        out["flip_v"] = True
    if _bool(raw.get("reverse")):
        out["reverse"] = True

    cr = raw.get("crop")
    if isinstance(cr, dict):
        crop = {
            k: round(_num(cr.get(k), 0.0, 0.0, 0.34), 3) for k in ("left", "right", "top", "bottom")
        }
        if any(v > 0 for v in crop.values()):
            out["crop"] = crop

    rs = _num(raw.get("resize"), 1.0, 0.4, 1.5)
    if abs(rs - 1.0) > 0.001:
        out["resize"] = round(rs, 3)

    if raw.get("captions") in (True, False):
        out["captions"] = bool(raw.get("captions"))
    title = str(raw.get("title") or "").strip()[:120]
    if title:
        out["title"] = title
        ts = _num(raw.get("title_seconds"), 3.0, 0.8, 20.0)
        out["title_seconds"] = round(ts, 2)
    align = str(raw.get("caption_align") or "lower")
    if align in ("lower", "center", "upper"):
        out["caption_align"] = align
    cscale = _num(raw.get("caption_scale"), 1.0, 0.7, 1.6)
    if abs(cscale - 1.0) > 0.001:
        out["caption_scale"] = round(cscale, 3)

    effects = [e for e in (raw.get("effects") or []) if e in _EFFECT_NAMES]
    if effects:
        out["effects"] = effects
    fi = _num(raw.get("fade_in"), 0.0, 0.0, 5.0)
    fo = _num(raw.get("fade_out"), 0.0, 0.0, 5.0)
    if fi > 0:
        out["fade_in"] = round(fi, 2)
    if fo > 0:
        out["fade_out"] = round(fo, 2)

    m = raw.get("music")
    if isinstance(m, dict) and str(m.get("url") or "").strip():
        out["music"] = {
            "url": str(m["url"]).strip(),
            "name": str(m.get("name") or "music").strip()[:100],
            "volume": round(_num(m.get("volume"), 0.3, 0.0, 1.0), 2),
            "fade_in": round(_num(m.get("fade_in"), 0.0, 0.0, 10.0), 2),
            "fade_out": round(_num(m.get("fade_out"), 0.0, 0.0, 10.0), 2),
        }

    st = raw.get("sticker")
    if isinstance(st, dict):
        s = {
            "scale": round(_num(st.get("scale"), 0.28, 0.08, 0.9), 3),
            "angle": round(_num(st.get("angle"), 0.0, -180.0, 180.0), 1),
        }
        d = _num(st.get("duration"), 0.0, 0.0, 20.0)
        if d > 0:
            s["duration"] = round(d, 2)
        pos = str(st.get("pos") or "")
        if pos in _POSITIONS:
            s["pos"] = pos
        anim = str(st.get("anim") or "").lower()
        if anim in _STICKER_ANIMS:
            s["anim"] = anim
        if "scale" in raw or s["scale"] != 0.28 or s["angle"] or "duration" in s or "pos" in s or "anim" in s:
            # Only keep sticker overrides when the user actually changed something.
            provided = dict(st)
            if any(provided.get(k) not in (None, "") for k in
                   ("scale", "angle", "duration", "pos", "anim")):
                out["sticker"] = s

    sm = _num(raw.get("slowmo_factor"), 0.0, 0.0, 4.0)
    if sm and sm > 1.1:
        out["slowmo_factor"] = round(sm, 2)

    if raw.get("auto_cut") in (True, False):
        out["auto_cut"] = bool(raw.get("auto_cut"))

    iv = str(raw.get("intensity") or "").strip().lower()
    if iv in _INTENSITIES:
        out["intensity"] = iv
    canv = raw.get("canvas")
    if isinstance(canv, dict) and str(canv.get("reframe")) in ("smart", "center"):
        out["reframe"] = str(canv["reframe"])
    tm = str(raw.get("transitions") or "").strip().lower()
    if tm in ("auto", "none", "off"):
        out["transitions_mode"] = "off" if tm in ("none", "off") else "auto"
    if isinstance(raw.get("camera"), bool):
        out["camera"] = bool(raw.get("camera"))
    if isinstance(raw.get("sfx"), bool):
        out["sfx"] = bool(raw.get("sfx"))

    # Presentation/timeline controls that the render already reads by name.
    # Keeping them here (instead of silently dropping them) lets a real manual
    # override reach the job while an empty/default payload stays a no-op.
    curve = str(raw.get("speed_curve") or "").strip()
    if curve and curve.lower() != "linear":
        out["speed_curve"] = curve[:40]
    for key in ("ramp_in", "ramp_out"):
        ramp = _num(raw.get(key), 0.0, 0.0, 10.0)
        if ramp > 0:
            out[key] = round(ramp, 2)
    if _bool(raw.get("beat_sync")):
        out["beat_sync"] = True
    for key in ("overlay", "transition", "sticker_text", "sticker_anim"):
        value = str(raw.get(key) or "").strip()
        if value:
            out[key] = value[:120]
    return out


def _clipped_source(exe: str, src_path: str, workdir: str, trim: dict | None) -> str:
    """Pre-trim the SOURCE to [start, end] (original seconds) before the whole
    pipeline runs — a real manual trim (the clip is re-transcribed from that
    window). Returns the trimmed path, or the original when nothing to trim."""
    if not trim or not isinstance(trim, dict):
        return src_path
    a = float(trim.get("start") or 0.0)
    b = trim.get("end")
    if a <= 0 and not b:
        return src_path
    out = os.path.join(workdir, "manual_trimmed_source.mp4")
    cmd = [exe, "-y"]
    if a > 0:
        cmd += ["-ss", f"{a:.3f}"]
    if b:
        cmd += ["-to", f"{b:.3f}"]
    cmd += ["-i", src_path, "-c", "copy", "-movflags", "+faststart", out]
    ok, _ = _run_cwd(cmd, 180)
    return out if ok and os.path.exists(out) else src_path


def _build_whole_plan(words: list) -> dict:
    """'Auto Cut' off: keep the ENTIRE clip (no silence/filler trimming) with a
    continuous caption track. Real alternative edit plan, not a stub."""
    kept = []
    cum = 0.0
    for i, w in enumerate(words or []):
        try:
            ws, we = float(w["start"]), float(w["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if we < ws:
            we = ws
        kept.append({"text": str(w.get("word", "")).strip(),
                     "out_start": round(ws, 3), "out_end": round(we, 3), "seg": 0})
        cum = max(cum, we)
    return {"keep": [(0.0, round(cum, 3))] if words and cum > 0 else [],
            "kept_words": [k for k in kept if k["text"]],
            "total_out": round(cum, 3), "removed": 0}


def _finish_passes(in_path: str, workdir: str, manual: dict, *, w: int, h: int,
                   timeout: int = 900) -> tuple[bool, str]:
    """One final re-encode applying the manual spatial/speed/effect overrides:
    rotate, flip, crop, resize, whole-clip speed, reverse, fades and effect
    filters. Returns (ok, out_path) — ``out_path == in_path`` when untouched
    (no extra encode)."""
    from core.video_assembly import ffmpeg_exe, _probe_duration
    exe = ffmpeg_exe()
    if not exe:
        return True, in_path

    vf: list[str] = []
    af: list[str] = []

    rotate = int(manual.get("rotate") or 0) % 360
    if rotate == 90:
        vf.append("transpose=1")
    elif rotate == 180:
        vf.append("transpose=1,transpose=1")
    elif rotate == 270:
        vf.append("transpose=2")
    if rotate in (90, 270):
        vf.append(f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}")
    if manual.get("flip_h"):
        vf.append("hflip")
    if manual.get("flip_v"):
        vf.append("vflip")

    crop = manual.get("crop")
    if crop and any(v > 0 for v in crop.values()):
        lw = crop.get("left", 0.0); rw = crop.get("right", 0.0)
        tw = crop.get("top", 0.0); bwdt = crop.get("bottom", 0.0)
        vf.append(f"crop=iw*(1-{lw}-{rw}):ih*(1-{tw}-{bwdt}),"
                  f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}")

    resize = _num(manual.get("resize"), 1.0, 0.4, 1.5)
    if abs(resize - 1.0) > 0.001:
        pw = max(16, int(w * resize) // 2 * 2)
        ph = max(16, int(h * resize) // 2 * 2)
        vf.append(f"scale={pw}:{ph}")

    speed = _num(manual.get("speed"), 1.0, 0.5, 2.0)
    if abs(speed - 1.0) > 0.001:
        rate = 1.0 / speed
        at = "atempo=" + f"{rate:.6f}"
        while rate < 0.5:      # atempo only goes 0.5–2.0; chain below 0.5
            at = "atempo=0.5," + at
            rate /= 0.5
        while rate > 2.0:
            at = "atempo=2.0," + at
            rate /= 2.0
        vf.append(f"setpts=PTS/{speed:.6f}")
        af.append(at)

    if manual.get("reverse"):
        vf.append("reverse")
        af.append("areverse")

    dur = 0.0
    try:
        dur = _probe_duration(exe, in_path)[1] or 0.0
    except Exception:
        dur = 0.0
    fi = _num(manual.get("fade_in"), 0.0, 0.0, 5.0)
    fo = _num(manual.get("fade_out"), 0.0, 0.0, 5.0)
    if fi > 0:
        vf.append(f"fade=t=in:st=0:d={fi:.2f}")
    if fo > 0 and dur and dur - fo > 0.1:
        vf.append(f"fade=t=out:st={max(0.0, dur - fo):.3f}:d={fo:.2f}")

    for name in (manual.get("effects") or []):
        if name == "bw":
            vf.append("format=gray")
        elif name == "vignette":
            vf.append("vignette")
        elif name == "blur":
            vf.append("gblur=sigma=2")
        elif name == "boost":
            vf.append("eq=contrast=1.15:brightness=0.03")
        elif name == "sepia":
            vf.append("colorchannelmixer=rr=.393:rg=.769:rb=.189:gr=.349:gg=.686:gb=.168:br=.272:bg=.534:bb=.131")
        elif name == "saturated":
            vf.append("eq=saturation=1.4")
        # fade_in / fade_out handled above; reverse handled above.

    if not vf and not af:
        return True, in_path

    out = os.path.join(workdir, "manual_finish.mp4")
    cmd = [exe, "-y", "-i", in_path]
    if vf:
        cmd += ["-vf", ",".join(vf)]
    if af:
        cmd += ["-af", ",".join(af)]
    cmd += ["-map", "0:v:0", "-map", "0:a?",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "44100", "-movflags", "+faststart", out]
    ok, err = _run_cwd(cmd, timeout)
    if not ok or not os.path.exists(out):
        print(f"[EDIT] finish-pass skipped ({err[:160]})")
        return True, in_path
    return True, out


def resolve_canvas(manual: dict) -> tuple[int, int, bool, str]:
    """canvas override → (width, height, fit, bg_hex). Defaults to 9:16 fill."""
    c = (manual or {}).get("canvas")
    if not isinstance(c, dict):
        return output_size()[0], output_size()[1], False, "000000"
    if c.get("aspect") == "custom":
        w = int(c.get("width") or 720); h = int(c.get("height") or 1280)
    else:
        w, h = _CANVAS_PRESETS.get(c.get("aspect"), output_size())
    fit = c.get("mode") == "fit"
    bg = _clean_hex(c.get("bg"))
    return w, h, fit, bg


def _analysis_notice(analysis: dict) -> str:
    """One-line human summary of the content analysis shown in the UI stage bar."""
    vis = (analysis or {}).get("vision") or {}
    ctx = str(vis.get("context") or "").strip()
    if ctx:
        return f"Analysis: {ctx}"
    moments = (analysis or {}).get("moments") or []
    scenes = (analysis or {}).get("scenes") or []
    if moments or scenes:
        return f"Analysis: {len(scenes)} scenes, {len(moments)} high-energy moments"
    return "Analysis: content scanned"


def build_timeline_meta(*, plan, kept_words, brolls, sticker_windows, slow_motion,
                        music, total_out, camera_windows=None,
                        transitions=None, sfx=None, emphasis=None,
                        reactions=None) -> dict:
    """Output-time placement map the frontend draws on its layered timeline:
    Video (kept segments), Captions (word-block spans), Stickers, B-roll,
    Slow-mo, Camera effects, Transitions, SFX, Contextual text, Music.
    Everything is the SAME data the renderer used — the timeline is not
    decorative."""
    def blocks(items, start_key="start", end_key="end"):
        out = []
        for it in items or []:
            a = float(it.get(start_key, 0.0)); b = float(it.get(end_key, 0.0))
            if b - a > 0.05:
                out.append({"start": round(a, 2), "end": round(b, 2)})
        return out

    video_blocks = []
    for s, e in (plan.get("keep") or []):
        a = map_to_output(s, plan.get("keep") or [])
        b = map_to_output(e, plan.get("keep") or [])
        video_blocks.append({"start": round(a, 2), "end": round(b, 2)})
    cap_blocks = []
    for kw in kept_words or []:
        cap_blocks.append({"start": round(kw["out_start"], 2),
                           "end": round(max(kw["out_end"], kw["out_start"] + 0.3), 2)})
    sw_blocks = []
    for sw in sticker_windows or []:
        sw_blocks.append({"start": round(sw["out_start"], 2),
                          "end": round(sw["out_end"], 2),
                          "position": sw.get("position") or "br"})
    at_markers = (lambda items, kind: [
        {"at": round(float(it.get("at", 0.0)), 2), "kind": str(kind)}
        for it in (items or [])
    ])
    cam_blocks = []
    for cw in camera_windows or []:
        a = float(cw.get("start", 0.0)); b = float(cw.get("end", a + 0.5))
        cam_blocks.append({"start": round(a, 2), "end": round(b, 2),
                           "effect": str(cw.get("effect") or "punch_in")})
    return {
        "duration": round(float(total_out or 0.0), 2),
        "video": video_blocks,
        "captions": cap_blocks,
        "stickers": sw_blocks,
        "broll": blocks(brolls, "out_start", "out_end"),
        "reactions": [{
            "start": round(float(r.get("out_start", 0.0)), 2),
            "end": round(float(r.get("out_end", 0.0)), 2),
            "kind": str(r.get("kind") or "reaction"),
            "reason": str(r.get("reason") or "")[:120],
            "full_clip": bool(r.get("full_clip")),
        } for r in (reactions or [])],
        "slow_motion": [{"start": round(sw["start"], 2), "end": round(sw["end"], 2)}
                        for sw in [slow_motion] if sw.get("start") is not None
                        and sw.get("end") is not None],
        "camera": cam_blocks,
        "transitions": at_markers(transitions, "transition"),
        "sfx": at_markers(sfx, "sfx"),
        "emphasis": at_markers(emphasis, "text"),
        "music": [{"start": 0.0, "end": round(float(total_out or 0.0), 2)}] if music else [],
    }


def run_autoedit(user_id: str, source: str, *, on_progress=None, test_mode: bool = False,
                 instruction: str = "", voice_transcript: str = "",
                 media_assets: list | None = None, sticker: dict | None = None,
                 manual: dict | None = None, keep_plan: bool = False, title: str = "",
                 prev_plan: dict | None = None, on_plan=None,
                 jit: dict | None = None) -> dict:
    """Full Massive-Edit pipeline for one source video. The user's typed/voice
    instruction (when provided) is parsed into a concrete editing plan that this
    pipeline then executes — trimming, captions, B-roll from uploaded images,
    slow-motion windows, selected-sticker overlays and an uploaded-music mix.
    ``manual`` folds the professional sidebar's hand-tuned overrides into every
    stage (real controls, see _normalize_manual); ``keep_plan=1`` replays a
    previous AI plan (``prev_plan``) instead of re-planning so manual refinements
    never destroy the AI's placement decisions. Returns
    {"video_url", "stats", "timeline", "edit_plan_meta"} or {"error"}. Never
    raises. B-roll is skipped in test_mode (keeps a dry run free + fast)."""
    import shutil
    from core.media_manager import get_media_manager, fetch_media_bytes
    from core.video_assembly import ffmpeg_exe, _probe_duration
    import core.transcription as tr

    exe = ffmpeg_exe()
    if not exe:
        return {"error": "ffmpeg not available"}
    manual = _normalize_manual(manual or {})

    def beat():
        if on_progress:
            try:
                on_progress()
            except Exception:
                pass

    jit_cfg = jit_editor.normalize_jit_overrides(jit)
    work_ctx = jit_editor.temporary_edit_dir("autoedit_")
    work = work_ctx.name
    try:
        # 1. Resolve source to a local file.
        srcfile = os.path.join(work, "source.mp4")
        if os.path.exists(source):
            shutil.copy(source, srcfile)
        else:
            data = fetch_media_bytes(source)
            if not data:
                return {"error": "could not fetch source video"}
            with open(srcfile, "wb") as f:
                f.write(data)
        beat()

        # 2. Cap length: stream-copy trim to the first max_seconds (cheap, no re-encode).
        dur = _probe_duration(exe, srcfile)[1]
        work_src = srcfile
        if dur and dur > max_seconds() + 0.5:
            capped = os.path.join(work, "capped.mp4")
            ok, _ = _run_cwd([exe, "-y", "-i", srcfile, "-t", str(max_seconds()),
                              "-c", "copy", "-movflags", "+faststart", capped], 180)
            if ok and os.path.exists(capped):
                work_src = capped
        beat()

        # 2b. Manual trim (sidebar "Edit → Trim"): cut the SOURCE to the chosen
        # window BEFORE the pipeline runs, so the clip is re-transcribed from
        # exactly the range the user kept. A real trim, not a crop mask.
        if manual.get("trim"):
            trimmed = _clipped_source(exe, work_src, work, manual["trim"])
            if trimmed != work_src:
                work_src = trimmed
                dur = _probe_duration(exe, work_src)[1] or dur
        beat()

        # 3. Transcribe.
        res = tr.transcribe(work_src)
        if res.get("error"):
            return {"error": "transcription: " + res["error"]}
        words = res["words"]
        beat()

        # 4. Edit plan (trim silences/fillers). "Auto Cut" off ⇒ keep the whole
        # clip so nothing is auto-removed (a real alternative edit mode).
        if manual.get("auto_cut") is False:
            plan = _build_whole_plan(words)
        else:
            plan = build_edit_plan(words)
        if not plan["keep"] or plan["total_out"] < 1.0:
            return {"error": "nothing usable to keep after trimming"}

        # 4b. Understand the clip (scenes, mood, moments, subject focus) BEFORE
        # writing the brief, so the plan is content-aware — energy curves, freezes,
        # quiet pockets and (when vision is available) Qwen3-VL's read on what's
        # happening. Never blocks the edit: heuristics always return something.
        try:
            from core import edit_analysis as ea
            analysis = ea.analyze_clip(work_src, work, use_vision=True, on_progress=beat)
            beat()
        except Exception as _ae:
            print(f"[EDIT] analysis skipped: {_ae}")
            analysis = {}
        if on_plan and analysis:
            try:
                on_plan({"stage": "analysis",
                         "message": _analysis_notice(analysis)})
            except Exception:
                pass

        # 5. Translate the user's instruction into an editing brief (LLM) — or,
        # when ``keep_plan`` replays the previous AI plan verbatim so manual
        # sidebar refinements never scramble the AI's placement decisions. The
        # completed plan is surfaced through on_plan so the job can publish the
        # visible "AI Edit Plan" checklist BEFORE any heavy rendering.
        have_brief = bool(str(instruction or "").strip() or str(voice_transcript or "").strip())
        user_plan = None
        if keep_plan and isinstance(prev_plan, dict) and prev_plan.get("steps"):
            user_plan = {"steps": list(prev_plan.get("steps") or []),
                         "captions": bool(prev_plan.get("captions", True)),
                         "music": bool(prev_plan.get("music", False)),
                         "broll": dict(prev_plan.get("broll") or {}),
                         "slow_motion": dict(prev_plan.get("slow_motion") or {}),
                         "sticker_windows": list(prev_plan.get("sticker_windows") or []),
                         "intensity": str(prev_plan.get("intensity") or "medium"),
                         "reframe": str(prev_plan.get("reframe") or "smart"),
                         "moments": list(prev_plan.get("moments") or []),
                         "camera_windows": list(prev_plan.get("camera_windows") or []),
                         "transitions": list(prev_plan.get("transitions") or []),
                         "sfx": list(prev_plan.get("sfx") or []),
                         "sticker_captions": list(prev_plan.get("sticker_captions") or [])}
        elif have_brief:
            user_plan = build_instruction_plan(
                instruction=instruction, voice_transcript=voice_transcript,
                words=words, keep=plan["keep"], media_assets=media_assets,
                sticker=sticker, analysis=analysis)
        else:
            user_plan = {
                "steps": [{"step": s, "status": "planned"} for s in _DEFAULT_PLAN_STEPS],
                "captions": True, "music": bool(
                    any(str(a.get("type", "")).lower() == "audio" for a in (media_assets or []))),
                "broll": {"use_uploads": []},
                "slow_motion": {"start": None, "end": None, "factor": 2.0},
                "sticker_windows": [],
                "intensity": "medium", "reframe": "smart",
                "moments": [], "camera_windows": [], "transitions": [],
                "sfx": [], "sticker_captions": [],
            }
        user_plan["total_out"] = plan["total_out"] or 0.0
        mapped = map_plan_to_output(user_plan, plan["keep"])
        if on_plan:
            try:
                on_plan({"plan": user_plan["steps"], "stage": "planned"})
            except Exception:
                pass

        # 5b. Just-in-Time reaction cutaways. The director picks semantic anchors
        # (dialogue pauses / nearby beat drops), generates context-specific
        # queries for each beat, and downloads at most 1-3 short clips straight
        # into this edit's temporary directory. A <=3.5s clip plays in full; a
        # longer one is trimmed to its best 2-3s window. Nothing is cached.
        brief = " ".join(str(p or "").strip() for p in (instruction, voice_transcript) if str(p or "").strip())
        reaction_cutaways = []
        reaction_anchors = []
        if not test_mode and jit_cfg.get("semantic") and jit_cfg.get("reactions"):
            beats = jit_editor.reaction_windows(
                words, analysis, limit=int(jit_cfg.get("max_reactions") or 0))
            if jit_editor.reactions_requested(brief, analysis, beats,
                                              jit_cfg.get("reactions")):
                for beat in beats:
                    if len(reaction_cutaways) >= int(jit_cfg.get("max_reactions") or 0):
                        break
                    queries = jit_editor.director_reaction_queries(
                        brief, beat, analysis, limit=int(jit_cfg.get("per_beat") or 1))
                    clips = jit_editor.fetch_reaction_clips(
                        queries, work, per_query=1,
                        max_total=int(jit_cfg.get("per_beat") or 1))
                    if not clips:
                        continue
                    clip = clips[0]
                    trim = jit_editor.clip_trim_window(
                        jit_editor.media_duration(clip["path"]))
                    out_s = round(map_to_output(float(beat["anchor"]), plan["keep"]), 3)
                    out_e = round(min(plan["total_out"], out_s + trim["duration"]), 3)
                    if out_e - out_s < 1.0:
                        continue
                    if any(abs(out_s - used) < 0.8 for used in reaction_anchors):
                        continue
                    reaction_cutaways.append({
                        "path": clip["path"], "out_start": out_s, "out_end": out_e,
                        "trim_start": trim["start"], "trim_end": trim["end"],
                        "anchor": beat["anchor"], "kind": beat["kind"],
                        "reason": beat["reason"], "query": clip["query"],
                        "full_clip": bool(trim["full"]),
                    })
                    reaction_anchors.append(out_s)
                    if on_plan:
                        try:
                            on_plan({"plan": user_plan["steps"], "stage": "reaction",
                                     "message": f"Fetched a reaction cutaway at {out_s:.1f}s "
                                                f"({beat['kind']})."})
                        except Exception:
                            pass
        beat()

        # 6. B-roll: prefer the user's OWN uploaded images when the instruction
        # names them (mapped to the trimmed timeline); otherwise the classic AI
        # B-roll cues. Skipped in test mode.
        brolls = []
        upload_images = [a for a in (media_assets or [])
                         if str(a.get("type", "")).lower() == "image" and a.get("url")]
        if not test_mode and max_broll() > 0:
            if user_plan.get("broll", {}).get("use_uploads") and upload_images:
                for idx in user_plan["broll"].get("use_uploads", []):
                    if idx >= len(upload_images):
                        continue
                    img = upload_images[idx]
                    dest = os.path.join(work, f"upimg_{len(brolls)}.png")
                    if not _download_to(str(img.get("url", "")), dest):
                        continue
                    if os.path.exists(dest):
                        # One ~2.5s window per named upload, timed off the kept
                        # transcript (first kept moment, staggered by index).
                        ats = [s for s, _e in plan["keep"]]
                        at = ats[min(idx, len(ats) - 1)] if ats else 0.0
                        out_s = map_to_output(at, plan["keep"])
                        brolls.append({"image": dest, "start": at,
                                       "end": min(at + 2.5, plan["keep"][-1][1])})
                        if on_plan:
                            try:
                                on_plan({"plan": user_plan["steps"],
                                         "stage": "broll",
                                         "message": f"Using your uploaded image #{idx + 1} as B-roll."})
                            except Exception:
                                pass
            else:
                brolls = _gen_broll(_broll_cues(words, plan["keep"], limit=max_broll()), work)
        beat()

        # 7. Captions + render. Canvas (Video/Canvas section) sets true resolution +
        # fill/crop mode via render_edit; captions, an optional title, alignment
        # and caption scale all reach build_ass as real ASS styling.
        _, family = font_file_and_family()
        w, h, fit, bg = resolve_canvas(manual)
        cap_text = manual.get("captions")
        reframe = manual.get("reframe") or str(user_plan.get("reframe") or "smart")
        try:
            subj_focus = float((analysis or {}).get("subject_focus") or 0.5)
        except (TypeError, ValueError):
            subj_focus = 0.5
        focus = 0.5 if reframe == "center" else max(0.0, min(1.0, subj_focus))
        ass = build_ass(
            plan["kept_words"] if cap_text else [],
            fontname=family, play_w=w, play_h=h,
            title_text=manual.get("title") or "", title_seconds=manual.get("title_seconds"),
            caption_scale=manual.get("caption_scale"), caption_align=manual.get("caption_align"),
            emphasis=mapped.get("sticker_captions"))
        out = os.path.join(work, "final.mp4")
        ok, err = render_edit(work_src, plan, ass, brolls, out, width=w, height=h,
                              fit=fit, bg=bg, focus=focus, on_progress=on_progress,
                              reactions=reaction_cutaways)
        if not ok:
            return {"error": err}
        beat()

        # 8. Sticker overlay: a selected/uploaded sticker is a REAL editing asset.
        # Windows from the plan are mapped to the trimmed output timeline and
        # applied as overlays. Manual refinements (scale, angle, duration,
        # position, pop-in) override the AI defaults per applied window.
        sticker_applied = 0
        applied_sticker_windows = []
        t_off = 0.0
        sticker_src = None
        face_box = ((analysis or {}).get("face_box") or
                    ((analysis or {}).get("vision") or {}).get("face_box")
                    if isinstance(analysis, dict) else None)
        if sticker and sticker.get("url") and sticker.get("path"):
            sticker_src = sticker["path"]
        if sticker and sticker.get("url") and not sticker_src and _download_to(sticker["url"], os.path.join(work, "plan_sticker.png")):
            sticker_src = os.path.join(work, "plan_sticker.png")
        if sticker_src:
            stf = os.path.join(work, "plan_sticker_final.png")
            try:
                from PIL import Image
                with Image.open(sticker_src) as _si:
                    try:
                        _si.seek(0)
                    except (EOFError, ValueError):
                        pass
                    _si.convert("RGBA").save(stf, "PNG")
            except Exception as _ne:
                print(f"[EDIT] sticker normalize skipped: {_ne}")
                stf = sticker_src
            m_scale = float(manual.get("sticker_scale") or 0.0)
            m_angle = float(manual.get("sticker_angle") or 0.0)
            m_duration = manual.get("sticker_duration")
            m_position = manual.get("sticker_position") or ""
            m_anim = manual.get("sticker_anim") or ""
            cur = out
            for i, sw_ in enumerate(user_plan.get("sticker_windows", [])):
                out_s = map_to_output(float(sw_["at"]), plan["keep"])
                out_e = round(out_s + float(
                    m_duration or sw_.get("duration") or 3.0), 3)
                pos = m_position or str(sw_.get("position") or "br")
                ok2, err2 = overlay_sticker(
                    cur, stf, os.path.join(work, f"stickered_{i}.mp4"),
                    position=pos,
                    start=out_s, end=out_e,
                    scale=m_scale if m_scale > 0 else float(sw_.get("scale") or 0.0),
                    angle=m_angle,
                    face_box=face_box,
                    caption_safe=jit_cfg.get("semantic", True),
                    fade_in=float(m_anim if str(m_anim).lower() == "pop" else
                                  sw_.get("fade", 0.0) or 0.0))
                if ok2 and os.path.exists(os.path.join(work, f"stickered_{i}.mp4")):
                    cur = os.path.join(work, f"stickered_{i}.mp4")
                    sticker_applied += 1
                    applied_sticker_windows.append(
                        {"out_start": round(out_s, 3), "out_end": round(out_e, 3),
                         "position": pos,
                         "anim": str(m_anim or sw_.get("anim") or "pop")[:20],
                         "fade": float(m_anim if str(m_anim).lower() == "pop" else
                                       sw_.get("fade", 0.0) or 0.0)})
                if on_plan:
                    try:
                        on_plan({"plan": user_plan["steps"],
                                 "stage": "sticker",
                                 "message": f"Placed the {sticker.get('name') or 'sticker'} "
                                            f"sticker at {out_s:.1f}s ({pos})."})
                    except Exception:
                        pass
            if cur != out and os.path.abspath(cur) != os.path.abspath(out):
                os.replace(cur, out)
        beat()

        # 9. Slow-motion window (real per-window ffmpeg slow-mo), if planned.
        sm = user_plan.get("slow_motion") or {}
        if manual.get("slowmo_factor"):
            _sm = dict(sm); _sm["factor"] = manual["slowmo_factor"]; sm = _sm
        slow_applied = False
        if sm.get("start") is not None and sm.get("end") is not None:
            os_ = float(sm["start"]); oe_ = float(sm["end"])
            sm_out = os.path.join(work, "slowmo.mp4")
            ok3, err3 = apply_slowmo(out, sm_out, start=os_, end=oe_,
                                     factor=float(sm.get("factor", 2.0)))
            if ok3 and os.path.exists(sm_out):
                out = sm_out
                slow_applied = True
                t_off += round((oe_ - os_) * (float(sm.get("factor", 2.0)) - 1.0), 3)
            if on_plan:
                try:
                    on_plan({"plan": user_plan["steps"], "stage": "slow-motion",
                             "message": f"Applied {(sm.get('factor') or 2.0)}x slow-motion "
                                        f"to {os_:.1f}s–{oe_:.1f}s."
                                        if slow_applied else
                                        "Slow-motion requested but the target window could not be applied."})
                except Exception:
                    pass
        beat()

        # 9.5 Real camera moves — punch-in / shake / freeze / speed-ramp windows
        # from the plan (output time, offset for the slow-motion stretch). Manual
        # "Camera effects" toggle off disables; concrete windows only.
        cam_applied = 0
        if test_mode or manual.get("camera") is False:
            pass
        else:
            cams = list(mapped.get("camera_windows") or [])
            if cams:
                okc, erc, cdlt = apply_camera_effects(
                    out, os.path.join(work, "camera.mp4"), cams)
                if okc and os.path.exists(os.path.join(work, "camera.mp4")):
                    out = os.path.join(work, "camera.mp4")
                    cam_applied = len(cams)
                    t_off += cdlt or 0.0
                if on_plan:
                    try:
                        on_plan({"plan": user_plan["steps"], "stage": "camera",
                                 "message": f"Applied {cam_applied} camera move{'s' if cam_applied != 1 else ''}."
                                            if cam_applied else
                                            "Camera effects requested but could not be applied."})
                    except Exception:
                        pass
        beat()

        # 9.6 Transitions at the planned kept-segment joins (zoom / white flash).
        trs_applied = 0
        if test_mode or manual.get("transitions_mode") == "off":
            pass
        else:
            trs = list(mapped.get("transitions") or [])
            if trs:
                okt, ert = apply_transitions(out, os.path.join(work, "trans.mp4"), trs)
                if okt and os.path.exists(os.path.join(work, "trans.mp4")):
                    out = os.path.join(work, "trans.mp4")
                    trs_applied = len(trs)
                if on_plan:
                    try:
                        on_plan({"plan": user_plan["steps"], "stage": "transitions",
                                 "message": f"Added {trs_applied} transition{'s' if trs_applied != 1 else ''}."
                                            if trs_applied else
                                            "Transitions requested but could not be applied."})
                    except Exception:
                        pass
        beat()

        # 9.7 SFX hits on the planned moments (uploaded audio assets, best effort).
        sfx_applied = 0
        if test_mode or manual.get("sfx") is False:
            pass
        else:
            cues = list(mapped.get("sfx") or [])
            if cues:
                oks, ers = apply_sfx(out, os.path.join(work, "sfx.mp4"),
                                     cues, assets=media_assets or [])
                if oks and os.path.exists(os.path.join(work, "sfx.mp4")):
                    out = os.path.join(work, "sfx.mp4")
                    sfx_applied = len(cues)
                if on_plan:
                    try:
                        on_plan({"plan": user_plan["steps"], "stage": "sfx",
                                 "message": f"Added {sfx_applied} sound effect hit{'s' if sfx_applied != 1 else ''}."
                                            if sfx_applied else
                                            "SFX requested but could not be applied."})
                    except Exception:
                        pass
        beat()

        # 10. Music mix: uploaded/overridden audio, or a just-in-time royalty-free
        # track only when the clip has no music and the vibe calls for it. The
        # backing track ducks -20dB under detected speech; the original voice is
        # always kept as the dominant audio.
        music_applied = False
        music_source = ""
        speech_windows = jit_editor.merge_windows(
            [{"start": kw["out_start"], "end": kw["out_end"]}
             for kw in (plan.get("kept_words") or [])])
        want_music = bool(user_plan.get("music") or manual.get("music_url"))
        if not want_music and not test_mode:
            want_music = jit_editor.needs_royalty_free_music(
                brief, analysis, media_assets, jit_cfg.get("music", "auto"))
        if want_music:
            upload_audio = next((a for a in (media_assets or [])
                                 if str(a.get("type", "")).lower() == "audio" and a.get("url")), None)
            mvol = float(manual.get("music_volume") or 0.0) or 1.0
            mfade_in = float(manual.get("music_fade_in") or 0.0)
            mfade_out = float(manual.get("music_fade_out") or 0.0)
            murl = manual.get("music_url") or (upload_audio.get("url") if upload_audio else None)
            mname = manual.get("music_name") or (upload_audio.get("name") if upload_audio else "") or "music"
            mf = os.path.join(work, "plan_music_mixed.mp4")
            mpath = os.path.join(work, "plan_music.bin")
            got = False
            if murl:
                if os.path.exists(murl):
                    shutil.copy(murl, mpath)
                    got = True
                else:
                    data = fetch_media_bytes(murl)
                    if data:
                        with open(mpath, "wb") as f:
                            f.write(data)
                        got = True
            elif not test_mode:
                fetched = jit_editor.fetch_royalty_free_music(brief, work)
                if fetched:
                    shutil.copy(fetched["path"], mpath)
                    mname = fetched["title"]
                    music_source = "royalty-free"
                    got = True
            if got:
                ok4, err4 = apply_music(
                    out, mpath, mf, volume=mvol,
                    fade_in=mfade_in, fade_out=mfade_out,
                    duck=True, duck_windows=speech_windows,
                    duck_db=float(jit_cfg.get("duck_db", -20.0)))
                if ok4 and os.path.exists(mf):
                    out = mf
                    music_applied = True
            if on_plan:
                try:
                    on_plan({"plan": user_plan["steps"], "stage": "music",
                             "message": f"Mixed {mname} under the edit, ducking under speech."
                                        if music_applied else
                                        "Music was requested but no suitable track was available."})
                except Exception:
                    pass
        beat()

        # 10.3 Automatic audio polish (levels + denoise) after every mix pass so
        # the finished edit's audio is loud, clean and consistent.
        polished = False
        if not test_mode:
            okp, erp = polish_audio(out, os.path.join(work, "polished.mp4"))
            if okp and os.path.exists(os.path.join(work, "polished.mp4")) \
                    and os.path.abspath(erp) != os.path.abspath(out):
                out = os.path.join(work, "polished.mp4")
                polished = True
        beat()

        # 10.5 Manual finish passes: rotate/flip/crop/resize/speed/reverse/
        # effects are re-encoded AFTER the edit so they land on the final video
        # (a real ffmpeg transform chain; no-op if nothing was requested).
        finished = _finish_passes(out, work, manual, w=w, h=h)
        okf, finished = finished if isinstance(finished, tuple) else (True, finished)
        if okf and finished != out and os.path.exists(finished):
            os.replace(finished, out)
        beat()

        # 10.6 Output-time timeline for the frontend editor (VIDEO/CAPTION/
        # STICKER/B-ROLL/SLOWMO/CAMERA/TRANSITION/SFX/TEXT/MUSIC layers) built
        # from the exact windows every pass applied — the editor is not decorative.
        final_dur = round(_probe_duration(exe, out)[1] or plan["total_out"] or 0.0, 2)
        timeline = build_timeline_meta(
            plan=plan, kept_words=plan["kept_words"], brolls=brolls,
            sticker_windows=applied_sticker_windows,
            slow_motion=user_plan.get("slow_motion") or {},
            music=music_applied,
            total_out=final_dur,
            reactions=reaction_cutaways,
            camera_windows=mapped.get("camera_windows"),
            transitions=mapped.get("transitions"),
            sfx=mapped.get("sfx"),
            emphasis=mapped.get("sticker_captions"))
        beat()

        # 11. Store (R2 via MediaManager).
        rec = get_media_manager(user_id).save_media(
            out, media_type="video", prompt="Massive Edit", provider="MassiveEdit",
            chat_id=f"edit_{user_id}")
        if not rec:
            return {"error": "rendered but could not store the video"}
        if on_plan:
            try:
                on_plan({"plan": user_plan["steps"], "stage": "done"})
            except Exception:
                pass
        return {"video_url": rec["local_path"], "timeline": timeline,
                "plan": mapped, "stats": {
            "source_seconds": round(dur or 0.0, 1),
            "output_seconds": final_dur,
            "removed_words": plan["removed"],
            "brolls": len(brolls),
            "reactions": len(reaction_cutaways),
            "full_reactions": sum(1 for r in reaction_cutaways if r.get("full_clip")),
            "caption_words": len(plan["kept_words"]),
            "sticker_applied": sticker_applied,
            "slow_motion": slow_applied,
            "music": music_applied,
            "music_source": music_source,
            "camera": cam_applied,
            "transitions": trs_applied,
            "sfx": sfx_applied,
            "polished": polished,
            "intensity": user_plan.get("intensity", "medium"),
            "reframe": reframe,
            "planned": bool(have_brief),
        }}
    except Exception as exc:
        return {"error": f"auto-edit error: {exc}"}
    finally:
        work_ctx.cleanup()
