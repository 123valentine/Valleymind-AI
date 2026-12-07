"""Resilient image generation and identity-preserving reference editing.

Automatic chain:
    1. Our own Hugging Face Comfy CPU Space
       (``valentineegbujie-comfy-video-server.hf.space``) as the primary
       provider for both text-to-image and image-to-image
    2. Google AI Studio ``gemini-2.5-flash-image`` when explicitly requested
    3. Hugging Face (Inference Providers, then free ZeroGPU Kontext/schnell
       Spaces inspected through ``gradio_client.view_api``) for edits when
       ``HF_TOKEN`` is available
    4. Pollinations ``kontext`` (edits, authenticated only) or ``flux`` (text)
       as the fast backup

An edit never falls back to a text-only model or an unauthenticated image host:
without an identity-preserving path the reference photo is preserved and a
clean retry message is returned. Provider names never appear in user-facing
copy; all provider detail is internal and only logged server-side.
"""

import base64
import os
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import requests

from core import hf_connectors
from core.config import PROJECT_ROOT
from core.failover import GENERIC_PROVIDER_ERROR, is_retryable_provider_error


# A reference photo is never replaced with an unrelated face. When every
# identity-preserving path is busy, the UI keeps the attachment and asks for a
# retry without naming any provider.
REFERENCE_EDIT_RETRY_MESSAGE = (
    "Your photo is still attached, but editing is busy right now. "
    "Please try again in a moment."
)


GENERATED_DIR = PROJECT_ROOT / "static" / "generated"
POLLINATIONS_BASE = "https://image.pollinations.ai/prompt"
POLLINATIONS_GEN_BASE = "https://gen.pollinations.ai/image"
GEMINI_IMAGE_BASE = os.getenv(
    "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta"
).rstrip("/")
GEMINI_IMAGE_MODEL = os.getenv("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image")
HF_KONTEXT_MODEL = "black-forest-labs/FLUX.1-Kontext-dev"
HF_SCHNELL_MODEL = "black-forest-labs/FLUX.1-schnell"
COMFY_SPACE_IMAGE_URL = (
    os.getenv("COMFY_VIDEO_SERVER_URL")
    or os.getenv("COMFY_SPACE_IMAGE_URL")
    or "https://valentineegbujie-comfy-video-server.hf.space"
).rstrip("/")
# Free ZeroGPU editing Spaces tried before any authenticated backup. Each is
# inspected with view_api() at call time so handle_file/prompt/seed/guidance
# match the live Space signature.
HF_ZEROGPU_IMAGE_SPACES = (
    os.getenv("HF_IMAGE_ZEROGPU_SPACE", "prithivMLmods/FLUX.1-Kontext-Photo-Mate-v2"),
    "black-forest-labs/FLUX.1-Kontext-Dev",
    "Qwen/Qwen-Image-Edit",
)
# Watermark-free text-to-image Spaces tried before the free image host.
HF_ZEROGPU_TEXT_SPACES = (
    os.getenv("HF_IMAGE_TEXT_ZEROGPU_SPACE", "black-forest-labs/FLUX.1-schnell"),
    "black-forest-labs/FLUX.1-dev",
)

# Anonymous, key-free hosting used only to give the no-key image-to-image
# fallback a public HTTP(S) reference URL. Expire links quickly.
TEMP_IMAGE_HOST = os.getenv("VM_TEMP_IMAGE_HOST", "https://0x0.st").rstrip("/")
TEMP_IMAGE_FALLBACK_HOST = "https://litterbox.catbox.moe/resources/internals/api.php"

MAX_REFERENCE_BYTES = 12 * 1024 * 1024

# Strict (connect, read) budgets for every external image call. A multiplied
# requests timeout is NOT enough: the Space can accept the TCP connection and
# then never send a byte, so the read budget is what actually bounds a hang.
COMFY_SPACE_CONNECT_TIMEOUT = float(os.getenv("COMFY_SPACE_CONNECT_TIMEOUT", "10"))
# A warm 512px / 4-step render on the 2-vCPU Space takes ~16–26s wall. A cold
# Space (first request after sleep) can take up to ~150s for model load +
# inference. 150s read covers the cold case; the 35s wake-poll + retry in
# ``_wake_comfy_space`` handles the 502/503/504 cold-start path before the
# read timeout even fires. The app stage deadline (180s) sits just above it so
# a normal slow render completes, while a wedged Space is abandoned and the
# fast Pollinations backup takes over.
COMFY_SPACE_IMAGE_TIMEOUT = float(os.getenv("COMFY_SPACE_IMAGE_TIMEOUT", "150"))
# A sleeping CPU Space accepts the TCP connection but needs tens of seconds to
# boot its worker. Poll ``/health`` for up to this long before the single retry
# so the wake wait is spent once, not repeated on every doomed POST.
COMFY_SPACE_WAKE_TIMEOUT = float(os.getenv("COMFY_SPACE_WAKE_TIMEOUT", "35"))
# Default to 1024px for coherent, detailed product/portrait renders. The Space
# and server both support 1024px; lower via COMFY_SPACE_MAX_DIMENSION=512 only
# if you need faster CPU-only renders and can accept lower detail.
COMFY_SPACE_MAX_DIMENSION = int(os.getenv("COMFY_SPACE_MAX_DIMENSION", "1024"))
IMAGE_BACKUP_CONNECT_TIMEOUT = float(os.getenv("IMAGE_BACKUP_CONNECT_TIMEOUT", "10"))
IMAGE_BACKUP_READ_TIMEOUT = float(os.getenv("IMAGE_BACKUP_READ_TIMEOUT", "45"))

IDENTITY_PRESERVATION_INSTRUCTIONS = (
    "Using the attached photo as the identity reference, preserve the subject's "
    "exact facial identity, natural skin texture, complexion, facial structure, "
    "facial proportions and front-facing likeness. Do not artificially smooth, "
    "reshape, beautify, rotate, turn, age or change their face or skin tone; they "
    "must remain recognisably the same person looking toward the camera. Change "
    "only the requested outfit, pose, lighting or background."
)


def _ensure_dir():
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)


