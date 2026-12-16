"""Unified vision integration for ValleyMind-AI.

This module provides a shared interface for image analysis across all personas
(Marcus, Angelina, Elena) and the floating companion. It integrates with the
existing brain/chat flow without creating duplicate systems.

Features:
- Analyze user-supplied images, camera frames, screen share frames
- Describe objects, text, scenes, actions
- Provider-agnostic with cost controls and graceful fallbacks
- Server-side processing only, never exposes API keys to clients
- Treats image data as untrusted
- Respects persist_image_data and auth checks
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.config import get_config
from core.activity_adapters import MediaAnalysisAdapter
from core.provider_manager import (
    mark_last_failure_fallback,
    normalize_provider_id,
    record_provider_call,
)


# Vision failures are internal. A provider mismatch or a remote outage must
# never leak raw HTTP bodies/JSON into the user's prompt or saved chat history.
VISION_UNAVAILABLE_MESSAGE = (
    "Visual analysis is unavailable right now. Please try again."
)


def _vision_telemetry(provider: str, started_at: float, model: str,
                      result=None, exc: Exception | None = None,
                      http_status: int | None = None,
                      fallback_to: str | None = None,
                      pipeline: str = "vision") -> None:
    """Record one real vision provider call into the shared telemetry store."""
    try:
        error = None
        if exc is not None:
            error = str(exc)[:500]
        elif result is not None and not result.success:
            error = str(result.error or "")[:500]
        ok = bool(result.success if result is not None else exc is None)
        record_provider_call(
            provider_id=normalize_provider_id(provider),
            provider=provider,
            capability="vision",
            model=model,
            ok=ok,
            success=ok,
            latency_ms=round((time.time() - started_at) * 1000.0, 1),
            http_status=http_status,
            error=error,
            fallback_to=fallback_to,
            pipeline=pipeline,
            kind="primary",
            started_at=started_at,
            ended_at=time.time(),
        )
    except Exception:
        pass


@dataclass
class VisionResult:
    """Structured result from vision analysis."""
    success: bool
    description: str = ""
    objects: List[str] = None
    text_content: str = ""
    scene: str = ""
    confidence: float = 0.0
    provider: str = ""
    error: str = ""
    raw: Dict[str, Any] = None
    images_analyzed: int = 0
    images_submitted: int = 0
    elapsed_seconds: float = 0.0
    videos_analyzed: int = 0
    video_analyzed: bool = False

    def __post_init__(self):
        if self.objects is None:
            self.objects = []
        if self.raw is None:
            self.raw = {}


class VisionService:
    """Unified vision service for all personas and companion."""
    
    MAX_IMAGE_SIZE_BYTES = 4 * 1024 * 1024  # 4MB
    MAX_IMAGE_DIMENSION = 2048
    ALLOWED_MIME_TYPES = {"image/jpeg", "image/jpg", "image/png", "image/webp", "image/gif"}

    # ── NVIDIA Nemotron 3.5 Super VL specific limits ───────────────────
    # Nemotron 3.5 Super VL supports native images and video via the
    # OpenAI-compatible chat/completions endpoint.  There is no published
    # hard cap on image count; 16 is a conservative default that leaves
    # ample headroom for text + reasoning tokens within the 1M-token
    # context window.  Override via NVIDIA_MAX_IMAGES_PER_REQUEST.
    NVIDIA_MAX_IMAGES_PER_REQUEST = int(
        os.getenv("NVIDIA_MAX_IMAGES_PER_REQUEST", "16")
    )
    NVIDIA_MAX_IMAGE_SIZE_BYTES = int(
        os.getenv("NVIDIA_MAX_IMAGE_SIZE_MB", "10")
    ) * 1024 * 1024  # 10 MB per image (decoded, before base64)
    NVIDIA_MAX_VIDEO_SIZE_BYTES = int(
        os.getenv("NVIDIA_MAX_VIDEO_SIZE_MB", "100")
    ) * 1024 * 1024  # 100 MB per video
    # Above this size a phone video is downscaled before being inlined as
    # base64: a 100MB clip becomes a ~133MB JSON body that upstream rejects.
    # Override with NVIDIA_MAX_INLINE_VIDEO_MB when running with a live key.
    NVIDIA_MAX_INLINE_VIDEO_BYTES = int(
        os.getenv("NVIDIA_MAX_INLINE_VIDEO_MB", "24")
    ) * 1024 * 1024
    NVIDIA_MAX_VIDEO_SECONDS = int(
        os.getenv("NVIDIA_MAX_VIDEO_SECONDS", "120")
    )  # 2 minutes
    NVIDIA_ALLOWED_VIDEO_MIME_TYPES = {
        "video/mp4", "video/webm", "video/mov", "video/ogg",
    }
    # Nemotron 3.5 Super VL is the configured NVIDIA vision model.
    NVIDIA_NEMOTRON_MODEL = os.getenv(
        "NVIDIA_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b"
    ).strip()

    def __init__(self):
        self.config = get_config()
        self._last_cost = 0.0
        self.activity_events: list = []
    
    def _emit_activity(self, category: str, key: str, label: Optional[str] = None, detail: str = ""):
        """Record a vision activity event (non-yielding, stored for inspection)."""
        ev = {
            "category": category,
            "key": key,
            "label": label or f"{key.replace('_', ' ').title()}…",
            "detail": detail,
            "timestamp": time.time(),
        }
        self.activity_events.append(ev)
        return ev
        """Validate image data URI. Returns (valid, error_message)."""
        if not image_data or not isinstance(image_data, str):
            return False, "No image data provided"
        
        text = image_data.strip()
        if not text.lower().startswith("data:image/"):
            return False, "Invalid image format - must be data URI"
        if ";base64," not in text:
            return False, "Invalid image format - missing base64"
        if len(text) > self.MAX_IMAGE_SIZE_BYTES:
            return False, f"Image too large (max {self.MAX_IMAGE_SIZE_BYTES // 1024 // 1024}MB)"
        
        try:
            header, b64_data = text.split(",", 1)
            mime = header.split(";")[0].replace("data:", "").lower()
            if mime not in self.ALLOWED_MIME_TYPES and mime != "image/*":
                # Be lenient but log
                pass
            # Validate base64
            base64.b64decode(b64_data, validate=True)
            return True, ""
        except Exception as e:
            return False, f"Invalid image data: {str(e)[:100]}"
    
    def prepare_image(self, image_data: str, max_dim: int = None) -> Optional[str]:
        """Prepare/optimize image for vision API. Returns optimized data URI or original if processing fails."""
        max_dim = max_dim or self.MAX_IMAGE_DIMENSION
        try:
            from PIL import Image
            valid, err = self.validate_image(image_data)
            if not valid:
                return None
            
            header, b64_data = image_data.split(",", 1)
            img_bytes = base64.b64decode(b64_data)
            img = Image.open(io.BytesIO(img_bytes))
            
            # Convert to RGB if necessary
            if img.mode in ('RGBA', 'LA', 'P'):
                background = Image.new('RGB', img.size, (255, 255, 255))
                if img.mode == 'P':
                    img = img.convert('RGBA')
                background.paste(img, mask=img.split()[-1] if img.mode == 'RGBA' else None)
                img = background
            
            # Resize if too large
            if max(img.size) > max_dim:
                ratio = max_dim / max(img.size)
                new_size = (int(img.size[0] * ratio), int(img.size[1] * ratio))
                img = img.resize(new_size, Image.Resampling.LANCZOS)
            
            # Save as JPEG with compression
            output = io.BytesIO()
            img.save(output, format='JPEG', quality=78, optimize=True)
            new_b64 = base64.b64encode(output.getvalue()).decode('utf-8')
            return f"data:image/jpeg;base64,{new_b64}"
        except ImportError:
            # PIL not available, return original if valid
            valid, _ = self.validate_image(image_data)
            return image_data if valid else None
        except Exception as e:
            print(f"[VISION] Image preparation failed: {e}")
            valid, _ = self.validate_image(image_data)
            return image_data if valid else None
    
    def _get_vision_provider(self) -> Tuple[Optional[str], Optional[Dict]]:
        """Find a configured vision-capable provider. Returns (provider_name, config).

        Cloudflare Workers AI is the **primary** vision provider whenever its
        credentials are configured (it runs first, per founder routing policy).
        NVIDIA Nemotron is the fallback. OpenRouter/Gemini/Groq remain available
        as additional fallbacks behind them.
        """
        cf = self._get_cloudflare_config()
        if cf:
            return ("cloudflare", cf)

        # Prefer providers with likely working free vision models
        # OpenRouter often has free vision models
        if self.config.openrouter_api_key:
            return ("openrouter", {"api_key": self.config.openrouter_api_key, "base_url": self.config.openrouter_base_url or "https://openrouter.ai/api/v1"})

        # Gemini has good free tier
        if self.config.gemini_api_key:
            return ("gemini", {"api_key": self.config.gemini_api_key, "base_url": self.config.gemini_base_url or "https://generativelanguage.googleapis.com/v1beta"})

        # NVIDIA
        if self.config.nvidia_api_key:
            return ("nvidia", {"api_key": self.config.nvidia_api_key, "base_url": self.config.nvidia_base_url or "https://integrate.api.nvidia.com/v1"})

        # Groq last (vision models may be deprecated)
        if self.config.groq_api_key:
            return ("groq", {"api_key": self.config.groq_api_key, "base_url": self.config.groq_base_url})

        return (None, None)

    def _get_nvidia_config(self) -> Optional[Dict]:
        """Resolve NVIDIA credentials explicitly.

        Video (and every Nemotron-specific call) must never inherit whichever
        provider happens to come first in the image preference order: sending
        an OpenRouter/Gemini key to NVIDIA's endpoint can only fail. When no
        NVIDIA key is configured we still accept an already-NVIDIA provider
        selection, which keeps existing callers and tests working.
        """
        key = str(getattr(self.config, "nvidia_api_key", "") or "").strip()
        if key:
            return {
                "api_key": key,
                "base_url": self.config.nvidia_base_url or "https://integrate.api.nvidia.com/v1",
            }
        try:
            provider_name, provider_config = self._get_vision_provider()
        except Exception:
            return None
        if provider_name == "nvidia" and provider_config:
            return provider_config
        return None

    def _get_cloudflare_config(self) -> Optional[Dict]:
        """Resolve Cloudflare Workers AI credentials."""
        account_id = str(getattr(self.config, "cloudflare_account_id", "") or os.getenv("CLOUDFLARE_ACCOUNT_ID", "") or "").strip()
        api_token = str(getattr(self.config, "cloudflare_api_token", "") or os.getenv("CLOUDFLARE_API_TOKEN", "") or "").strip()
        if account_id and api_token:
            return {"account_id": account_id, "api_token": api_token}
        return None
    
    # ── Server-side video preparation (multipart uploads) ──────────────
    VIDEO_EXT_MIME = {
        ".mp4": "video/mp4",
        ".m4v": "video/mp4",
        ".webm": "video/webm",
        ".ogv": "video/ogg",
        ".ogg": "video/ogg",
        ".mov": "video/quicktime",
        ".3gp": "video/3gpp",
        ".mkv": "video/x-matroska",
    }

    def video_mime_for(self, filename: str = "", mimetype: str = "") -> str:
        """Best-effort video MIME for an upload.

        Android/WebView uploads often arrive as application/octet-stream, so
        the filename extension is authoritative when the declared type is not
        a video type.
        """
        mime = str(mimetype or "").split(";")[0].strip().lower()
        if mime.startswith("video/"):
            return mime
        ext = os.path.splitext(str(filename or ""))[1].lower()
        return self.VIDEO_EXT_MIME.get(ext, "")

    def prepare_video_data_uri(
        self, video_path: str, filename: str = "", mimetype: str = ""
    ) -> Tuple[Optional[str], str]:
        """Build a ``data:video/...;base64,`` URI that Nemotron accepts.

        Containers NVIDIA does not accept (MOV/3GP/MKV) and clips too large to
        inline are converted to an H.264 MP4 analysis copy with the same
        ffmpeg the Alibaba path already uses. Never raises: returns
        ``(data_uri, error)``.
        """
        if not video_path or not os.path.exists(video_path):
            return None, "No video data provided."
        size = os.path.getsize(video_path)
        if size <= 0:
            return None, "The uploaded video is empty."
        if size > self.NVIDIA_MAX_VIDEO_SIZE_BYTES:
            return None, (
                f"Video too large ({size / 1024 / 1024:.1f}MB). "
                f"Maximum is {self.NVIDIA_MAX_VIDEO_SIZE_BYTES // 1024 // 1024}MB."
            )

        mime = self.video_mime_for(filename, mimetype)
        needs_conversion = mime not in self.NVIDIA_ALLOWED_VIDEO_MIME_TYPES
        needs_slimming = size > self.NVIDIA_MAX_INLINE_VIDEO_BYTES
        source = video_path
        scratch = ""
        try:
            if needs_conversion or needs_slimming:
                import subprocess
                import tempfile
                from core.video_assembly import ffmpeg_exe

                exe = ffmpeg_exe()
                if not exe:
                    if needs_conversion:
                        return None, (
                            f"Unsupported video format: {mime or 'unknown'}. "
                            "This server cannot convert it for analysis."
                        )
                    # Valid container, no converter: send the original bytes and
                    # let the provider decide.
                    source = video_path
                else:
                    # Unique per request: two conversions started in the same
                    # millisecond must never share (and truncate/remove) one
                    # scratch file. ffmpeg -y overwrites the empty placeholder.
                    _fd, scratch = tempfile.mkstemp(
                        prefix=f"nvidia_video_{os.getpid()}_", suffix=".mp4"
                    )
                    os.close(_fd)
                    # Fast keyframe storyboard: 6-8 frames evenly spaced across
                    # the WHOLE clip, scaled to <=480px and grabbed with
                    # input-level seeks. A full-video re-encode can take minutes
                    # (>90s) and trips Render/browser "Failed to fetch"
                    # timeouts; this finishes in a few seconds even for 2-5
                    # minute clips.
                    from core.video_vision import build_keyframe_proxy
                    proxy = build_keyframe_proxy(
                        video_path, scratch, frames=8, max_width=480
                    )
                    if proxy:
                        source = proxy
                        mime = "video/mp4"
                        if os.path.getsize(source) > self.NVIDIA_MAX_VIDEO_SIZE_BYTES:
                            return None, "Video is still too large after preparation for analysis."
                    elif needs_conversion or size > self.NVIDIA_MAX_INLINE_VIDEO_BYTES:
                        return None, "This video could not be prepared for analysis."
                    else:
                        # Valid container we could not shrink further: send the
                        # original bytes and let the provider decide.
                        source = video_path

            with open(source, "rb") as fh:
                data = fh.read()
            if not data:
                return None, "The uploaded video is empty."
            return "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii"), ""
        except Exception as exc:
            return None, f"Video preparation failed: {str(exc)[:150]}"
        finally:
            if scratch:
                try:
                    os.remove(scratch)
                except OSError:
                    pass

    def validate_image(self, image_data: str) -> Tuple[bool, str]:
        """Validate a single image data URI. Returns (valid, error_message)."""
        if not image_data or not isinstance(image_data, str):
            return False, "No image data provided"
        
        text = image_data.strip()
        if not text.lower().startswith("data:image/"):
            return False, "Invalid image format - must be data URI"
        if ";base64," not in text:
            return False, "Invalid image format - missing base64"
        if len(text) > self.MAX_IMAGE_SIZE_BYTES:
            return False, f"Image too large (max {self.MAX_IMAGE_SIZE_BYTES // 1024 // 1024}MB)"
        
        try:
            header, b64_data = text.split(",", 1)
            mime = header.split(";")[0].replace("data:", "").lower()
            # Be lenient but log
            base64.b64decode(b64_data, validate=True)
            return True, ""
        except Exception as e:
            return False, f"Invalid image data: {str(e)[:100]}"

    # ── Multi-image validation ─────────────────────────────────────────
    def analyze_image(self, image_data: str, question: str = "", context: str = "") -> VisionResult:
        """Analyze image with vision-capable model. Returns structured result."""
        valid, err = self.validate_image(image_data)
        if not valid:
            return VisionResult(success=False, error=err)
        
        # Prepare image
        prepared = self.prepare_image(image_data)
        if not prepared:
            return VisionResult(success=False, error="Failed to prepare image")
        
        provider_name, provider_config = self._get_vision_provider()
        if not provider_name or not provider_config:
            return VisionResult(
                success=False, 
                error="No vision-capable provider configured. Please configure a vision-capable API key (Groq, OpenRouter, Gemini, or NVIDIA)."
            )
        
        # Build prompt
        if question:
            prompt = question
            if context:
                prompt = f"{context}\n\nQuestion: {question}"
        else:
            prompt = (
                "Describe this image in detail. Include objects, people, text, scene, and actions. Be accurate and concise.\n\n"
                "VISUAL GROUNDING RULES (follow strictly):\n"
                "1) Per-subject gender, kit & team accuracy: Identify each person separately by apparent gender (male or female), exact jersey/clothing color, crest, sponsor logo, and team. Distinguish each role and kit (for example, a goalkeeper in a green kit versus an outfield player in a light-blue Manchester City kit). Never merge two opposing players onto the same team or transfer one person's kit/clothing details to another.\n"
                "2) Strict equipment & detail verification: Only state that a person is wearing goalkeeper gloves, headgear, badges, or holding an object if it is clearly and unmistakably visible on that specific person in the pixels. If hands are bare or partially cropped, describe only what is actually visible instead of guessing.\n"
                "3) Separate graphic text from people: Transcribe any scoreboard, match stats, captions, or overlays accurately, but never let scoreboard team names override what each individual player is visibly wearing."
            )
        
        try:
            if provider_name == "groq":
                result = self._analyze_groq(prepared, prompt, provider_config)
            elif provider_name == "openrouter":
                result = self._analyze_openrouter(prepared, prompt, provider_config)
            elif provider_name == "gemini":
                result = self._analyze_gemini(prepared, prompt, provider_config)
            elif provider_name == "nvidia":
                result = self._analyze_nvidia(prepared, prompt, provider_config)
            elif provider_name == "cloudflare":
                result = self._analyze_cloudflare(prepared, prompt, provider_config)
            else:
                return VisionResult(success=False, error=f"Provider {provider_name} not implemented")
            # Fallback: if primary failed, try Cloudflare Workers AI when configured.
            if (not result.success) and provider_name != "cloudflare":
                cf = self._get_cloudflare_config()
                if cf:
                    cf_result = self._analyze_cloudflare(prepared, prompt, cf)
                    if cf_result.success:
                        return cf_result
            return result
        except Exception as e:
            print(f"[VISION] Analysis failed: {e}")
            cf = self._get_cloudflare_config()
            if cf:
                try:
                    return self._analyze_cloudflare(prepared, prompt, cf)
                except Exception:
                    pass
            return VisionResult(success=False, error=f"Vision analysis failed: {str(e)[:200]}")

    # ── Multi-image validation ─────────────────────────────────────────
    def validate_images(self, image_data_list: List[str]) -> Tuple[bool, str, List[str]]:
        """Validate multiple image data URIs before sending.

        Returns (all_valid, error_message, validated_list).
        """
        if not image_data_list or not isinstance(image_data_list, list):
            return False, "No images provided.", []

        if len(image_data_list) > self.NVIDIA_MAX_IMAGES_PER_REQUEST:
            return False, (
                f"Too many images ({len(image_data_list)}). "
                f"Maximum is {self.NVIDIA_MAX_IMAGES_PER_REQUEST} per request."
            ), []

        validated: List[str] = []
        for idx, image_data in enumerate(image_data_list, start=1):
            valid, err = self.validate_image(image_data)
            if not valid:
                return False, f"Image {idx}: {err}", []
            # Strict MIME-type check for NVIDIA pipeline.
            try:
                header = image_data.split(",", 1)[0]
                mime = header.split(";")[0].replace("data:", "").lower()
                if mime not in self.ALLOWED_MIME_TYPES and mime != "image/*":
                    return False, f"Image {idx}: unsupported image format '{mime}'.", []
            except Exception:
                return False, f"Image {idx}: malformed image URI.", []
            validated.append(image_data)

        return True, "", validated

    # ── Provider fallback helpers for multi-image batch resilience ─────────
    def _vision_provider_candidates(self) -> List[Tuple[str, Dict]]:
        """Ordered list of (provider_name, config) candidates for vision.

        Cloudflare Workers AI is first (primary) whenever configured, then
        NVIDIA, OpenRouter, Gemini, Groq as fallbacks.
        """
        cands: List[Tuple[str, Dict]] = []
        seen = set()
        cf = self._get_cloudflare_config()
        if cf and "cloudflare" not in seen:
            cands.append(("cloudflare", cf))
            seen.add("cloudflare")
        if self.config.nvidia_api_key and "nvidia" not in seen:
            cands.append(("nvidia", {"api_key": self.config.nvidia_api_key, "base_url": self.config.nvidia_base_url or "https://integrate.api.nvidia.com/v1"}))
            seen.add("nvidia")
        if self.config.openrouter_api_key and "openrouter" not in seen:
            cands.append(("openrouter", {"api_key": self.config.openrouter_api_key, "base_url": self.config.openrouter_base_url or "https://openrouter.ai/api/v1"}))
            seen.add("openrouter")
        if self.config.gemini_api_key and "gemini" not in seen:
            cands.append(("gemini", {"api_key": self.config.gemini_api_key, "base_url": self.config.gemini_base_url or "https://generativelanguage.googleapis.com/v1beta"}))
            seen.add("gemini")
        if self.config.groq_api_key and "groq" not in seen:
            cands.append(("groq", {"api_key": self.config.groq_api_key, "base_url": self.config.groq_base_url}))
            seen.add("groq")
        return cands

    @staticmethod
    def _is_retryable_error(err: str) -> bool:
        e = (err or "").lower()
        return any(tok in e for tok in ("429", "rate limit", "timeout", "timed out", "unavailable", "502", "503", "504"))

    def _analyze_one_with_fallback(self, image_data: str, question: str, context: str) -> VisionResult:
        """Analyze one image, trying the primary provider then falling back across
        configured providers on 429/timeout/transient errors so a single frame
        never poisons the whole batch."""
        primary_name, primary_cfg = self._get_vision_provider()
        if not primary_name or not primary_cfg:
            return VisionResult(success=False, error="No vision-capable provider configured.")
        ordered = []
        if primary_name:
            ordered.append((primary_name, primary_cfg))
        for name, cfg in self._vision_provider_candidates():
            if name != primary_name:
                ordered.append((name, cfg))
        if question:
            prompt = question
            if context:
                prompt = f"{context}\n\nQuestion: {question}"
        else:
            prompt = "Describe this image in detail. Include objects, people, text, scene, and actions. Be accurate and concise."
        last_err = ""
        for idx, (name, cfg) in enumerate(ordered):
            try:
                if name == "groq":
                    result = self._analyze_groq(image_data, prompt, cfg)
                elif name == "openrouter":
                    result = self._analyze_openrouter(image_data, prompt, cfg)
                elif name == "gemini":
                    result = self._analyze_gemini(image_data, prompt, cfg)
                elif name == "nvidia":
                    result = self._analyze_nvidia(image_data, prompt, cfg)
                elif name == "cloudflare":
                    result = self._analyze_cloudflare(image_data, prompt, cfg)
                else:
                    continue
            except Exception as exc:
                last_err = str(exc)[:200]
                next_name = ordered[idx + 1][0] if idx + 1 < len(ordered) else None
                if next_name and self._is_retryable_error(last_err):
                    mark_last_failure_fallback(name, next_name)
                    continue
                return VisionResult(success=False, error=last_err)
            if result and result.success:
                return result
            last_err = (result.error or "analysis failed")[:200] if result else "analysis failed"
            next_name = ordered[idx + 1][0] if idx + 1 < len(ordered) else None
            if self._is_retryable_error(last_err):
                if next_name:
                    mark_last_failure_fallback(name, next_name)
                continue
            return result or VisionResult(success=False, error=last_err)
        return VisionResult(success=False, error=last_err or "All vision providers failed.")

    # ── Multi-image analysis via NVIDIA Nemotron ───────────────────────
    def analyze_images(
        self,
        image_data_list: List[str],
        question: str = "",
        context: str = "",
    ) -> VisionResult:
        """Analyze multiple images concurrently and return labeled per-image descriptions.

        Processes images in controlled concurrent waves (max_workers=6). Per-image
        provider fallback is applied when the primary provider rate-limits (429) or
        times out. A single failed frame never aborts the whole batch: failed slots
        are recorded as "Image K: [<error summary>]" while every successful result is
        preserved in exact order. The returned VisionResult carries metadata
        (images_submitted, images_analyzed, elapsed_seconds) so batch capacity can
        be measured.
        """
        import time as _time

        t0 = _time.monotonic()
        if not image_data_list or not isinstance(image_data_list, list):
            return VisionResult(
                success=False,
                error="No images provided.",
                images_submitted=0,
                images_analyzed=0,
                elapsed_seconds=0.0,
            )
        submitted = len(image_data_list)

        # Per-image validation: one bad frame becomes a failed slot, never aborts the batch.
        validated: List[Optional[str]] = []
        valid_flags: List[bool] = []
        for image_data in image_data_list:
            ok, err = self.validate_image(image_data)
            if not ok:
                validated.append(None)
                valid_flags.append(False)
                continue
            try:
                header = image_data.split(",", 1)[0]
                mime = header.split(";")[0].replace("data:", "").lower()
                if mime not in self.ALLOWED_MIME_TYPES and mime != "image/*":
                    validated.append(None)
                    valid_flags.append(False)
                    continue
            except Exception:
                validated.append(None)
                valid_flags.append(False)
                continue
            validated.append(image_data)
            valid_flags.append(True)

        if not any(valid_flags):
            return VisionResult(
                success=False,
                error="No valid images provided.",
                images_submitted=submitted,
                images_analyzed=0,
                elapsed_seconds=round(_time.monotonic() - t0, 3),
            )

        self._emit_activity("image_video", "processing_images", detail=f"{submitted} images")

        from concurrent.futures import ThreadPoolExecutor, as_completed

        concise_multi = submitted > 1
        max_workers = min(6, max(1, sum(valid_flags)))

        def _one(item):
            idx, img = item
            if img is None:
                return idx, VisionResult(success=False, error="invalid image")
            per_q = question or (
                "Identify the exact movie, TV show, actors/characters, scene, and any on-screen text/captions in 2 concise sentences. "
                "Accuracy rules: identify each person separately by apparent gender (male/female), exact jersey/clothing color, crest, sponsor, and team (e.g. a green goalkeeper vs a light-blue Manchester City outfield player) and never put opposing players on the same team; only mention goalkeeper gloves, headgear, badges, or held objects if clearly visible on that specific person (if hands are bare or cropped, say only what is visible, do not guess); transcribe scoreboards/captions accurately without letting scoreboard team names override each player's visible kit/clothing."
                if concise_multi else
                "Describe this image in detail. Include visible text/captions/subtitles, people, objects, scene, and actions. Be accurate and concise. "
                "Accuracy rules: identify each person separately by apparent gender (male/female), exact jersey/clothing color, crest, sponsor, and team (e.g. a green goalkeeper vs a light-blue Manchester City outfield player) and never merge opposing players onto one team; state goalkeeper gloves, headgear, badges, or held objects only if clearly visible on that specific person (if hands are bare or cropped, describe only what is visible, do not guess); transcribe scoreboards/captions accurately without letting scoreboard team names override what each player visibly wears."
            )
            per_ctx = (context + "\n\n" if context else "") + f"This is Image {idx} of {submitted} in a set of attached images/frames. Focus on what is visible in this image."
            r = self._analyze_one_with_fallback(img, per_q, per_ctx)
            return r

        indexed = [(i + 1, validated[i]) for i in range(submitted) if valid_flags[i]]
        results: Dict[int, VisionResult] = {}
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            future_map = {ex.submit(_one, item): item[0] for item in indexed}
            try:
                for fut in as_completed(future_map, timeout=60):
                    idx = future_map[fut]
                    try:
                        results[idx] = fut.result(timeout=0)
                    except Exception as exc:
                        results[idx] = VisionResult(success=False, error=f"timeout/error: {str(exc)[:120]}")
            except Exception:
                pass
            for fut, idx in future_map.items():
                if idx not in results:
                    try:
                        fut.cancel()
                    except Exception:
                        pass
                    results[idx] = VisionResult(success=False, error="timeout: image analysis exceeded batch limit")

        parts: List[str] = []
        errors: List[str] = []
        ok = 0
        provider = ""
        per_image: List[Dict] = []
        for idx in range(1, submitted + 1):
            if not valid_flags[idx - 1]:
                emsg = "invalid image"
                errors.append(f"Image {idx}: {emsg}")
                parts.append(f"Image {idx}: [Analysis unavailable: {emsg}]")
                per_image.append({"index": idx, "success": False, "error": emsg})
                continue
            r = results.get(idx)
            if r and r.success and (r.description or "").strip():
                ok += 1
                provider = provider or (r.provider or "")
                desc = r.description.strip()
                if re.match(rf"^\s*Image\s*{idx}\s*[:\-]", desc, re.IGNORECASE):
                    parts.append(desc)
                else:
                    parts.append(f"Image {idx}: {desc}")
                per_image.append({"index": idx, "success": True, "error": None, "provider": r.provider})
            else:
                emsg = ((r.error if r else "") or "analysis failed").strip()[:200]
                errors.append(f"Image {idx}: {emsg}")
                parts.append(f"Image {idx}: [Analysis unavailable: {emsg}]")
                per_image.append({"index": idx, "success": bool(r and r.success), "error": emsg, "provider": (r.provider if r else None)})

        combined = "\n\n".join(parts).strip()
        elapsed = round(_time.monotonic() - t0, 3)
        if ok == 0:
            return VisionResult(
                success=False,
                error="; ".join(errors)[:500] or "Image analysis failed.",
                images_submitted=submitted,
                images_analyzed=0,
                elapsed_seconds=elapsed,
                raw={"per_image": per_image, "errors": errors},
            )
        if ok > 1:
            self._emit_activity("image_video", "comparing_videos", detail=f"{ok} images analyzed")
        return VisionResult(
            success=True,
            description=combined,
            provider=provider or "multi-image",
            images_submitted=submitted,
            images_analyzed=ok,
            elapsed_seconds=elapsed,
            raw={"per_image": per_image, "errors": errors},
        )

    # ── Native video analysis via NVIDIA Nemotron ──────────────────────
    def analyze_video(
        self,
        video_data_uri: str,
        question: str = "",
        context: str = "",
    ) -> VisionResult:
        """Analyze a video using the best available vision provider.

        Cloudflare Workers AI is the **primary** vision provider whenever its
        credentials are configured (frame-based analysis). NVIDIA Nemotron
        native-video input is the fallback (runs when Cloudflare is unavailable
        or fails). This honors the founder routing policy: Cloudflare first,
        NVIDIA fallback.
        """
        cf_config = self._get_cloudflare_config()
        provider_config = self._get_nvidia_config()

        # ── 1. Cloudflare Vision (primary) ────────────────────────────────
        if cf_config:
            cf_result = self._analyze_video_cloudflare(video_data_uri, question, context, cf_config)
            if cf_result.success:
                return cf_result
            # Cloudflare failed — fall through to NVIDIA below.

        # ── 2. NVIDIA Nemotron native video (fallback) ────────────────────
        if not provider_config:
            return VisionResult(
                success=False,
                error="No vision-capable provider configured. Please configure NVIDIA_API_KEY or Cloudflare Workers AI.",
            )

        if not video_data_uri or not isinstance(video_data_uri, str):
            return VisionResult(success=False, error="No video data provided.")

        text = video_data_uri.strip()
        if not text.lower().startswith("data:video/"):
            return VisionResult(
                success=False,
                error="Invalid video format - must be a data:video/ URI.",
            )
        if ";base64," not in text:
            return VisionResult(
                success=False,
                error="Invalid video format - missing base64 encoding.",
            )

        header, b64_data = text.split(",", 1)
        mime = header.split(";")[0].replace("data:", "").lower()
        if mime not in self.NVIDIA_ALLOWED_VIDEO_MIME_TYPES:
            return VisionResult(
                success=False, error=f"Unsupported video format: {mime}",
            )

        try:
            decoded = base64.b64decode(b64_data, validate=True)
        except Exception as exc:
            return VisionResult(
                success=False, error=f"Invalid base64 data: {str(exc)[:100]}",
            )

        if len(decoded) > self.NVIDIA_MAX_VIDEO_SIZE_BYTES:
            return VisionResult(
                success=False,
                error=(
                    f"Video too large ({len(decoded) / 1024 / 1024:.1f}MB). "
                    f"Maximum is {self.NVIDIA_MAX_VIDEO_SIZE_BYTES // 1024 // 1024}MB."
                ),
            )

        content: List[Dict[str, Any]] = [
            {"type": "video_url", "video_url": {"url": video_data_uri}},
        ]
        if context:
            content.append({"type": "text", "text": context})
        if question:
            content.append({"type": "text", "text": question})
        else:
            content.append({
                "type": "text",
                "text": (
                    "Watch this video and describe what happens. Be specific "
                    "about actions, objects, people, scenes, and notable events "
                    "over time."
                ),
            })

        result = self._call_nvidia_nemotron(content, question or "", max_tokens=8192)
        if (not result.success):
            cf = self._get_cloudflare_config()
            if cf:
                cf_result = self._analyze_video_cloudflare(video_data_uri, question, context, cf)
                if cf_result.success:
                    return cf_result
        result.video_analyzed = True
        self._emit_activity("image_video", "analyzing_video", detail="Native video decoding")
        return result

    # ── Multi-video analysis via NVIDIA Nemotron ───────────────────────
    def analyze_videos(
        self,
        video_data_uri_list: List[str],
        question: str = "",
        context: str = "",
    ) -> VisionResult:
        """Analyze multiple videos through controlled sequential processing.

        Cloudflare Workers AI is the **primary** vision provider whenever its
        credentials are configured (frame-based analysis). NVIDIA Nemotron
        native-video input is the fallback. Results are consolidated into a
        single structured result. Order is preserved and each observation is
        attributed to its source video.
        """
        cf_config = self._get_cloudflare_config()
        provider_config = self._get_nvidia_config()

        # ── 1. Cloudflare Vision (primary) ────────────────────────────────
        if cf_config:
            from concurrent.futures import ThreadPoolExecutor
            indexed = list(enumerate(video_data_uri_list, start=1))
            def _one(item):
                idx, video_data_uri = item
                vr = self._analyze_video_cloudflare(video_data_uri, question, context, cf_config)
                return idx, vr
            per_video_results = []
            errors = []
            with ThreadPoolExecutor(max_workers=min(4, max(1, len(indexed)))) as ex:
                mapped = list(ex.map(_one, indexed))
            for idx, vr in mapped:
                if vr.success:
                    per_video_results.append({"index": idx, "success": True, "description": vr.description})
                else:
                    errors.append(f"Video {idx}: {vr.error}")
                    per_video_results.append({"index": idx, "success": False, "error": vr.error})
            successful = [r for r in per_video_results if r.get("success")]
            if successful:
                combined = "\n\n".join([f"[Video {r['index']}]\n{r.get('description','')}" for r in successful]).strip()
                return VisionResult(success=True, description=combined, provider="cloudflare/video-frames", videos_analyzed=len(successful), video_analyzed=True, raw={"per_video": per_video_results, "errors": errors})
            # Cloudflare failed for all — fall through to NVIDIA below (if configured).
            if not provider_config:
                return VisionResult(success=False, error="; ".join(errors)[:500] or "Video analysis failed.", raw={"per_video": per_video_results})

        # ── 2. NVIDIA Nemotron native video (fallback) ────────────────────
        if not provider_config:
            if not cf_config:
                return VisionResult(
                    success=False,
                    error="No vision-capable provider configured. Please configure NVIDIA_API_KEY or Cloudflare Workers AI.",
                )
            return VisionResult(success=False, error="No vision-capable provider configured.")

        if not video_data_uri_list or not isinstance(video_data_uri_list, list):
            return VisionResult(success=False, error="No videos provided.")

        if len(video_data_uri_list) > self.NVIDIA_MAX_IMAGES_PER_REQUEST:
            return VisionResult(
                success=False,
                error=(
                    f"Too many videos ({len(video_data_uri_list)}). "
                    f"Maximum is {self.NVIDIA_MAX_IMAGES_PER_REQUEST} per request."
                ),
            )

        per_video_results: List[Dict[str, Any]] = []
        errors: List[str] = []

        # Emit activity for multi-video analysis.
        if len(video_data_uri_list) == 1:
            self._emit_activity("image_video", "analyzing_video", detail="1 video")
        else:
            self._emit_activity("image_video", "comparing_videos", detail=f"{len(video_data_uri_list)} videos")

        per_video_results: List[Dict[str, Any]] = []
        errors: List[str] = []

        vid_act_cm = MediaAnalysisAdapter.track_videos(len(video_data_uri_list))
        vid_act = vid_act_cm.__enter__()
        try:
            for idx, video_data_uri in enumerate(video_data_uri_list, start=1):
                # Validate each video before sending.
                text = (video_data_uri or "").strip()
                if not text:
                    errors.append(f"Video {idx}: no video data provided.")
                    per_video_results.append({
                        "index": idx,
                        "success": False,
                        "error": "No video data provided.",
                    })
                    continue
                if not text.lower().startswith("data:video/"):
                    errors.append(f"Video {idx}: invalid format - must be data:video/ URI.")
                    per_video_results.append({
                        "index": idx,
                        "success": False,
                        "error": "Invalid video format � must be data:video/ URI.",
                    })
                    continue
                if ";base64," not in text:
                    errors.append(f"Video {idx}: missing base64 encoding.")
                    per_video_results.append({
                        "index": idx,
                        "success": False,
                        "error": "Missing base64 encoding.",
                    })
                    continue

                vid_act.progress(current=idx, total=len(video_data_uri_list), unit="videos")
                header, b64_data = text.split(",", 1)
                mime = header.split(";")[0].replace("data:", "").lower()
                if mime not in self.NVIDIA_ALLOWED_VIDEO_MIME_TYPES:
                    errors.append(f"Video {idx}: unsupported format '{mime}'.")
                    per_video_results.append({
                        "index": idx,
                        "success": False,
                        "error": f"Unsupported video format: {mime}",
                    })
                    continue
                try:
                    decoded = base64.b64decode(b64_data, validate=True)
                except Exception as exc:
                    errors.append(f"Video {idx}: invalid base64 data.")
                    per_video_results.append({
                        "index": idx,
                        "success": False,
                        "error": "Invalid base64 data.",
                    })
                    continue

                if len(decoded) > self.NVIDIA_MAX_VIDEO_SIZE_BYTES:
                    errors.append(
                        f"Video {idx}: too large "
                        f"({len(decoded) / 1024 / 1024:.1f}MB)."
                    )
                    per_video_results.append({
                        "index": idx,
                        "success": False,
                        "error": "Video too large.",
                    })
                    continue

                vid_act.progress(current=idx, total=len(video_data_uri_list), unit="videos")
                # Analyze this video individually via Nemotron.
                content: List[Dict[str, Any]] = [
                    {"type": "video_url", "video_url": {"url": video_data_uri}},
                ]
                vid_context = (
                    f"[Video {idx} of {len(video_data_uri_list)}]\n"
                    f"{context if context else ''}"
                ).strip()
                if question:
                    vid_prompt = (
                        f"Analyze this video (video {idx} of {len(video_data_uri_list)}). "
                        f"{question}"
                    )
                else:
                    vid_prompt = (
                        f"Watch this video (video {idx} of {len(video_data_uri_list)}). "
                        f"and describe what happens. Be specific about actions, objects, "
                        f"people, scenes, and notable events over time."
                    )
                content.append({"type": "text", "text": vid_prompt})

                vid_result = self._call_nvidia_nemotron(
                    content, question or "", max_tokens=8192
                )

                if vid_result.success:
                    per_video_results.append({
                        "index": idx,
                        "success": True,
                        "description": vid_result.description,
                    })
                else:
                    errors.append(f"Video {idx}: {vid_result.error}")
                    per_video_results.append({
                        "index": idx,
                        "success": False,
                        "error": vid_result.error,
                    })
        finally:
            vid_act_cm.__exit__(None, None, None)
            vid_act_cm.__exit__(None, None, None)

        # Consolidate findings.
        successful = [r for r in per_video_results if r["success"]]
        failed = [r for r in per_video_results if not r["success"]]


        # Build consolidated description preserving per-video attribution.
        parts: List[str] = []
        if context:
            parts.append(context)
        if question:
            parts.append(f"Question: {question}")
        parts.append("")
        parts.append(
            "The following videos were analyzed sequentially through Nemotron "
            f"3.5 Super VL. Each video's findings are labeled by its upload "
            f"order (video {successful[0]['index'] if successful else '?'} of "
            f"{len(video_data_uri_list)}). "
            "Use these observations to answer the user's question, comparing "
            "and contrasting videos where relevant."
        )
        parts.append("")

        for r in per_video_results:
            if r["success"]:
                parts.append(
                    f"=== Video {r['index']} ===\n{r['description']}"
                )
            else:
                parts.append(
                    f"=== Video {r['index']} (analysis failed) ===\n"
                    f"Error: {r['error']}"
                )

        if failed:
            parts.append("")
            parts.append(
                "Note: Some videos could not be analyzed. "
                f"Successful analyses: {len(successful)}/{len(per_video_results)}. "
                f"Failed: {len(failed)}."
            )

        consolidated = "\n".join(parts)

        self._emit_activity("image_video", "combining_findings", detail=f"{len(successful)}/{len(per_video_results)} videos analyzed")

        overall_error = ""
        if failed:
            overall_error = (
                f"Partial failure: {len(failed)} of {len(per_video_results)} "
                f"video(s) could not be analyzed."
            )

        return VisionResult(
            success=True,
            description=consolidated,
            provider=f"nvidia/{self.NVIDIA_NEMOTRON_MODEL}",
            videos_analyzed=len(successful),
            video_analyzed=True,
            raw={
                "per_video_results": per_video_results,
                "successful_count": len(successful),
                "failed_count": len(failed),
                "total_count": len(per_video_results),
                "error": overall_error,
            },
        )

    # ── Combined media description for conversational pipeline ───────────
    def describe_media_for_brain(
        self,
        image_data_list: Optional[List[str]] = None,
        video_data_uri_list: Optional[List[str]] = None,
        image_result: Optional[VisionResult] = None,
        video_result: Optional[VisionResult] = None,
        question: str = "",
        context: str = "",
    ) -> VisionResult:
        """Build a single textual summary from media analysis results for the
        conversational pipeline.

        Reuses already-computed analysis results (image_result / video_result)
        so media is analyzed exactly once per request. If a pre-computed result
        is not supplied for a media type, that type is analyzed on demand
        (single-image or multi-image via analyze_images, sequential video via
        analyze_videos).

        The result preserves per-media attribution so the conversational model
        can answer questions comparing images and videos.
        """
        image_data_list = image_data_list or []
        video_data_uri_list = video_data_uri_list or []

        if not image_data_list and not video_data_uri_list:
            return VisionResult(
                success=False,
                error="No media provided for conversational analysis.",
            )

        provider_name, provider_config = self._get_vision_provider()
        if not provider_name or not provider_config:
            return VisionResult(
                success=False,
                error="No vision-capable provider configured.",
            )

        parts: List[str] = []
        if context:
            parts.append(context)
        if question:
            parts.append(f"Question: {question}")
        parts.append("")

        all_success = True

        # Use pre-computed image analysis if available; otherwise analyze once.
        if image_data_list:
            if image_result is not None:
                img_result = image_result
            elif provider_name == "nvidia":
                img_result = self.analyze_images(
                    image_data_list, question=question, context=context
                )
            else:
                # Fall back to single-image analysis for non-Nvidia providers.
                img_result = self.analyze_image(
                    image_data_list[0], question=question, context=context
                )
            if img_result.success:
                parts.append("[Image Analysis]")
                parts.append(img_result.description)
            else:
                all_success = False
                parts.append(
                    f"[Image Analysis failed: {img_result.error}]"
                )
            parts.append("")

        # Use pre-computed video analysis if available; otherwise analyze once.
        if video_data_uri_list:
            if video_result is not None:
                vid_result = video_result
            else:
                vid_result = self.analyze_videos(
                    video_data_uri_list, question=question, context=context
                )
            if vid_result.success:
                parts.append("[Video Analysis]")
                parts.append(vid_result.description)
            else:
                all_success = False
                parts.append(
                    f"[Video Analysis failed: {vid_result.error}]"
                )
            parts.append("")

        consolidated = "\n".join(parts).strip()

        self._emit_activity("image_video", "combining_findings", detail="Media findings consolidated for chat")

        return VisionResult(
            success=all_success,
            description=consolidated,
            provider=f"nvidia/{self.NVIDIA_NEMOTRON_MODEL}"
            if provider_name == "nvidia"
            else provider_name or "",
            raw=None,
        )

    # ── Internal NVIDIA Nemotron call ──────────────────────────────────
    def _call_nvidia_nemotron(
        self,
        content: List[Dict[str, Any]],
        question: str,
        max_tokens: int,
    ) -> VisionResult:
        """Send a multimodal content array to NVIDIA Nemotron 3.5 Super VL."""
        provider_config = self._get_nvidia_config()
        if not provider_config:
            return VisionResult(
                success=False,
                error="NVIDIA provider not configured. Please configure NVIDIA_API_KEY.",
            )

        api_key = provider_config["api_key"]
        base_url = provider_config.get(
            "base_url", "https://integrate.api.nvidia.com/v1"
        ).rstrip("/").removesuffix("/openai/v1")
        url = f"{base_url}/chat/completions"

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        payload = {
            "model": self.NVIDIA_NEMOTRON_MODEL,
            "messages": [{"role": "user", "content": content}],
            "max_tokens": max_tokens,
            "temperature": 0.6,
            "top_p": 0.95,
            "chat_template_kwargs": {"enable_thinking": False},
        }

        import requests
        t0 = time.time()
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=120)
            if resp.status_code != 200:
                # Log provider detail server-side only; never pass raw response
                # bodies (e.g. a 503 JSON payload) into the model prompt.
                print(f"[Vision] multimodal provider returned HTTP {resp.status_code}")
                _vision_telemetry("nvidia", t0, self.NVIDIA_NEMOTRON_MODEL, None,
                                  http_status=resp.status_code,
                                  error=f"HTTP {resp.status_code}")
                return VisionResult(
                    success=False,
                    error=VISION_UNAVAILABLE_MESSAGE,
                )

            data = resp.json()
            choices = data.get("choices", [])
            if choices:
                msg = choices[0].get("message", {})
                content_text = msg.get("content", "") or ""
                reasoning = msg.get("reasoning", "") or ""
                full = content_text
                if reasoning:
                    full = f"{reasoning}\n\n{content_text}"
                _vision_telemetry("nvidia", t0, self.NVIDIA_NEMOTRON_MODEL,
                                  type("R", (), {"success": True, "error": None})(),
                                  http_status=resp.status_code)
                return VisionResult(
                    success=True,
                    description=full.strip(),
                    provider=f"nvidia/{self.NVIDIA_NEMOTRON_MODEL}",
                    raw=data,
                )

            _vision_telemetry("nvidia", t0, self.NVIDIA_NEMOTRON_MODEL, None,
                              http_status=resp.status_code,
                              error="no response choices")
            return VisionResult(
                success=False,
                error="NVIDIA returned no response choices.",
            )

        except requests.exceptions.Timeout:
            _vision_telemetry("nvidia", t0, self.NVIDIA_NEMOTRON_MODEL, exc=TimeoutError("timeout"))
            return VisionResult(
                success=False,
                error="NVIDIA request timed out. Try with fewer or smaller attachments.",
            )
        except Exception as exc:
            _vision_telemetry("nvidia", t0, self.NVIDIA_NEMOTRON_MODEL, exc=exc)
            return VisionResult(
                success=False,
                error=f"NVIDIA request failed: {exc}",
            )

    def _analyze_groq(self, image_data: str, prompt: str, config: Dict) -> VisionResult:
        """Analyze with Groq vision model."""
        # Try current vision models on Groq
        vision_models = [
            "meta-llama/llama-4-scout-17b-16e-instruct",
            "meta-llama/llama-4-maverick-17b-128e-instruct",
            "llama-3.2-11b-vision-preview",
            "llama-3.2-90b-vision-preview",
        ]
        api_key = config["api_key"]
        base_url = config.get("base_url", "https://api.groq.com/openai/v1").rstrip('/')
        if "/openai/v1" not in base_url:
            url = f"{base_url}/openai/v1/chat/completions"
        else:
            url = f"{base_url}/chat/completions"
        
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        
        for model in vision_models:
            t0 = time.time()
            try:
                payload = {
                    "model": model,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": prompt},
                                {"type": "image_url", "image_url": {"url": image_data}}
                            ]
                        }
                    ],
                    "max_tokens": 1024,
                    "temperature": 0.3,
                }
                resp = requests.post(url, headers=headers, json=payload, timeout=60)
                if resp.status_code == 200:
                    data = resp.json()
                    content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
                    if content:
                        _vision_telemetry("groq", t0, model,
                                          type("R", (), {"success": True, "error": None})(),
                                          http_status=resp.status_code)
                        return VisionResult(
                            success=True,
                            description=content.strip(),
                            provider=f"groq/{model}",
                            raw=data
                        )
                elif resp.status_code in (404, 400):
                    _vision_telemetry("groq", t0, model, None, http_status=resp.status_code,
                                      error=f"HTTP {resp.status_code}")
                    continue  # Try next model
                else:
                    print(f"[VISION] Groq {model} failed: {resp.status_code} {resp.text[:200]}")
                    _vision_telemetry("groq", t0, model, None, http_status=resp.status_code,
                                      error=f"HTTP {resp.status_code}")
            except Exception as e:
                print(f"[VISION] Groq {model} error: {e}")
                _vision_telemetry("groq", t0, model, exc=e)
                continue
        
        return VisionResult(success=False, error="No compatible Groq vision model available")
    
    def _analyze_openrouter(self, image_data: str, prompt: str, config: Dict) -> VisionResult:
        """Analyze with OpenRouter vision model."""
        api_key = config["api_key"]
        base_url = config.get("base_url") or "https://openrouter.ai/api/v1"
        url = f"{base_url}/chat/completions"
        
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://valleymind.ai",
            "X-Title": "ValleyMind-AI",
        }
        
        # Try common free vision models on OpenRouter
        vision_models = [
            "nvidia/nemotron-3.5-super-vl:free",
            "google/gemma-4-31b-it:free",
            "google/gemma-4-26b-a4b-it:free",
        ]
        
        for model in vision_models:
            t0 = time.time()
            try:
                payload = {
                    "model": model,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": prompt},
                                {"type": "image_url", "image_url": {"url": image_data}}
                            ]
                        }
                    ],
                    "max_tokens": 1024,
                    "temperature": 0.3,
                }
                resp = requests.post(url, headers=headers, json=payload, timeout=90)
                if resp.status_code == 200:
                    data = resp.json()
                    msg = data.get("choices", [{}])[0].get("message", {}) or {}
                    content = msg.get("content") or ""
                    if not content and msg.get("reasoning"):
                        content = msg.get("reasoning")
                    if not content and msg.get("reasoning_content"):
                        content = msg.get("reasoning_content")
                    if content:
                        _vision_telemetry("openrouter", t0, model,
                                          type("R", (), {"success": True, "error": None})(),
                                          http_status=resp.status_code)
                        return VisionResult(
                            success=True,
                            description=content.strip(),
                            provider=f"openrouter/{model}",
                            raw=data
                        )
                elif resp.status_code in (404, 400):
                    _vision_telemetry("openrouter", t0, model, None, http_status=resp.status_code,
                                      error=f"HTTP {resp.status_code}")
                    continue
                else:
                    print(f"[VISION] OpenRouter {model} failed: {resp.status_code} {resp.text[:150]}")
                    _vision_telemetry("openrouter", t0, model, None, http_status=resp.status_code,
                                      error=f"HTTP {resp.status_code}")
            except Exception as e:
                print(f"[VISION] OpenRouter {model} error: {e}")
                _vision_telemetry("openrouter", t0, model, exc=e)
                continue
        
        return VisionResult(success=False, error="No compatible OpenRouter vision model available")
    
    def _analyze_gemini(self, image_data: str, prompt: str, config: Dict) -> VisionResult:
        """Analyze with Gemini vision model."""
        api_key = config["api_key"]
        base_url = config.get("base_url") or "https://generativelanguage.googleapis.com/v1beta"
        
        # Extract base64 data
        header, b64_data = image_data.split(",", 1)
        mime = header.split(";")[0].replace("data:", "")
        
        models = ["gemini-2.5-flash", "gemini-1.5-flash", "gemini-1.5-pro"]
        
        for model in models:
            t0 = time.time()
            try:
                url = f"{base_url}/models/{model}:generateContent?key={api_key}"
                payload = {
                    "contents": [{
                        "parts": [
                            {"text": prompt},
                            {"inline_data": {"mime_type": mime, "data": b64_data}}
                        ]
                    }],
                    "generationConfig": {"maxOutputTokens": 1024, "temperature": 0.3}
                }
                resp = requests.post(url, json=payload, timeout=90)
                if resp.status_code == 200:
                    data = resp.json()
                    candidates = data.get("candidates", [])
                    if candidates:
                        parts = candidates[0].get("content", {}).get("parts", [])
                        if parts:
                            content = parts[0].get("text", "")
                            if content:
                                _vision_telemetry("gemini", t0, model,
                                                  type("R", (), {"success": True, "error": None})(),
                                                  http_status=resp.status_code)
                                return VisionResult(
                                    success=True,
                                    description=content.strip(),
                                    provider=f"gemini/{model}",
                                    raw=data
                                )
                elif resp.status_code in (404, 400):
                    _vision_telemetry("gemini", t0, model, None, http_status=resp.status_code,
                                      error=f"HTTP {resp.status_code}")
                    continue
                else:
                    print(f"[VISION] Gemini {model} failed: {resp.status_code} {resp.text[:150]}")
                    _vision_telemetry("gemini", t0, model, None, http_status=resp.status_code,
                                      error=f"HTTP {resp.status_code}")
            except Exception as e:
                print(f"[VISION] Gemini {model} error: {e}")
                _vision_telemetry("gemini", t0, model, exc=e)
                continue
        
        return VisionResult(success=False, error="No compatible Gemini vision model available")
    
    def _analyze_cloudflare(self, image_data: str, prompt: str, config: Dict) -> VisionResult:
        """Analyze a single image with Cloudflare Workers AI multimodal models."""
        account_id = config["account_id"]
        api_token = config["api_token"]
        # Prefer multimodal chat models; fall back to clef image models.
        models = [
            "@cf/meta/llama-4-scout-17b-16e-instruct",
            "@cf/moonshotai/kimi-k2.6",
            "@cf/cloudflare/clef-flash",
            "@cf/cloudflare/clef",
        ]
        last_err = ""
        for model in models:
            try:
                result = self._call_cloudflare_vision(
                    account_id, api_token, model, [image_data], prompt, max_tokens=1024
                )
                if result.success:
                    return result
                last_err = result.error or last_err
            except Exception as e:
                last_err = str(e)[:200]
                continue
        return VisionResult(success=False, error=last_err or "Cloudflare vision analysis unavailable.")

    def _analyze_video_cloudflare(self, video_data_uri, question, context, config):
        """Best-effort video analysis via Cloudflare by sampling frames."""
        prompt = question or "Watch these video frames in order and describe what happens. Be specific about actions, objects, people, scenes, and notable events over time."
        if context:
            prompt = context + "\n\n" + prompt
        frames = self._extract_video_frames_for_cloudflare(video_data_uri, max_frames=4)
        if not frames:
            result = self._analyze_cloudflare_multi([video_data_uri], prompt, config)
            if result.success:
                result.video_analyzed = True
                return result
            return VisionResult(success=False, error="Could not extract video frames for Cloudflare analysis (ffmpeg unavailable) and direct video analysis was not accepted.")
        result = self._analyze_cloudflare_multi(frames, prompt, config)
        if result.success:
            result.video_analyzed = True
            result.videos_analyzed = 1
        return result

    def _extract_video_frames_for_cloudflare(self, video_data_uri: str, max_frames: int = 4):
        """Extract a few JPEG frames from a video data URI using ffmpeg."""
        if not video_data_uri or not isinstance(video_data_uri, str) or ";base64," not in video_data_uri:
            return []
        try:
            header, b64_data = video_data_uri.split(",", 1)
            mime = header.split(";")[0].replace("data:", "").lower()
            ext = ".mp4"
            for k, v in self.VIDEO_EXT_MIME.items():
                if v == mime:
                    ext = k
                    break
            raw = base64.b64decode(b64_data, validate=False)
        except Exception:
            return []
        if not raw:
            return []
        import subprocess, tempfile, shutil, glob
        from concurrent.futures import ThreadPoolExecutor
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            return []
        tmpdir = tempfile.mkdtemp(prefix="vm_cf_vid_")
        try:
            src = os.path.join(tmpdir, f"input{ext}")
            with open(src, "wb") as f:
                f.write(raw)
            out_pat = os.path.join(tmpdir, "frame_%02d.jpg")
            # Sample 3-4 frames evenly across full duration (fast keyframe seeks).
            max_frames = max(3, min(4, int(max_frames or 4)))
            duration = 0.0
            try:
                ffprobe = shutil.which("ffprobe")
                if ffprobe:
                    p = subprocess.run(
                        [ffprobe, "-v", "error", "-show_entries", "format=duration",
                         "-of", "default=noprint_wrappers=1:nokey=1", src],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10,
                    )
                    duration = float((p.stdout or b"").decode("utf-8", "ignore").strip() or 0)
            except Exception:
                duration = 0.0

            made = False
            def _grab(idx_ts):
                idx, ts = idx_ts
                one = os.path.join(tmpdir, f"frame_{idx:02d}.jpg")
                try:
                    subprocess.run(
                        [ffmpeg, "-y", "-ss", f"{ts:.2f}", "-i", src,
                         "-frames:v", "1", "-vf", "scale='min(768,iw)':-2",
                         "-q:v", "4", one],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=12,
                    )
                    return os.path.exists(one) and os.path.getsize(one) > 0
                except Exception:
                    return False

            if duration > 0:
                stamps = [(i + 1, duration * (i + 1) / (max_frames + 1)) for i in range(max_frames)]
                with ThreadPoolExecutor(max_workers=min(4, len(stamps))) as ex:
                    results = list(ex.map(_grab, stamps))
                made = any(results)
            if not made:
                cmd = [ffmpeg, "-y", "-i", src, "-vf", "fps=1,scale='min(768,iw)':-2", "-frames:v", str(max_frames), out_pat]
                proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
                if proc.returncode != 0:
                    cmd2 = [ffmpeg, "-y", "-i", src, "-frames:v", str(max_frames), out_pat]
                    subprocess.run(cmd2, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
            frames = []
            for pth in sorted(glob.glob(os.path.join(tmpdir, "frame_*.jpg")))[:max_frames]:
                try:
                    b = open(pth, "rb").read()
                    if b:
                        frames.append("data:image/jpeg;base64," + base64.b64encode(b).decode("utf-8"))
                except Exception:
                    continue
            return frames
        except Exception:
            return []
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def _analyze_cloudflare_multi(self, image_data_list, prompt, config):
        """Analyze multiple images with Cloudflare Workers AI."""
        account_id = config["account_id"]
        api_token = config["api_token"]
        # Downscale/compress images before encoding for fast Cloudflare payloads.
        prepared = []
        try:
            from concurrent.futures import ThreadPoolExecutor
            def _prep(img):
                try:
                    p = self.prepare_image(img, max_dim=1024)
                    return p or img
                except Exception:
                    return img
            imgs = list(image_data_list or [])
            if imgs:
                with ThreadPoolExecutor(max_workers=min(4, len(imgs))) as ex:
                    prepared = list(ex.map(_prep, imgs))
        except Exception:
            prepared = [self.prepare_image(img, max_dim=1024) or img for img in (image_data_list or [])]
        models = [
            "@cf/meta/llama-4-scout-17b-16e-instruct",
            "@cf/moonshotai/kimi-k2.6",
            "@cf/cloudflare/clef-flash",
            "@cf/cloudflare/clef",
        ]
        last_err = ""
        for model in models:
            try:
                result = self._call_cloudflare_vision(account_id, api_token, model, prepared, prompt, max_tokens=2048)
                if result.success:
                    return result
                last_err = result.error or last_err
            except Exception as e:
                last_err = str(e)[:200]
                continue
        return VisionResult(success=False, error=last_err or "Cloudflare multi-image analysis unavailable.")

    def _call_cloudflare_vision(
        self,
        account_id: str,
        api_token: str,
        model: str,
        image_data_list: List[str],
        prompt: str,
        max_tokens: int = 1024,
    ) -> VisionResult:
        """Call Cloudflare Workers AI vision/multimodal model via REST."""
        url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
        headers = {
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
        }

        # Build payload. Multimodal chat models accept OpenAI-style messages.
        # Clef models accept {image: [...ints], prompt: "..."} or image array forms;
        # we try messages first, then a simpler image+prompt shape.
        content = []
        for img in image_data_list:
            content.append({"type": "image_url", "image_url": {"url": img}})
        content.append({"type": "text", "text": prompt or "Describe this image in detail."})

        payloads = [
            {
                "messages": [{"role": "user", "content": content}],
                "max_tokens": max_tokens,
                "temperature": 0.2,
            },
            {
                "prompt": prompt or "Describe this image in detail.",
                "image": image_data_list[0] if len(image_data_list) == 1 else image_data_list,
                "max_tokens": max_tokens,
            },
        ]
        # CLEF models use a dedicated schema: {model, state, questions}.
        if "clef" in model.lower():
            clef_name = "clef-flash" if "clef-flash" in model.lower() else "clef"
            payloads.insert(0, {
                "model": clef_name,
                "state": {"image": image_data_list[0] if len(image_data_list) == 1 else image_data_list},
                "questions": [prompt or "Describe this image in detail."],
            })

        last_status = None
        last_body = ""
        t0 = time.time()
        for payload in payloads:
            attempt_t0 = time.time()
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=20)
            except requests.exceptions.Timeout:
                _vision_telemetry("cloudflare_vision", attempt_t0, model, exc=TimeoutError("timeout"))
                return VisionResult(success=False, error="Cloudflare vision request timed out.")
            except Exception as exc:
                _vision_telemetry("cloudflare_vision", attempt_t0, model, exc=exc)
                return VisionResult(success=False, error=f"Cloudflare vision request failed: {exc}")

            last_status = resp.status_code
            if resp.status_code != 200:
                try:
                    last_body = resp.text[:300]
                except Exception:
                    last_body = ""
                _vision_telemetry("cloudflare_vision", attempt_t0, model, None, http_status=resp.status_code,
                                  error=f"HTTP {resp.status_code}: {last_body[:200]}")
                # Try next payload shape on 400/422 schema mismatch; otherwise stop.
                if resp.status_code in (400, 415, 422):
                    continue
                print(f"[VISION] Cloudflare {model} failed: HTTP {resp.status_code}")
                return VisionResult(success=False, error=f"Cloudflare vision HTTP {resp.status_code}: {last_body[:200]}")

            try:
                data = resp.json()
            except Exception:
                _vision_telemetry("cloudflare_vision", attempt_t0, model, None, http_status=resp.status_code,
                                  error="non-JSON response")
                return VisionResult(success=False, error="Cloudflare vision returned non-JSON response.")

            # Workers AI wraps result in {"result": ..., "success": true}
            result = data.get("result") if isinstance(data, dict) else None
            description = ""
            if isinstance(result, dict):
                description = (
                    result.get("response")
                    or result.get("description")
                    or result.get("text")
                    or result.get("output")
                    or ""
                )
                # OpenAI-like choices inside result
                if not description:
                    choices = result.get("choices") or []
                    if choices:
                        msg = (choices[0] or {}).get("message") or {}
                        description = msg.get("content") or ""
            elif isinstance(result, str):
                description = result

            # Some models return top-level choices
            if not description and isinstance(data, dict):
                choices = data.get("choices") or []
                if choices:
                    msg = (choices[0] or {}).get("message") or {}
                    description = msg.get("content") or ""

            description = str(description or "").strip()
            if description:
                _vision_telemetry("cloudflare_vision", attempt_t0, model,
                                  type("R", (), {"success": True, "error": None, "provider": f"cloudflare/{model}"})(),
                                  http_status=resp.status_code)
                return VisionResult(
                    success=True,
                    description=description,
                    provider=f"cloudflare/{model}",
                    raw=data if isinstance(data, dict) else {"result": data},
                )
            # If response was 200 but empty/unexpected shape, try next payload form.
            last_body = str(data)[:300]

        _vision_telemetry("cloudflare_vision", t0, model, None, http_status=last_status,
                          error=f"no usable response (status={last_status})")
        return VisionResult(
            success=False,
            error=f"Cloudflare vision returned no usable response (status={last_status}).",
        )

    def _analyze_nvidia(self, image_data: str, prompt: str, config: Dict) -> VisionResult:
        """Analyze a single image with NVIDIA Nemotron 3.5 Super VL.

        Delegates to the shared _call_nvidia_nemotron so that single-image
        and multi-image paths use the same model, endpoint, and request
        structure.
        """
        provider_name, provider_config = self._get_vision_provider()
        if not provider_name or not provider_config:
            return VisionResult(
                success=False,
                error="NVIDIA provider not configured.",
            )

        content = [
            {"type": "image_url", "image_url": {"url": image_data}},
            {"type": "text", "text": prompt},
        ]

        return self._call_nvidia_nemotron(content, prompt, max_tokens=4096)
    
    def describe_for_brain(self, image_data: str, user_question: str = "") -> str:
        """Get a grounded description suitable for passing to the brain."""
        result = self.analyze_image(image_data, user_question)
        if not result.success:
            return f"[Vision analysis unavailable: {result.error}]"
        return result.description


# Singleton instance
_vision_service = None


def get_vision_service() -> VisionService:
    global _vision_service
    if _vision_service is None:
        _vision_service = VisionService()
    return _vision_service
