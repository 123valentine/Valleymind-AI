"""Shared Hugging Face Router and ZeroGPU Space connectors.

The Router calls go through ``huggingface_hub.InferenceClient`` (which uses
``router.huggingface.co`` internally); Space calls go through
``gradio_client.Client``. Imports are lazy so an unavailable optional client
only disables this provider — the outer failover chain keeps working.

Upstream detail is internal only. Callers translate exhausted chains into
provider-neutral user copy.
"""

from __future__ import annotations

import base64
import io
import os
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any, Callable

import requests

# Credit/quota/permission failures are the normal reason to try a free Space.
CREDIT_STATUS_CODES = {400, 401, 402, 403, 408, 409, 410, 425, 429}
_CREDIT_TEXT_RE = re.compile(
    r"(credit|quota|billing|payment|insufficient|unauthori[sz]ed|forbidden|"
    r"rate.?limit|too many requests|exceeded|no payment method)",
    re.IGNORECASE,
)
_HANDOFF_TEXT_RE = re.compile(
    r"(timeout|timed? ?out|queue|overloaded|busy|deprecated|no longer supported|"
    r"not supported|gone|server error|service unavailable|bad gateway|temporarily "
    r"unavailable|generation failed)",
    re.IGNORECASE,
)


def hf_token() -> str:
    return (os.getenv("HF_TOKEN") or "").strip()


def _status_code(error: Any) -> int | None:
    for attr in ("status_code", "code", "http_status"):
        value = getattr(error, attr, None)
        if isinstance(value, int):
            return value
    response = getattr(error, "response", None)
    if response is not None:
        for attr in ("status_code", "code", "http_status"):
            value = getattr(response, attr, None)
            if isinstance(value, int):
                return value
    if isinstance(error, dict):
        for key in ("status", "status_code", "code"):
            value = error.get(key)
            if isinstance(value, int):
                return value
    return None


def is_credit_error(error: Any) -> bool:
    """True for quota/credit/permission failures that justify a free Space."""
    status = _status_code(error)
    if status is not None and status in CREDIT_STATUS_CODES:
        return True
    return bool(_CREDIT_TEXT_RE.search(str(error)))


_ZEROGPU_QUOTA_RE = re.compile(
    r"(exceeded your free zero.?gpu quota|zero.?gpu quota)", re.IGNORECASE
)


def is_zero_gpu_quota_error(error: Any) -> bool:
    """True when the shared free GPU quota is exhausted for this token."""
    return bool(_ZEROGPU_QUOTA_RE.search(str(error)))


def is_handoff_error(error: Any) -> bool:
    """True when this failure should advance to the next availability tier."""
    if is_credit_error(error):
        return True
    status = _status_code(error)
    if status is not None and 500 <= status <= 599:
        return True
    if _HANDOFF_TEXT_RE.search(str(error)):
        return True
    return any(word in type(error).__name__.lower() for word in ("timeout", "connecterror"))


def inference_client(token: str | None = None):
    """``InferenceClient`` routes through router.huggingface.co automatically."""
    from huggingface_hub import InferenceClient

    return InferenceClient(token=token or hf_token())


def space_client(space: str, token: str | None = None, verbose: bool = False):
    from gradio_client import Client

    return Client(space, token=token or hf_token(), verbose=verbose)


def space_api(space: str, token: str | None = None) -> dict[str, Any]:
    """Return the Space's live Gradio schema for endpoint inspection/probes."""
    client = space_client(space, token=token, verbose=False)
    return client.view_api(return_format="dict", print_info=False) or {}


def pil_to_bytes(image: Any) -> bytes:
    """Normalise an InferenceClient image result into PNG bytes."""
    if isinstance(image, (bytes, bytearray)):
        return bytes(image)
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    return buffer.getvalue()