def _save_image(data: bytes, ext: str = "png") -> str:
    _ensure_dir()
    if ext not in ("png", "jpeg", "jpg", "webp", "gif"):
        ext = "png"
    filename = f"{uuid.uuid4().hex}_{datetime.now():%Y%m%d%H%M%S}.{ext}"
    filepath = GENERATED_DIR / filename
    filepath.write_bytes(data)
    print(f"[IMAGE GEN] Saved {filepath}")
    return f"/static/generated/{filename}"


def _call_gemini_text(prompt, system_prompt, api_key, model="gemini-2.0-flash", timeout=15) -> str:
    from core.cost_control import provider_blocked, record_error, record_success
    if provider_blocked("gemini"):
        raise RuntimeError("Gemini: free quota unavailable")
    gemini_base_url = os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    payload = {
        "contents": [{"parts": [{"text": prompt}], "role": "user"}],
        "system_instruction": {"parts": [{"text": system_prompt}]},
    }
    response = requests.post(
        f"{gemini_base_url}/models/{model}:generateContent?key={api_key}",
        json=payload,
        timeout=timeout,
    )
    if response.status_code != 200:
        record_error("gemini", status_code=response.status_code, body=response.text[:200])
        raise RuntimeError(f"Gemini text HTTP {response.status_code}: {response.text[:300]}")
    data = response.json()
    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini text returned empty candidates.")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts)
    record_success("gemini")
    return text.strip()


def _enhance_prompt(user_prompt: str, api_key: str) -> str:
    if not api_key:
        return user_prompt
    system = (
        "You are an expert prompt engineer for image generation. "
        "Rewrite the user's request into a detailed, vivid image-generation prompt. "
        "Add visual details like lighting, composition, color palette, mood, "
        "and artistic style. Preserve the user's original intent. "
        "Output ONLY the enhanced prompt — no preamble, no explanation, no quotes."
    )
    try:
        result = _call_gemini_text(user_prompt, system, api_key, timeout=15)
        enhanced = result.strip().strip('"').strip("'")
        if enhanced and len(enhanced) > len(user_prompt) * 0.5:
            print(f"[IMAGE GEN] Enhanced prompt: {enhanced[:120]}...")
            return enhanced
    except Exception as exc:
        print(f"[IMAGE GEN] Prompt enhancement failed: {exc}")
    return user_prompt


def _sanitize_prompt(prompt: str) -> str:
    prompt = str(prompt or "").strip()
    prompt = re.sub(r"[\x00-\x1f\x7f]", "", prompt)
    prompt = re.sub(r"\s+", " ", prompt)
    return prompt


def with_identity_guardrail(prompt: str) -> str:
    """Append the identity-preservation guardrail exactly once."""
    text = _sanitize_prompt(prompt)
    marker = "preserve the subject's exact facial identity"
    if marker.lower() in text.lower():
        return text
    return f"{text} {IDENTITY_PRESERVATION_INSTRUCTIONS}".strip()


# --- HF Space quality defaults (Bug 1) -------------------------------------
# The public CPU Space renders dark, muddy images by default. Every prompt
# that reaches it must carry bright/clear lighting cues (unless the user
# explicitly asked for dark/night) so the 8-step render lands on a clean,
# well-exposed result instead of a low-exposure muddy one.
_LIGHTING_CUE = (
    "bright, clear, well-lit, sharp focus, high quality, vibrant colors, "
    "clean composition, professional photography, soft natural light"
)
_DARK_CUES = (
    "dark", "night", "nocturnal", "moonlight", "moonlit", "low-light",
    "low light", "underexposed", "shadowy", "silhouette", "black and white",
    "black-and-white", "dusk", "dawn", "dim", "eerie", "spooky",
)
COMFY_SPACE_DEFAULT_NEGATIVE_PROMPT = (
    "blurry, dark, underexposed, muddy, low quality, distorted, pixelated, "
    "watermark, out of focus, deformed"
)
COMFY_SPACE_GUIDANCE_SCALE = 7.5


def _wants_dark_scene(prompt: str) -> bool:
    lowered = str(prompt or "").lower()
    return any(cue in lowered for cue in _DARK_CUES)


def with_lighting_cue(prompt: str) -> str:
    """Append bright/clear lighting cues unless a dark scene was requested."""
    text = _sanitize_prompt(prompt)
    if not text:
        return text
    if _wants_dark_scene(text):
        return text
    if _LIGHTING_CUE.split(",")[0] in text.lower():
        return text
    return f"{text}, {_LIGHTING_CUE}".strip()


def _parse_size(size, default=(1024, 1024)) -> tuple[int, int]:
    width, height = default
    try:
        if isinstance(size, dict):
            width = int(size.get("width") or default[0])
            height = int(size.get("height") or default[1])
        elif isinstance(size, (list, tuple)) and len(size) >= 2:
            width, height = int(size[0]), int(size[1])
        elif isinstance(size, str) and re.match(r"^\d+\s*[xX×]\s*\d+$", size.strip()):
            width, height = (int(part) for part in re.split(r"\s*[xX×]\s*", size.strip()))
    except (TypeError, ValueError):
        width, height = default
    width = max(256, min(1536, width or default[0]))
    height = max(256, min(1536, height or default[1]))
    return width, height


def _reference_parts(reference_image):
    """Return ``(bytes, url, mime)`` for raw bytes/data/base64/URL references."""
    if isinstance(reference_image, (bytes, bytearray, memoryview)):
        image_bytes = bytes(reference_image)
        if not image_bytes:
            raise RuntimeError("The attached reference image could not be read.")
        if len(image_bytes) > MAX_REFERENCE_BYTES:
            raise RuntimeError("The attached reference image is too large.")
        return image_bytes, "", "image/jpeg"
    if isinstance(reference_image, dict):
        raw = str(reference_image.get("data") or "").strip()
        mime = str(reference_image.get("mimeType") or reference_image.get("mime_type") or "").strip()
        url = str(reference_image.get("url") or "").strip()
    elif isinstance(reference_image, str):
        raw = reference_image.strip()
        mime, url = "", ""
    else:
        return None, "", ""

    if not raw and url.startswith(("http://", "https://")):
        return None, url, mime

    if raw.startswith(("http://", "https://")):
        return None, raw, mime

    if raw.startswith("data:"):
        header, _, payload = raw.partition(",")
        if not mime and ";" in header:
            mime = header[5:].split(";", 1)[0].strip()
        raw = payload.strip()

    if not raw:
        return None, url, mime
    try:
        image_bytes = base64.b64decode(raw, validate=False)
    except Exception:
        image_bytes = b""
    if not image_bytes:
        raise RuntimeError("The attached reference image could not be read.")
    if len(image_bytes) > MAX_REFERENCE_BYTES:
        raise RuntimeError("The attached reference image is too large.")
    return image_bytes, url, mime or "image/jpeg"


