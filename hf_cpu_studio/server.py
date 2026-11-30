"""Lightweight CPU-only media worker for the ValleyMind Studio crew.

Runs OpenVINO LCM image generation/editing and insightface CPU face swaps behind
authenticated FastAPI endpoints. Every heavy dependency is imported lazily so
``/health`` answers immediately and a missing optional package never stops the
Space from booting.
"""

from __future__ import annotations

import asyncio
import io
import os
import secrets
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import Response

APP_TITLE = "Comfy Video Server (CPU Studio)"
APP_PORT = 7860  # Hugging Face Docker Space app_port; see Dockerfile CMD.
IMAGE_MODEL = os.getenv("HF_CPU_IMAGE_MODEL", "OpenVINO/LCM_Dreamshaper_v7-fp16-ov")
FACE_MODEL = os.getenv("HF_CPU_FACE_MODEL", "buffalo_l")
SWAPPER_MODEL = os.getenv("HF_CPU_SWAPPER_MODEL", "inswapper_128.onnx")
CACHE_DIR = Path(os.getenv("HF_HOME", "/tmp/hf_cache"))
FACE_ROOT = Path(os.getenv("INSIGHTFACE_ROOT", str(CACHE_DIR / "insightface")))
DEFAULT_STEPS = int(os.getenv("HF_CPU_LCM_STEPS", "5"))

app = FastAPI(title=APP_TITLE, version="1.0.0")

_CACHE: dict[str, Any] = {}
_LOCKS: dict[str, threading.Lock] = {
    "text": threading.Lock(),
    "edit": threading.Lock(),
    "face": threading.Lock(),
}


def _clamp_steps(steps: int | None) -> int:
    """LCM needs only a handful of steps; keep them inside the 4-6 window."""
    try:
        return max(4, min(6, int(steps or DEFAULT_STEPS)))
    except (TypeError, ValueError):
        return DEFAULT_STEPS


def _cached(key: str, loader: Callable[[], Any]) -> Any:
    """Lazy, thread-safe, process-wide model cache (one model per key)."""
    if key in _CACHE:
        return _CACHE[key]
    with _LOCKS[key]:
        if key not in _CACHE:
            _CACHE[key] = loader()
        return _CACHE[key]


def _load_text_pipeline():
    try:
        from optimum.openvino import OVLatentConsistencyModelPipeline
    except ImportError as exc:
        raise RuntimeError("OpenVINO LCM text pipeline is unavailable") from exc
    return OVLatentConsistencyModelPipeline.from_pretrained(IMAGE_MODEL, cache_dir=str(CACHE_DIR))


def _load_edit_pipeline():
    try:
        from optimum.openvino import OVLatentConsistencyModelImg2ImgPipeline
    except ImportError as exc:
        raise RuntimeError("OpenVINO LCM image-to-image pipeline is unavailable") from exc
    return OVLatentConsistencyModelImg2ImgPipeline.from_pretrained(
        IMAGE_MODEL, cache_dir=str(CACHE_DIR))


def _load_face_models():
    try:
        from insightface.app import FaceAnalysis
        from insightface.model_zoo import get_model
    except ImportError as exc:
        raise RuntimeError("insightface CPU face swap is unavailable") from exc
    FACE_ROOT.mkdir(parents=True, exist_ok=True)
    detector = FaceAnalysis(
        name=FACE_MODEL, root=str(FACE_ROOT), providers=["CPUExecutionProvider"])
    detector.prepare(ctx_id=-1, det_size=(640, 640))
    try:
        swapper = get_model(
            SWAPPER_MODEL, root=str(FACE_ROOT), download=True, download_zip=False,
            providers=["CPUExecutionProvider"])
    except TypeError:
        # Older insightface releases do not accept the root/providers keywords.
        swapper = get_model(SWAPPER_MODEL, download=True, download_zip=False)
    return detector, swapper