def _normalise(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", label.lower()).strip()


def _is_image_param(parameter: Any) -> bool:
    if not isinstance(parameter, dict):
        return False
    key = _normalise(str(parameter.get("label") or parameter.get("name") or ""))
    return any(word in key for word in (
        "image", "photo", "upload", "reference", "first frame", "input frame"
    ))


def _is_prompt_param(parameter: Any) -> bool:
    if not isinstance(parameter, dict):
        return False
    key = _normalise(str(parameter.get("label") or parameter.get("name") or ""))
    if key in ("prompt", "edit prompt", "text prompt", "instruction", "caption"):
        return True
    return key.startswith("prompt") and not any(
        word in key for word in ("negative", "enhance", "rewrite")
    )


def _endpoint_score(name: str, info: dict[str, Any], prefer_image: bool) -> int:
    """Rank real generation endpoints above upload/dimension helper functions."""
    lowered = name.lower()
    if any(word in lowered for word in (
        "handle", "upload", "update", "set_dims", "lambda", "config", "login", "status", "dims"
    )):
        return -1
    parameters = info.get("parameters") or []
    if not any(_is_prompt_param(p) for p in parameters):
        return -1
    has_image = any(_is_image_param(p) for p in parameters)
    if prefer_image and not has_image:
        return -1
    score = 0
    for word in ("generate", "infer", "run", "predict"):
        if word in lowered:
            score += 5
    if "text_to_video" in lowered:
        score += 6 if not prefer_image else 1
    if "image_to_video" in lowered:
        score += 6 if prefer_image else 1
    if "video" in lowered:
        score += 2
    if has_image and prefer_image:
        score += 3
    return score


def _pick_endpoint(api: dict[str, Any], prefer_image: bool = False) -> tuple[str | None, dict[str, Any]]:
    """Choose a generation endpoint from the Space's current Gradio schema.

    Helper functions such as ``/handle_image_upload_for_dims`` appear before the
    real generators in several LTX Spaces. Only endpoints with a prompt (and,
    for edits, an image input) qualify, so an attached photo always reaches the
    image-to-video endpoint rather than a dimension helper or text-only path.
    """
    endpoints = (api or {}).get("named_endpoints") or {}
    ranked = [
        (_endpoint_score(name, info, prefer_image), name, info)
        for name, info in endpoints.items()
        if isinstance(info, dict)
    ]
    ranked = [item for item in ranked if item[0] >= 0]
    if not ranked:
        return None, {}
    ranked.sort(key=lambda item: item[0], reverse=True)
    _, name, info = ranked[0]
    return name, info


def _param_key(parameter: dict[str, Any], label: str) -> str:
    """Gradio.predict wants the schema's parameter_name, not its display label."""
    return str(parameter.get("parameter_name") or parameter.get("name") or label)


def _image_input(path: str | None):
    """Gradio 5+ expects a FileData payload rather than a bare file path."""
    if not path:
        return None
    try:
        from gradio_client import handle_file
    except ImportError:
        return path
    return handle_file(path)


def _bounded_number(parameter: dict[str, Any], value: float) -> float | int:
    """Honor numeric ranges Gradio publishes in the parameter schema."""
    schema_type = parameter.get("type")
    description = schema_type.get("description", "") if isinstance(schema_type, dict) else ""
    match = re.search(
        r"between\s+(-?\d+(?:\.\d+)?)\s+and\s+(-?\d+(?:\.\d+)?)",
        str(description),
        re.IGNORECASE,
    )
    if match:
        low, high = (float(match.group(1)), float(match.group(2)))
        value = min(high, max(low, float(value)))
    if float(value).is_integer():
        return int(value)
    return round(float(value), 3)


def _predict_kwargs(
    endpoint: dict[str, Any],
    prompt: str,
    image_path: str | None,
    size: tuple[int, int],
) -> dict[str, Any] | None:
    """Map our inputs onto the parameter names the Space exposes today."""
    kwargs: dict[str, Any] = {}
    for parameter in endpoint.get("parameters") or []:
        if not isinstance(parameter, dict):
            continue
        label = str(parameter.get("label") or parameter.get("name") or "").strip()
        if not label:
            continue
        name = _param_key(parameter, label)
        key = _normalise(label)
        if "image" in key or "photo" in key or "upload" in key or "reference" in key:
            kwargs[name] = _image_input(image_path)
        elif key in ("prompt", "edit prompt", "text prompt", "instruction", "caption") or (
            key.startswith("prompt") and "enhance" not in key and "negative" not in key
        ):
            kwargs[name] = prompt
        elif key.startswith("height"):
            kwargs[name] = _bounded_number(parameter, size[1])
        elif key.startswith("width"):
            kwargs[name] = _bounded_number(parameter, size[0])
        elif key.startswith("duration"):
            kwargs[name] = _bounded_number(parameter, 4)
        elif key.startswith("randomize"):
            kwargs[name] = True
        elif key.startswith("seed"):
            kwargs[name] = _bounded_number(parameter, 0)
        elif "guidance" in key:
            kwargs[name] = _bounded_number(parameter, 7.0)
        elif "inference steps" in key or key in ("steps", "num steps"):
            kwargs[name] = _bounded_number(parameter, 24)
        elif parameter.get("required") is True:
            return None
        # Optional knobs (LoRA, decoder, guidance, booleans) keep their defaults.
    return kwargs


def _media_bytes(value: Any, depth: int = 0) -> bytes:
    """Find a generated file in any Gradio return shape."""
    if depth > 6:
        return b""
    if isinstance(value, dict):
        for key in ("path", "name", "video", "image", "file", "url", "data", "result"):
            if key in value:
                found = _media_bytes(value[key], depth + 1)
                if found:
                    return found
        for item in value.values():
            found = _media_bytes(item, depth + 1)
            if found:
                return found
    elif isinstance(value, (list, tuple)):
        for item in value:
            found = _media_bytes(item, depth + 1)
            if found:
                return found
    elif isinstance(value, str):
        if value.startswith("data:"):
            try:
                return base64.b64decode(value.partition(",")[2])
            except Exception:
                pass
        if os.path.exists(value):
            try:
                return Path(value).read_bytes()
            except OSError:
                pass
        if value.startswith(("http://", "https://")):
            try:
                response = requests.get(value, timeout=60)
                if response.status_code == 200 and response.content:
                    return response.content
            except Exception:
                pass
    elif isinstance(value, (bytes, bytearray)) and len(value) > 64:
        return bytes(value)
    return b""


def _bounded(call: Callable[[], Any], timeout: int) -> Any:
    """Bound a blocking Space call so queue timeouts hand off promptly."""
    if not timeout or timeout <= 0:
        return call()
    pool = ThreadPoolExecutor(max_workers=1)
    future = None
    try:
        future = pool.submit(call)
        return future.result(timeout=timeout)
    except FutureTimeout as exc:
        if future is not None:
            future.cancel()
        raise TimeoutError("Space request timed out") from exc
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def space_media(
    space: str,
    prompt: str,
    image_bytes: bytes | None = None,
    size: tuple[int, int] = (1024, 1024),
    timeout: int = 240,
) -> bytes:
    """Generate media through a ZeroGPU Space using its live Gradio schema."""
    client = space_client(space)
    api = client.view_api(return_format="dict", print_info=False)
    name, endpoint = _pick_endpoint(api, prefer_image=image_bytes is not None)
    if not name:
        raise RuntimeError("Space exposed no generation endpoint")

    temp_path = ""
    if image_bytes is not None:
        handle = tempfile.NamedTemporaryFile(prefix="vm-hf-ref-", suffix=".png", delete=False)
        handle.write(image_bytes)
        handle.close()
        temp_path = handle.name
    try:
        kwargs = _predict_kwargs(endpoint, prompt, temp_path or None, size)
        if kwargs is None:
            raise RuntimeError("Space endpoint signature did not match the request")
        result = _bounded(lambda: client.predict(api_name=name, **kwargs), timeout)
        media = _media_bytes(result)
        if not media:
            raise RuntimeError("Space returned no media file")
        return media
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


# ── Lightweight 16 GB CPU Studio Space ─────────────────────────────────────
# This worker is deliberately separate from the GPU Router/Space chain: it
# handles local-style synthesis (LCM text/image) and explicit face swaps, while
# stickers/captions/cutaways stay in the deterministic Pillow/FFmpeg engine.
HF_CPU_STUDIO_URL = os.getenv(
    "HF_CPU_STUDIO_URL",
    "https://valentineegbujie-comfy-video-server.hf.space",
).rstrip("/")
HF_CPU_IMAGE_MODEL = "OpenVINO/LCM_Dreamshaper_v7-fp16-ov"
HF_CPU_FACE_MODEL = "buffalo_l"
HF_CPU_SWAPPER_MODEL = "inswapper_128.onnx"


def cpu_studio_url() -> str:
    """Current CPU worker base URL (env override wins for local/staging)."""
    return str(os.getenv("HF_CPU_STUDIO_URL") or HF_CPU_STUDIO_URL).rstrip("/")


def cpu_headers() -> dict[str, str]:
    """Bearer auth headers; the Space rejects generation calls without a token."""
    token = hf_token()
    headers = {"Accept": "application/json, image/png, video/mp4"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def cpu_studio_enabled() -> bool:
    """True when a token is available and the worker has not been disabled."""
    disabled = os.getenv("HF_CPU_STUDIO_DISABLED", "").strip().lower()
    return bool(cpu_studio_url()) and bool(hf_token()) and disabled not in ("1", "true", "yes")


def _cpu_timeout(default: int) -> int:
    try:
        return max(30, int(os.getenv("HF_CPU_STUDIO_TIMEOUT", str(default))))
    except (TypeError, ValueError):
        return default


def _cpu_post(path: str, *, files=None, data=None, timeout: int = 300) -> requests.Response:
    response = requests.post(
        f"{cpu_studio_url()}{path}",
        headers=cpu_headers(), files=files, data=data,
        timeout=_cpu_timeout(timeout),
    )
    if response.status_code != 200:
        try:
            detail = str((response.json() or {}).get("detail") or "")
        except Exception:
            detail = str(getattr(response, "text", ""))[:200]
        raise RuntimeError(f"CPU Studio HTTP {response.status_code}: {detail[:200]}")
    return response


def _cpu_media(response: requests.Response, *, kind: str) -> bytes:
    payload = response.content or b""
    if not payload:
        raise RuntimeError(f"CPU Studio returned no {kind}")
    content_type = str(response.headers.get("content-type") or "").lower()
    if "json" in content_type:
        try:
            detail = str((response.json() or {}).get("detail") or "CPU Studio request failed")
        except Exception:
            detail = "CPU Studio request failed"
        raise RuntimeError(detail[:200])
    if kind == "image" and not payload.startswith(b"\x89PNG"):
        raise RuntimeError("CPU Studio returned an image that could not be decoded")
    if kind == "video" and b"ftyp" not in payload[:32]:
        raise RuntimeError("CPU Studio returned a video that could not be decoded")
    return payload


def cpu_health(timeout: int = 30) -> dict[str, Any]:
    """Public readiness probe; never requires the bearer token."""
    response = requests.get(
        f"{cpu_studio_url()}/health", timeout=_cpu_timeout(timeout))
    if response.status_code != 200:
        raise RuntimeError(f"CPU Studio health HTTP {response.status_code}")
    payload = response.json()
    return payload if isinstance(payload, dict) else {}


def _lcm_steps(steps: int | None) -> int:
    try:
        return max(4, min(6, int(steps or 5)))
    except (TypeError, ValueError):
        return 5


def cpu_generate(
    prompt: str, size: tuple[int, int] = (768, 768),
    steps: int | None = None, timeout: int = 300,
) -> bytes:
    """Text-to-image on the OpenVINO LCM CPU pipeline. Returns PNG bytes."""
    text = str(prompt or "").strip()
    if not text:
        raise RuntimeError("A prompt is required for CPU image generation")
    response = _cpu_post("/cpu_generate", data={
        "prompt": text,
        "width": str(max(256, min(1536, int(size[0])))),
        "height": str(max(256, min(1536, int(size[1])))),
        "steps": str(_lcm_steps(steps)),
    }, timeout=timeout)
    return _cpu_media(response, kind="image")


def cpu_generate_image(*args, **kwargs) -> bytes:
    """Descriptive alias for :func:`cpu_generate`."""
    return cpu_generate(*args, **kwargs)


def cpu_edit_image(
    prompt: str, image_bytes: bytes, *, size: tuple[int, int] | None = None,
    strength: float = 0.65, steps: int | None = None, timeout: int = 300,
) -> bytes:
    """Generative image-to-image edit on the CPU worker. Returns PNG bytes."""
    text = str(prompt or "").strip()
    if not text or not image_bytes:
        raise RuntimeError("CPU image editing needs both a photo and a prompt")
    data = {
        "prompt": text,
        "strength": str(max(0.05, min(1.0, float(strength)))),
        "steps": str(_lcm_steps(steps)),
    }
    if size:
        data["width"] = str(int(size[0]))
        data["height"] = str(int(size[1]))
    response = _cpu_post(
        "/cpu_edit_image", files={"image": ("source.png", image_bytes, "image/png")},
        data=data, timeout=timeout)
    return _cpu_media(response, kind="image")


def cpu_faceswap_video(
    video_bytes: bytes, face_bytes: bytes, *, fps: int = 12,
    max_frames: int = 600, timeout: int = 600,
) -> bytes:
    """Swap the target face onto video frames. Returns MP4 bytes with audio."""
    if not video_bytes or not face_bytes:
        raise RuntimeError("Face swapping needs both a video and a target face photo")
    response = _cpu_post("/cpu_faceswap_video", files={
        "video": ("source.mp4", video_bytes, "video/mp4"),
        "face": ("face.png", face_bytes, "image/png"),
    }, data={"fps": str(max(4, min(24, int(fps)))),
             "max_frames": str(max(1, int(max_frames)))}, timeout=timeout)
    return _cpu_media(response, kind="video")