def _download_reference(url: str) -> tuple[bytes, str]:
    response = requests.get(url, timeout=(IMAGE_BACKUP_CONNECT_TIMEOUT, 30))
    if response.status_code != 200 or not response.content:
        raise RuntimeError(f"Reference image download failed: HTTP {response.status_code}")
    if len(response.content) > MAX_REFERENCE_BYTES:
        raise RuntimeError("The attached reference image is too large.")
    mime = response.headers.get("content-type", "image/jpeg").split(";")[0].strip()
    return response.content, mime or "image/jpeg"


def _host_reference_image(image_bytes: bytes, mime: str = "image/jpeg") -> str:
    """Give the key-free image-to-image path a short-lived public URL."""
    ext = {"image/png": "png", "image/webp": "webp", "image/gif": "gif"}.get(mime, "jpg")
    filename = f"vm-reference-{uuid.uuid4().hex}.{ext}"
    attempts = (
        (TEMP_IMAGE_HOST, "file", {"expires": "24"}),
        (TEMP_IMAGE_FALLBACK_HOST, "fileToUpload", {"reqtype": "fileupload", "time": "1h"}),
    )
    for endpoint, field, form in attempts:
        try:
            response = requests.post(
                endpoint,
                data=form,
                files={field: (filename, image_bytes, mime)},
                timeout=30,
            )
            hosted = response.text.strip()
            if response.status_code in (200, 201) and re.match(r"^https?://\S+$", hosted):
                print("[IMAGE FLOW] Reference image hosted for editing")
                return hosted
        except Exception as exc:
            print(f"[IMAGE FLOW] Reference hosting attempt skipped: {exc}")
    raise RuntimeError("Could not prepare the reference image for editing.")


def _content_extension(content_type: str, data: bytes) -> str:
    mime = str(content_type or "").split(";")[0].strip().lower()
    if mime.startswith("image/"):
        subtype = mime.split("/", 1)[1]
        return "jpg" if subtype == "jpeg" else subtype
    if data.startswith(b"\x89PNG"):
        return "png"
    if data.startswith(b"\xff\xd8"):
        return "jpg"
    return "png"


_PROVIDER_NAME_RE = re.compile(
    r"\b(?:google(?:\s+ai\s+studio)?|gemini|hugging\s*face|huggingface|"
    r"pollinations|flux(?:\.1)?(?:\s+kontext|\s+schnell)?|qwen|alibaba)\b",
    re.IGNORECASE,
)


def _scrub_provider_names(text: str) -> str:
    """Keep infrastructure names out of user-visible prompt/card copy."""
    return _PROVIDER_NAME_RE.sub("AI", _sanitize_prompt(text))


def _google_image_api_key(api_key: str | None = None) -> str:
    """Accept the app config key or any common Google key variable name."""
    candidates = (
        api_key,
        os.getenv("GEMINI_API_KEY"),
        os.getenv("GOOGLE_API_KEY"),
        os.getenv("GOOGLE_GENERATIVE_AI_API_KEY"),
    )
    for candidate in candidates:
        if candidate and str(candidate).strip():
            return str(candidate).strip()
    return ""


def _pollinations_api_key() -> str:
    return (os.getenv("POLLINATIONS_API_KEY") or "").strip()


def _pollinations_image_base() -> str:
    """Use the authenticated gen endpoint when a key exists, else the free host."""
    return POLLINATIONS_GEN_BASE if _pollinations_api_key() else POLLINATIONS_BASE


def _gemini_aspect_ratio(width: int, height: int) -> str:
    ratio = width / max(1, height)
    return min(
        ((1, "1:1"), (3 / 4, "3:4"), (4 / 3, "4:3"), (9 / 16, "9:16"), (16 / 9, "16:9")),
        key=lambda item: abs(ratio - item[0]),
    )[1]


def _extract_gemini_image(payload) -> tuple[bytes, str]:
    """Find inline image data in generateContent or interactions responses."""
    def walk(node):
        if isinstance(node, dict):
            inline = node.get("inlineData") or node.get("inline_data") or {}
            if isinstance(inline, dict):
                encoded = inline.get("data") or inline.get("b64_json")
                if encoded:
                    mime = inline.get("mimeType") or inline.get("mime_type") or "image/png"
                    return base64.b64decode(encoded), mime
            for key in ("outputImage", "output_image"):
                candidate = node.get(key)
                if isinstance(candidate, dict):
                    encoded = candidate.get("data") or candidate.get("b64_json")
                    if encoded:
                        mime = candidate.get("mimeType") or candidate.get("mime_type") or "image/png"
                        return base64.b64decode(encoded), mime
            for value in node.values():
                found = walk(value)
                if found:
                    return found
        elif isinstance(node, list):
            for value in node:
                found = walk(value)
                if found:
                    return found
        return None

    found = walk(payload)
    if not found:
        raise RuntimeError("Image response contained no image data.")
    return found


