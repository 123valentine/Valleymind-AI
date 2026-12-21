"""Optional pre-warm for the built-in Settings -> Voice preview clips.

Generates (once) the sample clips the Preview buttons use, so the first tap is a
disk/R2 cache hit instead of a live edge-tts call or Piper model load. Not
required at app boot: the /api/tts route synthesises and caches on demand.

Run:  python scripts/prewarm_voice_previews.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.tts import synthesize_persona  # noqa: E402

# Exact preview text used by static/settings.js (VM_PERSONA_PREVIEW_TEXT).
PREVIEW_TEXT = "Hey, it's good to see you again. This is a quick preview of how I sound."

# Edge ids resolve to en-US-GuyNeural/AriaNeural/JennyNeural/ChristopherNeural;
# Piper ids resolve to en_US-joe-medium/kristin-medium/ljspeech-medium.
PREVIEW_VOICE_IDS = [
    "guy", "aria", "jenny", "christopher",
    "joe_piper", "kristin_piper", "ljspeech_piper",
]


def main() -> int:
    ok = 0
    failed = 0
    for vid in PREVIEW_VOICE_IDS:
        # Same entry point as the preview route: allowlist-validated id, shared
        # hash cache (local disk + R2 mirror), atomic writes.
        result = synthesize_persona(PREVIEW_TEXT, "marcus", voice_override=vid)
        if result and result.get("enabled") and result.get("url"):
            print(f"[prewarm] {vid}: cached -> {result['url']} "
                  f"(engine={result.get('engine')}, cached={result.get('cached')})")
            ok += 1
        else:
            print(f"[prewarm] {vid}: FAILED: {result}")
            failed += 1
    print(f"[prewarm] {ok} ok, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
