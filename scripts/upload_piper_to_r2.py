"""One-time helper: upload local Piper model files to Cloudflare R2.

This is deliberately NOT run by the app, by Render, or at deploy time. Run it
manually once from the repo root after setting the five R2_* env vars:

    python scripts/upload_piper_to_r2.py

It copies the three allowlisted .onnx + .onnx.json pairs into
``assets/piper-models/`` so a fresh Render instance can fetch them lazily to
/tmp/piper without bundling ~190 MB in git.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import piper_tts, r2_storage  # noqa: E402


def _default_source() -> Path:
    """Same search order the app uses for locally staged models."""
    configured = os.getenv("PIPER_MODEL_DIR")
    if configured:
        return Path(configured)
    project_dir = ROOT / "memory_data" / "piper"
    if any(project_dir.glob("en_US-*-medium.onnx")):
        return project_dir
    stage = Path(os.getenv("LOCALAPPDATA", "") or "") / "Temp" / "opencode" / "piper_stage1"
    if not stage.exists():
        stage = Path("/tmp/opencode/piper_stage1")
    if any(stage.glob("en_US-*-medium.onnx")):
        return stage
    return project_dir


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        default=str(_default_source()),
        help="directory containing the .onnx + .onnx.json files",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="re-upload even when the object already exists in R2",
    )
    args = parser.parse_args()

    if not r2_storage.available():
        print("[PIPER R2] ERROR: set R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, "
              "R2_SECRET_ACCESS_KEY, R2_ENDPOINT and R2_BUCKET first.")
        return 2

    source = Path(args.source).expanduser().resolve()
    failures = 0
    uploaded = 0
    skipped = 0

    for voice_id, basename in piper_tts.PIPER_VOICES.items():
        for suffix, content_type in ((".onnx", "application/octet-stream"),
                                     (".onnx.json", "application/json")):
            local = source / f"{basename}{suffix}"
            key = f"{piper_tts.PIPER_MODEL_PREFIX}/{local.name}"
            if not local.exists() or local.stat().st_size == 0:
                print(f"[PIPER R2] MISSING {local}")
                failures += 1
                continue
            if not args.force and r2_storage.object_exists(key):
                print(f"[PIPER R2] EXISTS  {key}")
                skipped += 1
                continue
            r2_storage.upload_bytes(key, local.read_bytes(), content_type)
            print(f"[PIPER R2] UPLOAD  {key} ({local.stat().st_size} bytes)")
            uploaded += 1

    print(f"[PIPER R2] done: {uploaded} uploaded, {skipped} already present, "
          f"{failures} missing ({source})")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