def _call_gemini_image(
    prompt: str,
    api_key: str | None = None,
    reference_bytes: bytes | None = None,
    mime: str = "image/jpeg",
    size=(1024, 1024),
    model_id: str | None = None,
    timeout: float | None = None,
) -> tuple[bytes, str]:
    key = _google_image_api_key(api_key)
    if not key:
        raise RuntimeError("Image provider key unavailable")

    parts = [{"text": prompt}]
    if reference_bytes is not None:
        parts.append(
            {
                "inline_data": {
                    "mime_type": mime or "image/jpeg",
                    "data": base64.b64encode(reference_bytes).decode("ascii"),
                }
            }
        )

    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "responseModalities": ["TEXT", "IMAGE"],
            "imageConfig": {"aspectRatio": _gemini_aspect_ratio(size[0], size[1])},
        },
    }
    model = model_id or GEMINI_IMAGE_MODEL
    url = f"{GEMINI_IMAGE_BASE}/models/{quote(model, safe='/')}:generateContent"
    try:
        read_timeout = float(timeout) if timeout is not None else IMAGE_BACKUP_READ_TIMEOUT
    except (TypeError, ValueError):
        read_timeout = IMAGE_BACKUP_READ_TIMEOUT
    response = requests.post(
        url,
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
        json=payload,
        timeout=(IMAGE_BACKUP_CONNECT_TIMEOUT, max(5.0, read_timeout)),
    )
    if response.status_code != 200:
        detail = str(getattr(response, "text", ""))[:300]
        raise RuntimeError(f"Image HTTP {response.status_code}: {detail}")
    return _extract_gemini_image(response.json())


def _call_inference_image(
    prompt: str,
    image_bytes: bytes | None = None,
    size=(1024, 1024),
    model_id: str | None = None,
) -> bytes:
    """Call the active Hugging Face Router through InferenceClient."""
    client = hf_connectors.inference_client()
    if image_bytes is not None:
        image = client.image_to_image(
            image_bytes,
            prompt=prompt,
            model=model_id or HF_KONTEXT_MODEL,
        )
    else:
        image = client.text_to_image(
            prompt=prompt,
            model=model_id or HF_SCHNELL_MODEL,
            width=int(size[0]),
            height=int(size[1]),
        )
    data = hf_connectors.pil_to_bytes(image)
    if not data:
        raise RuntimeError("Inference response contained no image")
    return data


def _call_zerogpu_image(
    prompt: str,
    image_bytes: bytes,
    size=(1024, 1024),
) -> bytes:
    """Free ZeroGPU editing fallback when Router credits/permissions fail."""
    last_error: Exception | None = None
    for space in HF_ZEROGPU_IMAGE_SPACES:
        try:
            data = hf_connectors.space_media(
                space,
                prompt=prompt,
                image_bytes=image_bytes,
                size=(int(size[0]), int(size[1])),
                timeout=int(os.getenv("HF_IMAGE_ZEROGPU_TIMEOUT", "60")),
            )
            if data:
                print("[IMAGE FLOW] ZeroGPU edit completed")
                return data
        except Exception as exc:
            last_error = exc
            print(f"[IMAGE FLOW] ZeroGPU edit attempt failed: {exc}")
            if hf_connectors.is_zero_gpu_quota_error(exc):
                break  # one shared quota; remaining Spaces cannot succeed
    raise last_error or RuntimeError("ZeroGPU editing unavailable")


def _call_zerogpu_text_image(
    prompt: str,
    size=(1024, 1024),
) -> bytes:
    """Free ZeroGPU text-to-image tier used before the image backup host."""
    last_error: Exception | None = None
    for space in HF_ZEROGPU_TEXT_SPACES:
        try:
            data = hf_connectors.space_media(
                space,
                prompt=prompt,
                image_bytes=None,
                size=(int(size[0]), int(size[1])),
                timeout=int(os.getenv("HF_IMAGE_ZEROGPU_TIMEOUT", "60")),
            )
            if data:
                print("[IMAGE FLOW] ZeroGPU text-to-image completed")
                return data
        except Exception as exc:
            last_error = exc
            print(f"[IMAGE FLOW] ZeroGPU text attempt failed: {exc}")
            if hf_connectors.is_zero_gpu_quota_error(exc):
                break  # one shared quota; remaining Spaces cannot succeed
    raise last_error or RuntimeError("ZeroGPU text-to-image unavailable")


def _call_hf_image(
    prompt: str,
    image_bytes: bytes | None = None,
    size=(1024, 1024),
    model_id: str | None = None,
    timeout: int = 120,
) -> tuple[bytes, str]:
    """Router inference first, then free ZeroGPU Spaces before any backup host."""
    if not hf_connectors.hf_token():
        raise RuntimeError("Cloud editing token unavailable")
    try:
        return _call_inference_image(prompt, image_bytes, size, model_id), "image/png"
    except Exception as exc:
        # Text requests use the free watermark-free ZeroGPU tier before the
        # outer Pollinations backup. Reference edits use the free Kontext tier
        # for any retryable outage, never a text-only image host.
        if image_bytes is None:
            print(f"[IMAGE FLOW] Router text unavailable, trying ZeroGPU: {exc}")
            return _call_zerogpu_text_image(prompt, size), "image/png"
        if not is_retryable_provider_error(exc):
            raise
        print(f"[IMAGE FLOW] Router edit unavailable, trying ZeroGPU: {exc}")
    return _call_zerogpu_image(prompt, image_bytes, size), "image/png"


def _wake_comfy_space(timeout: float | None = None) -> float:
    """Poll the Space ``/health`` endpoint until it is awake (bounded wait).

    A sleeping CPU Space accepts the TCP connection but can take tens of
    seconds to boot its model worker, which surfaces to the caller as a read
    timeout. Polling ``/health`` lets the Space finish booting before the one
    retry instead of spending that budget on a doomed POST. Returns the
    seconds spent waiting (0.0 when it was already awake). Never raises: a
    still-cold Space is handled by the caller's fail-fast path.
    """
    budget = (
        float(timeout) if timeout is not None else COMFY_SPACE_WAKE_TIMEOUT
    )
    health_url = f"{COMFY_SPACE_IMAGE_URL}/health"
    started = time.monotonic()
    deadline = started + max(0.0, budget)
    while True:
        try:
            probe = requests.get(health_url, timeout=(5.0, 10.0))
            if probe.status_code == 200:
                return time.monotonic() - started
        except requests.exceptions.RequestException:
            pass
        if time.monotonic() >= deadline:
            return time.monotonic() - started
        time.sleep(2.0)