async def require_hf_token(authorization: str | None = Header(default=None)) -> None:
    """Bearer auth shared by every generation endpoint."""
    expected = os.getenv("HF_TOKEN", "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="HF_TOKEN is not configured on this worker.")
    scheme, _, supplied = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(supplied.strip(), expected):
        raise HTTPException(
            status_code=401, detail="Bearer token required.",
            headers={"WWW-Authenticate": "Bearer"})


def _png_bytes(image: Any) -> bytes:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    return buffer.getvalue()


def _run(command: list[str]) -> None:
    result = subprocess.run(command, capture_output=True, text=True, timeout=900)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[-600:]
        raise RuntimeError(f"ffmpeg failed: {detail}")


def _extract_face_embedding(detector: Any, photo_path: str):
    import cv2

    image = cv2.imread(photo_path)
    if image is None:
        raise RuntimeError("The target face photo could not be decoded.")
    faces = detector.get(image)
    if not faces:
        raise RuntimeError("No face was found in the target photo.")
    largest = max(
        faces,
        key=lambda face: (face.bbox[2] - face.bbox[0]) * (face.bbox[3] - face.bbox[1]),
    )
    return largest.embedding


def _swap_faces(video_path: str, face_path: str, output_path: str,
                fps: int, max_frames: int) -> None:
    import cv2

    detector, swapper = _cached("face", _load_face_models)
    embedding = _extract_face_embedding(detector, face_path)
    work = Path(video_path).parent
    frames = work / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    pattern = str(frames / "frame_%06d.png")

    rate = max(4, min(24, int(fps or 12)))
    _run([
        "ffmpeg", "-y", "-loglevel", "error", "-i", video_path,
        "-vf", f"fps={rate},scale=960:-2", "-frames:v", str(max(1, int(max_frames or 600))),
        pattern,
    ])
    source_frames = sorted(frames.glob("frame_*.png"))
    if not source_frames:
        raise RuntimeError("The uploaded video contained no decodable frames.")
    for source in source_frames:
        frame = cv2.imread(str(source))
        if frame is None:
            continue
        detected = detector.get(frame)
        for found in detected:
            frame = swapper.get(frame, found, embedding, paste_back=True)
        cv2.imwrite(str(source), frame)

    # Map the re-encoded frames as video and copy the original audio stream
    # verbatim: no re-encoding, no drift, no quality loss on the soundtrack.
    _run([
        "ffmpeg", "-y", "-loglevel", "error", "-framerate", str(rate),
        "-i", pattern, "-i", video_path,
        "-map", "0:v:0", "-map", "1:a?",
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-c:a", "copy", "-shortest", output_path,
    ])


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": APP_TITLE,
        "device": "cpu",
        "cache_dir": str(CACHE_DIR),
        "models": {
            "image": {"id": IMAGE_MODEL, "loaded": "text" in _CACHE},
            "image_edit": {"id": IMAGE_MODEL, "loaded": "edit" in _CACHE},
            "face_swap": {
                "detector": FACE_MODEL, "swapper": SWAPPER_MODEL,
                "loaded": "face" in _CACHE,
            },
        },
        "steps": _clamp_steps(DEFAULT_STEPS),
    }


@app.post("/cpu_generate")
async def cpu_generate(
    prompt: str = Form(...),
    width: int = Form(768),
    height: int = Form(768),
    steps: int = Form(DEFAULT_STEPS),
    _authorized: None = Depends(require_hf_token),
) -> Response:
    text = prompt.strip()
    if not text:
        raise HTTPException(status_code=400, detail="A prompt is required.")
    pipeline = _cached("text", _load_text_pipeline)
    image = await asyncio.to_thread(
        lambda: pipeline(
            prompt=text,
            width=max(256, min(1536, int(width))),
            height=max(256, min(1536, int(height))),
            num_inference_steps=_clamp_steps(steps),
        ).images[0]
    )
    return Response(content=_png_bytes(image), media_type="image/png")


@app.post("/cpu_edit_image")
async def cpu_edit_image(
    image: UploadFile = File(...),
    prompt: str = Form(...),
    strength: float = Form(0.65),
    steps: int = Form(DEFAULT_STEPS),
    _authorized: None = Depends(require_hf_token),
) -> Response:
    from PIL import Image

    text = prompt.strip()
    if not text:
        raise HTTPException(status_code=400, detail="An edit prompt is required.")
    original = await image.read()
    if not original:
        raise HTTPException(status_code=400, detail="An image upload is required.")
    source = Image.open(io.BytesIO(original)).convert("RGB")
    pipeline = _cached("edit", _load_edit_pipeline)

    def render():
        kwargs = {
            "image": source,
            "prompt": text,
            "num_inference_steps": _clamp_steps(steps),
        }
        try:
            kwargs["strength"] = max(0.05, min(1.0, float(strength)))
            return pipeline(**kwargs).images[0]
        except TypeError:
            kwargs.pop("strength", None)
            return pipeline(**kwargs).images[0]

    edited = await asyncio.to_thread(render)
    return Response(content=_png_bytes(edited), media_type="image/png")


@app.post("/cpu_faceswap_video")
async def cpu_faceswap_video(
    video: UploadFile = File(...),
    face: UploadFile = File(...),
    fps: int = Form(12),
    max_frames: int = Form(600),
    _authorized: None = Depends(require_hf_token),
) -> Response:
    import tempfile

    target = await face.read()
    source_video = await video.read()
    if not target or not source_video:
        raise HTTPException(status_code=400, detail="Both a video and a face photo are required.")
    with tempfile.TemporaryDirectory(prefix="vm_cpu_swap_") as folder:
        work = Path(folder)
        video_path = work / "upload.mp4"
        face_path = work / "face.png"
        output_path = work / "swapped.mp4"
        video_path.write_bytes(source_video)
        face_path.write_bytes(target)
        await asyncio.to_thread(
            _swap_faces, str(video_path), str(face_path), str(output_path),
            int(fps), int(max_frames))
        return Response(content=output_path.read_bytes(), media_type="video/mp4")