def _call_comfy_space_image(
    prompt: str,
    image_bytes: bytes | None = None,
    size=(1024, 1024),
    steps: int = 8,
    strength: float = 0.65,
    timeout: float | None = None,
) -> bytes:
    """Call our HF Space unified image endpoint and return its PNG bytes.

    Every request uses a strict ``(connect, read)`` timeout pair: the previous
    single 120s timeout let a wedged Space hold the request (and the whole
    turn) open for minutes because it accepted the connection and then stalled
    without ever sending a response.

    A cold/sleeping Space that answers with a fast 502/503/504 (container still
    booting) triggers ``_wake_comfy_space`` (poll ``/health`` for up to
    ``COMFY_SPACE_WAKE_TIMEOUT``) followed by one retry. A read timeout means
    the Space is overloaded/queued, so the request fails fast instead of piling
    a second render onto its single lock; the caller then falls back to a quick
    backup host. Every stage logs ``[IMAGE_CHAIN]`` stage/url/status/elapsed/
    reason so a fallback is never silent.
    """
    # The Space is public, so it generates without any token. When a token is
    # configured it is still sent (private Space / higher quota), but its
    # absence is never allowed to skip the primary provider.
    token = hf_connectors.hf_token()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    max_dim = max(64, int(COMFY_SPACE_MAX_DIMENSION))
    width = max(64, min(max_dim, int(size[0] or max_dim)))
    height = max(64, min(max_dim, int(size[1] or max_dim)))
    width -= width % 8
    height -= height % 8
    payload = {
        "prompt": with_lighting_cue(prompt),
        "steps": max(1, min(50, int(steps or 8))),
        "guidance_scale": 7.5,
        "negative_prompt": (
            "blurry, dark, underexposed, muddy, low quality, distorted, pixelated, "
            "watermark, out of focus, deformed, malformed, bad anatomy, extra limbs, "
            "disfigured, ugly, lowres, artifact, oversaturated, noisy, cropped, "
            "nonsensical, abstract blob, cluttered, text, logo"
        ),
        "width": width,
        "height": height,
    }
    if image_bytes is not None:
        payload["image_base64"] = base64.b64encode(image_bytes).decode("ascii")
        payload["strength"] = max(0.05, min(0.95, float(strength or 0.65)))

    endpoint = f"{COMFY_SPACE_IMAGE_URL}/generate-image"
    # Strict connect+read budgets. `timeout` (if supplied) overrides the read
    # budget only; connect is always short so a dead host fails over quickly.
    try:
        read_timeout = float(timeout) if timeout is not None else COMFY_SPACE_IMAGE_TIMEOUT
    except (TypeError, ValueError):
        read_timeout = COMFY_SPACE_IMAGE_TIMEOUT
    request_timeout = (COMFY_SPACE_CONNECT_TIMEOUT, max(5.0, read_timeout))
    attempts = 2
    response = None
    last_detail = ""
    mode_label = "edit" if image_bytes is not None else "create"
    print(
        f"[ComfySpaceImageProvider] {mode_label} POST {endpoint} "
        f"size={width}x{height} steps={payload['steps']} "
        f"timeout=(connect={request_timeout[0]:.0f}s, read={request_timeout[1]:.0f}s)",
        flush=True,
    )
    woken = False  # track whether we've already waited for the Space to wake
    for attempt in range(1, attempts + 1):
        started = time.monotonic()
        try:
            response = requests.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=request_timeout,
            )
        except requests.exceptions.ReadTimeout:
            # A warm 512px render is ~16–26s, so a 150s read timeout means the
            # Space is overloaded, stuck, or its single render lock is already
            # busy. Retrying would only queue a second render behind that lock
            # (and, since the app stage deadline cannot kill this thread, could
            # leak a render past the 180s budget). Fail fast so the caller
            # falls back to a fast backup, and log the exact reason.
            elapsed = time.monotonic() - started
            last_detail = f"ReadTimeout after {elapsed:.1f}s"
            print(
                f"[IMAGE_CHAIN] stage={mode_label} url={endpoint} "
                f"status=TIMEOUT elapsed_ms={int(elapsed * 1000)} "
                f"reason={last_detail} — failing over to backup host",
                flush=True,
            )
            break
        except requests.exceptions.RequestException as exc:
            elapsed = time.monotonic() - started
            last_detail = f"{type(exc).__name__}: {exc}"
            print(
                f"[IMAGE_CHAIN] stage={mode_label} url={endpoint} "
                f"status=ERROR elapsed_ms={int(elapsed * 1000)} "
                f"reason={last_detail}",
                flush=True,
            )
            # Non-timeout connection errors — try the next attempt if available.
            continue
        else:
            elapsed = time.monotonic() - started
            if response.status_code == 200:
                print(
                    f"[ComfySpaceImageProvider] attempt {attempt}/{attempts} "
                    f"{mode_label} HTTP 200 in {elapsed:.1f}s",
                    flush=True,
                )
                break
            last_detail = (
                f"HTTP {response.status_code}: "
                f"{str(getattr(response, 'text', ''))[:300]}"
            )
            print(
                f"[ComfySpaceImageProvider] attempt {attempt}/{attempts} "
                f"{mode_label} {last_detail} (after {elapsed:.1f}s)",
                flush=True,
            )
            if response.status_code not in (502, 503, 504):
                break
            if attempt < attempts:
                print(
                    "[ComfySpaceImageProvider] HF Space looks asleep; waking "
                    f"then retrying once (budget {request_timeout[1]:.0f}s)...",
                    flush=True,
                )
                if not woken:
                    woken = True
                    wake_waited = _wake_comfy_space()
                    print(
                        f"[IMAGE_CHAIN] stage={mode_label} url={endpoint} "
                        f"status=WOKE elapsed_ms={int(wake_waited * 1000)} "
                        f"reason=502/503/504 wake-up complete — retrying",
                        flush=True,
                    )

    if response is None or response.status_code != 200:
        print(
            f"[IMAGE_CHAIN] stage={mode_label} url={endpoint} "
            f"status=FAIL reason={last_detail or 'no response'} — "
            f"failing over to backup host",
            flush=True,
        )
        raise RuntimeError(f"Image service unavailable ({last_detail or 'no response'})")

    print(
        f"[ComfySpaceImageProvider] success HTTP 200 — mode={mode_label} "
        f"endpoint={COMFY_SPACE_IMAGE_URL}"
    )
    body = response.json()
    if not isinstance(body, dict) or not body.get("ok"):
        print("[ComfySpaceImageProvider] ERROR: response JSON was not a successful image payload")
        raise RuntimeError("Image service returned an invalid response")
    encoded = str(body.get("image_base64") or "").strip()
    if not encoded:
        print("[ComfySpaceImageProvider] ERROR: response contained no image_base64 data")
        raise RuntimeError("Image service returned no image data")
    try:
        data = base64.b64decode(encoded, validate=False)
    except Exception as exc:
        print(f"[ComfySpaceImageProvider] ERROR: image_base64 decode failed — {exc}")
        raise RuntimeError("Image service returned unreadable image data") from exc
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        print("[ComfySpaceImageProvider] ERROR: payload did not start with a PNG signature")
        raise RuntimeError("Image service did not return a PNG")
    return data


CLOUDFLARE_ACCOUNT_ID = (os.getenv("CLOUDFLARE_ACCOUNT_ID") or "").strip()
CLOUDFLARE_API_TOKEN = (os.getenv("CLOUDFLARE_API_TOKEN") or "").strip()
CLOUDFLARE_FLUX_MODEL = os.getenv("CLOUDFLARE_IMAGE_MODEL", "@cf/black-forest-labs/flux-1-schnell").strip() or "@cf/black-forest-labs/flux-1-schnell"
try:
    CLOUDFLARE_IMAGE_TIMEOUT = max(5.0, min(float(os.getenv("CLOUDFLARE_IMAGE_TIMEOUT", "60")), 180.0))
except (TypeError, ValueError):
    CLOUDFLARE_IMAGE_TIMEOUT = 60.0


def _cloudflare_configured() -> bool:
    return bool((os.getenv("CLOUDFLARE_ACCOUNT_ID") or "").strip() and (os.getenv("CLOUDFLARE_API_TOKEN") or "").strip())


def _call_cloudflare_flux(prompt: str, steps: int = 8) -> bytes:
    """Generate an image with Cloudflare Workers AI Flux 1 Schnell."""
    account_id = (os.getenv("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    api_token = (os.getenv("CLOUDFLARE_API_TOKEN") or "").strip()
    if not account_id or not api_token:
        raise RuntimeError("Cloudflare Workers AI is not configured (missing CLOUDFLARE_ACCOUNT_ID/CLOUDFLARE_API_TOKEN).")

    model = (os.getenv("CLOUDFLARE_IMAGE_MODEL") or CLOUDFLARE_FLUX_MODEL).strip() or CLOUDFLARE_FLUX_MODEL
    url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }
    # Flux 1 Schnell on Workers AI accepts {prompt}; extra params can 400.
    payload = {"prompt": prompt}
    print(f"[CloudflareImage] request model={model}", flush=True)
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=CLOUDFLARE_IMAGE_TIMEOUT)
    except requests.RequestException as exc:
        raise RuntimeError(f"Cloudflare image request failed: {exc}") from exc

    if resp.status_code != 200:
        detail = ""
        try:
            detail = resp.text[:300]
        except Exception:
            detail = ""
        raise RuntimeError(f"Cloudflare image HTTP {resp.status_code}: {detail[:200]}")

    # Flux Schnell returns JSON {result:{image:"<base64>"}, success:true}
    content_type = (resp.headers.get("content-type") or "").lower()
    if "application/json" in content_type or (resp.content[:1] in (b"{", b"[")):
        try:
            body = resp.json()
        except Exception as exc:
            raise RuntimeError(f"Cloudflare image returned invalid JSON: {exc}") from exc
        result = body.get("result") if isinstance(body, dict) else None
        b64 = ""
        if isinstance(result, dict):
            b64 = str(result.get("image") or result.get("b64_json") or "").strip()
        elif isinstance(result, str):
            b64 = result.strip()
        if not b64:
            # Some responses nest differently
            if isinstance(body, dict):
                b64 = str(body.get("image") or "").strip()
        if not b64:
            raise RuntimeError("Cloudflare image response contained no image data.")
        try:
            data = base64.b64decode(b64, validate=False)
        except Exception as exc:
            raise RuntimeError(f"Cloudflare image base64 decode failed: {exc}") from exc
        return data

    # Fallback: binary image response
    data = resp.content or b""
    if not data:
        raise RuntimeError("Cloudflare image returned empty response.")
    return data


def generate_cloudflare_image(
    prompt: str,
    reference_image: dict | bytes | str | None = None,
    size=None,
    mode: str | None = None,
    steps: int = 8,
    **_kwargs,
) -> dict:
    """Generate an image via Cloudflare Workers AI (Flux 1 Schnell).

    Text-to-image only. Reference-image edits are not supported here; callers
    should keep the primary HF Comfy Space for identity-preserving edits.
    """
    reference_bytes, reference_url, _mime = _reference_parts(reference_image)
    is_edit = bool(reference_bytes or reference_url) or str(mode or "").strip().lower() in (
        "i2i", "image_to_image", "image-to-image", "edit", "edit_image"
    )
    if is_edit:
        raise RuntimeError("Cloudflare image fallback supports text-to-image only.")

    resolved_prompt = _sanitize_prompt(prompt)
    if not resolved_prompt:
        raise RuntimeError("Prompt is empty after sanitization.")

    data = _call_cloudflare_flux(resolved_prompt, steps=steps)
    # Cloudflare returns PNG/JPEG bytes depending on model; save as png by default.
    ext = "png"
    if data[:3] == b"\xff\xd8\xff":
        ext = "jpg"
    elif data[:8] == b"\x89PNG\r\n\x1a\n":
        ext = "png"
    image_url = _save_image(data, ext)
    print(f"[IMAGE] Request Success ? mode=text ? path=cloudflare-flux", flush=True)
    return {
        "image_url": image_url,
        "revised_prompt": _scrub_provider_names(resolved_prompt),
        "effective_prompt": resolved_prompt,
        "text": "",
        "mode": "text_to_image",
        "provider": "Cloudflare Workers AI",
    }


def generate_comfy_space_image(
    prompt: str,
    reference_image: dict | bytes | str | None = None,
    size=None,
    mode: str | None = None,
    steps: int = 8,
    strength: float = 0.65,
) -> dict:
    """Create or edit an image on the HF CPU Space and stage it for R2 upload.

    The returned ``image_url`` is an app-served ``/static/generated/...`` path.
    The caller's existing MediaManager pipeline uploads those bytes to R2 and
    persists the permanent media record in MongoDB.
    """
    reference_bytes, reference_url, _mime = _reference_parts(reference_image)
    if reference_bytes is None and reference_url:
        reference_bytes, _mime = _download_reference(reference_url)

    is_edit = bool(reference_bytes) or str(mode or "").strip().lower() in (
        "i2i", "image_to_image", "image-to-image", "edit", "edit_image"
    )
    if is_edit and not reference_bytes:
        raise RuntimeError("A reference image is required for editing requests.")

    resolved_prompt = _sanitize_prompt(prompt)
    if not resolved_prompt:
        raise RuntimeError("Prompt is empty after sanitization.")
    width, height = _parse_size(size, default=(512, 512))

    data = _call_comfy_space_image(
        resolved_prompt,
        reference_bytes if is_edit else None,
        (width, height),
        steps=steps,
        strength=strength,
    )
    image_url = _save_image(data, "png")
    print(f"[IMAGE] Request Success — mode={'edit' if is_edit else 'text'} — path=comfy-space")
    return {
        "image_url": image_url,
        "revised_prompt": _scrub_provider_names(resolved_prompt),
        "effective_prompt": resolved_prompt,
        "text": "",
        "mode": "image_to_image" if is_edit else "text_to_image",
        "provider": "HF",
    }


def _call_pollinations(
    prompt: str,
    reference_url: str | None = None,
    size=(1024, 1024),
    model_id: str | None = None,
    timeout: float | None = None,
) -> tuple[bytes, str]:
    model = model_id or ("kontext" if reference_url else "flux")
    if reference_url and not _pollinations_api_key():
        # The unauthenticated host ignores the image and returns a watermarked
        # stranger. Refuse before building a URL so no request can escape.
        raise RuntimeError(REFERENCE_EDIT_RETRY_MESSAGE)
    params = {
        "model": model,
        "width": size[0],
        "height": size[1],
        "nologo": "true",
    }
    if reference_url:
        params["image"] = reference_url
    key = _pollinations_api_key()
    if key:
        params["key"] = key
    url = f"{_pollinations_image_base()}/{quote(prompt, safe='')}"
    headers = {"Authorization": f"Bearer {key}"} if key else None
    try:
        read_timeout = float(timeout) if timeout is not None else IMAGE_BACKUP_READ_TIMEOUT
    except (TypeError, ValueError):
        read_timeout = IMAGE_BACKUP_READ_TIMEOUT
    request_timeout = (IMAGE_BACKUP_CONNECT_TIMEOUT, max(5.0, read_timeout))
    started = time.monotonic()
    print(
        f"[PollinationsImageProvider] GET {_pollinations_image_base()} "
        f"model={model} timeout=(connect={request_timeout[0]:.0f}s, "
        f"read={request_timeout[1]:.0f}s)",
        flush=True,
    )
    response = requests.get(url, params=params, headers=headers, timeout=request_timeout)
    elapsed = time.monotonic() - started
    if response.status_code != 200 or not response.content:
        detail = str(getattr(response, "text", ""))[:300]
        print(
            f"[PollinationsImageProvider] FAILED HTTP {response.status_code} "
            f"in {elapsed:.1f}s — {detail}",
            flush=True,
        )
        raise RuntimeError(f"Image HTTP {response.status_code}: {detail}")
    print(
        f"[PollinationsImageProvider] success HTTP 200 in {elapsed:.1f}s "
        f"({len(response.content or b'')} bytes)",
        flush=True,
    )
    return response.content, response.headers.get("content-type", "image/png")


def _is_text_only_model(value: str | None) -> bool:
    """True for flux/schnell model ids that ignore a reference image."""
    lowered = str(value or "").lower()
    return bool(re.search(r"flux|schnell", lowered)) and "kontext" not in lowered


def generate_image(
    prompt: str,
    api_key: str | None = None,
    model: str | None = None,
    enhance: bool = True,
    reference_image: dict | None = None,
    size=None,
    mode: str | None = None,
    prefer: str | None = None,
) -> dict:
    """Generate (or edit) an image and save it to local static storage.

    ``prefer`` is internal routing only. The default always starts on our own
    Comfy Space (Comfy → Pollinations for text, Comfy → HF → Pollinations for
    edits); an explicit provider name starts the chain there while keeping the
    later free/backup paths available.
    """
    print("[IMAGE] Request Started")
    reference_bytes, reference_url, mime = _reference_parts(reference_image)
    if reference_bytes is None and reference_url:
        reference_bytes, mime = _download_reference(reference_url)

    is_edit = bool(reference_bytes) or str(mode or "").strip().lower() in (
        "i2i", "image_to_image", "image-to-image", "edit", "edit_image"
    )
    if is_edit and not reference_bytes:
        raise RuntimeError("A reference image is required for editing requests.")
    if is_edit and _is_text_only_model(model):
        raise RuntimeError(REFERENCE_EDIT_RETRY_MESSAGE)

    resolved_prompt = _enhance_prompt(prompt, api_key) if enhance else prompt
    resolved_prompt = _sanitize_prompt(resolved_prompt)
    if not resolved_prompt:
        raise RuntimeError("Prompt is empty after sanitization.")

    # Guardrail is applied AFTER enhancement so it can never be rewritten away.
    # The user-facing revised_prompt stays clean; effective_prompt is internal.
    effective_prompt = with_identity_guardrail(resolved_prompt) if is_edit else resolved_prompt
    width, height = _parse_size(size)

    requested_model = str(model or "").strip() or None
    lowered_model = (requested_model or "").lower()
    start_engine = None
    explicit_engine = None

    # Internal convenience prefixes force a starting provider without leaking
    # infrastructure names into the provider's model path.
    for prefix, engine in (
        ("comfy:", "comfy"),
        ("gemini:", "gemini"),
        ("google:", "gemini"),
        ("hf:", "hf"),
    ):
        if lowered_model.startswith(prefix):
            explicit_engine = start_engine = engine
            requested_model = requested_model[len(prefix):].strip() or None
            lowered_model = (requested_model or "").lower()
            break

    preference = str(prefer or "").strip().lower()
    # Reference edits are identity-sensitive: keep the Comfy/HF image-to-image
    # paths and a key-gated Pollinations last. A plain "gemini" request is not
    # allowed to replace a photo, matching the previous guardrail.
    if is_edit and preference in (
        "", "gemini", "google", "google ai studio", "gemini_only", "gemini-only",
    ):
        preference = ""
    forced_only = None
    if preference in ("gemini_only", "gemini-only"):
        forced_only = start_engine = "gemini"
    elif preference in ("hf_only", "hf-only"):
        forced_only = start_engine = "hf"
    elif preference in ("pollinations", "pollinations_only", "pollinations-only", "free", "backup"):
        forced_only = start_engine = "pollinations"

    if start_engine is None:
        if preference in ("gemini", "google", "google ai studio"):
            start_engine = "gemini"
        elif preference in ("hf", "huggingface", "hugging face"):
            start_engine = "hf"
        elif preference in ("comfy", "comfy_space", "comfy-space", "hf_comfy"):
            start_engine = "comfy"
        elif "gemini" in lowered_model or "google" in lowered_model:
            start_engine = "gemini"
        elif "kontext-dev" in lowered_model or "schnell" in lowered_model:
            start_engine = "hf"
        elif lowered_model in ("kontext", "flux"):
            start_engine = "pollinations"

    # An edit never starts on a text-only/backup route by model inference;
    # only an explicit provider prefix or ``prefer=`` can move it.
    if is_edit and explicit_engine is None and not forced_only:
        start_engine = None

    if start_engine == "hf" and lowered_model in ("kontext", "flux"):
        requested_model = HF_KONTEXT_MODEL if lowered_model == "kontext" else HF_SCHNELL_MODEL

    # Default routing: our own Comfy Space first, then Cloudflare Workers AI
    # (Flux 1 Schnell), then the guaranteed free Pollinations backup.
    # Edits additionally keep the HF Kontext path because it preserves
    # identity better than a text host ever could; Cloudflare is text-only and
    # is never used for edits.
    full_chain = ["comfy", "cloudflare", "hf", "pollinations"]
    if forced_only:
        engines = [forced_only]
    elif start_engine == "pollinations":
        engines = ["pollinations"]
    elif start_engine:
        engines = full_chain[full_chain.index(start_engine):]
    else:
        engines = list(full_chain)
    if not is_edit and start_engine != "hf":
        # Text requests do not need the Router when the Comfy Space is primary;
        # Cloudflare (Flux 1 Schnell) is the fast mid-chain stage and
        # Pollinations is the guaranteed low-latency backup.
        engines = [engine for engine in engines if engine != "hf"]
    elif is_edit:
        # Cloudflare rejects reference-image edits; drop it for edits.
        engines = [engine for engine in engines if engine != "cloudflare"]

    # A model override belongs to the provider that was explicitly selected;
    # backup providers must receive their own defaults, never that model id.
    engine_models = {
        "comfy": requested_model if start_engine == "comfy" else None,
        "gemini": requested_model if start_engine == "gemini" else None,
        "cloudflare": requested_model if start_engine == "cloudflare" else None,
        "hf": requested_model if start_engine == "hf" else None,
        "pollinations": requested_model if start_engine == "pollinations" else None,
    }

    last_error: Exception | None = None
    for engine in engines:
        try:
            if engine == "comfy":
                data = _call_comfy_space_image(
                    effective_prompt,
                    reference_bytes if is_edit else None,
                    (width, height),
                    steps=8,
                )
                content_type = "image/png"
            elif engine == "gemini":
                data, content_type = _call_gemini_image(
                    effective_prompt,
                    api_key,
                    reference_bytes if is_edit else None,
                    mime,
                    (width, height),
                    model_id=engine_models["gemini"],
                )
            elif engine == "cloudflare":
                data = _call_cloudflare_flux(effective_prompt)
                content_type = "image/png"
            elif engine == "hf":
                data, content_type = _call_hf_image(
                    effective_prompt,
                    reference_bytes if is_edit else None,
                    (width, height),
                    model_id=engine_models["hf"],
                )
            else:
                hosted_url = ""
                own_model = engine_models["pollinations"]
                if is_edit:
                    # The text-only host ignores the reference image and would
                    # return an unrelated person. Never call it for an edit.
                    if not _pollinations_api_key():
                        raise RuntimeError(REFERENCE_EDIT_RETRY_MESSAGE)
                    if _is_text_only_model(own_model):
                        raise RuntimeError(REFERENCE_EDIT_RETRY_MESSAGE)
                    hosted_url = reference_url or _host_reference_image(reference_bytes, mime)
                    pollinations_model = "kontext"
                else:
                    pollinations_model = "flux"
                    if own_model:
                        if "kontext" in own_model.lower():
                            pollinations_model = "kontext"
                        elif "schnell" in own_model.lower() or own_model.lower() == "flux":
                            pollinations_model = "flux"
                        else:
                            pollinations_model = own_model
                data, content_type = _call_pollinations(
                    effective_prompt,
                    hosted_url or None,
                    (width, height),
                    model_id=pollinations_model,
                )
            image_url = _save_image(data, _content_extension(content_type, data))
            print(f"[IMAGE] Request Success — mode={'edit' if is_edit else 'text'} — path={engine}")
            return {
                "image_url": image_url,
                "revised_prompt": _scrub_provider_names(resolved_prompt),
                "effective_prompt": effective_prompt,
                "text": "",
                "mode": "image_to_image" if is_edit else "text_to_image",
            }
        except Exception as exc:
            last_error = exc
            # Internal classification only: every provider failure hands off so
            # a retired model on one provider cannot strand the request.
            retryable = is_retryable_provider_error(exc)
            print(f"[IMAGE FLOW] {engine} attempt failed (retryable={retryable}): {exc}")

    print(f"[IMAGE FLOW] all image providers failed — last error: {last_error}", flush=True)
    if is_edit:
        raise RuntimeError(REFERENCE_EDIT_RETRY_MESSAGE)
    raise RuntimeError(str(last_error) if last_error else GENERIC_PROVIDER_ERROR)
