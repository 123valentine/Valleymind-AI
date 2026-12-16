"""Internal Provider Manager — routes generation tasks to the best available provider.

This module is for internal infrastructure only.  Provider names, API vendors,
failover logic, and quota information must NEVER appear in the user-facing UI.
"""

from __future__ import annotations

import os
import re
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from core.activity_adapters import ProviderAdapter


# ──────────────────────────────────────────────────────────────
# In-memory rolling provider telemetry + ping store
# (creator-only Developer Mode; never exposed to normal users)
# ──────────────────────────────────────────────────────────────

_TELEMETRY_MAX = 2500
_TELEMETRY_LOCK = threading.Lock()
_TELEMETRY: deque = deque(maxlen=_TELEMETRY_MAX)
_TELEMETRY_SEQ = 0
_PROVIDER_PINGS: dict[str, dict[str, Any]] = {}

# One shared metrics store for BOTH live calls and health pings.  Every card in
# Developer Mode reads from this store, so Reqs / Success rate / Avg latency and
# the rolling ROUTING LOG always move together.
_PROVIDER_METRICS: dict[str, dict[str, Any]] = {}

# Canonical ids used by the Developer Mode cards.  Display names from the
# registry, backend call sites and frontend all normalize through this map.
_PROVIDER_ID_ALIASES = {
    "hf": "huggingface",
    "hugging face": "huggingface",
    "huggingface": "huggingface",
    "hugging_face": "huggingface",
    "cloudflare": "cloudflare_vision",
    "cloudflare vision": "cloudflare_vision",
    "cloudflare_vision": "cloudflare_vision",
    "cloudflare chat": "cloudflare_vision",
    "cloudflare_flux": "cloudflare_flux",
    "cloudflare flux": "cloudflare_flux",
    "cloudflare r2": "cloudflare_r2",
    "cloudflare_r2": "cloudflare_r2",
    "r2": "cloudflare_r2",
    "alistudio": "alibaba",
    "alibaba": "alibaba",
    "alibaba / qwen studio": "alibaba",
    "qwen": "alibaba",
    "qwenimage": "alibaba",
    "google gemini": "gemini",
    "gemini": "gemini",
    "google generative ai": "gemini",
    "nvidia": "nvidia",
    "nvidia nim": "nvidia",
    "nvidia vision": "nvidia",
    "groq": "groq",
    "openrouter": "openrouter",
    "pollinations": "pollinations",
    "tinyfish": "tinyfish",
    "google search": "google_search",
    "web search": "google_search",
    "search": "google_search",
    "newscatcher": "newscatcher",
    "currents": "currents",
    "api-sports": "api_sports",
    "api sports": "api_sports",
    "api_sports": "api_sports",
    "mongodb": "mongodb",
    "mongo": "mongodb",
    "pinecone": "pinecone",
    "virustotal": "virustotal",
    "resend": "resend",
    "opencode": "opencode",
}


def normalize_provider_id(name: str) -> str:
    raw = str(name or "").strip()
    lowered = raw.lower()
    if lowered in _PROVIDER_ID_ALIASES:
        return _PROVIDER_ID_ALIASES[lowered]
    return re.sub(r"[^a-z0-9]+", "_", lowered).strip("_")


def _blank_metrics(provider_id: str) -> dict[str, Any]:
    return {
        "provider": provider_id,
        "total_calls": 0,
        "success_calls": 0,
        "failed_calls": 0,
        "avg_latency_ms": 0.0,
        "last_status": None,
        "last_error": None,
        "failure_started_at": None,
        "consecutive_failures": 0,
        "last_success_at": None,
        "last_failure_at": None,
        "last_call_at": None,
        "pipeline": None,
    }


def _metrics_locked(provider_id: str) -> dict[str, Any]:
    return _PROVIDER_METRICS.setdefault(provider_id, _blank_metrics(provider_id))


def _update_metrics_locked(
    provider_id: str,
    *,
    ok: bool,
    latency_ms: float,
    http_status: int | None,
    error: str | None,
    pipeline: str | None = None,
    fallback_to: str | None = None,
) -> dict[str, Any]:
    """Update the single metrics record shared by calls, pings and cards."""
    now = time.time()
    metrics = _metrics_locked(provider_id)
    previous_total = int(metrics.get("total_calls") or 0)
    previous_avg = float(metrics.get("avg_latency_ms") or 0.0)
    total = previous_total + 1
    metrics["total_calls"] = total
    metrics["avg_latency_ms"] = round(
        ((previous_avg * previous_total) + max(0.0, float(latency_ms or 0.0))) / total, 1
    )
    metrics["last_call_at"] = now
    if pipeline:
        metrics["pipeline"] = str(pipeline)[:80]
    if ok:
        metrics["success_calls"] = int(metrics.get("success_calls") or 0) + 1
        metrics["consecutive_failures"] = 0
        metrics["failure_started_at"] = None
        metrics["last_error"] = None
        metrics["last_success_at"] = now
        metrics["last_status"] = http_status if http_status is not None else "ok"
    else:
        metrics["failed_calls"] = int(metrics.get("failed_calls") or 0) + 1
        metrics["consecutive_failures"] = int(metrics.get("consecutive_failures") or 0) + 1
        if not metrics.get("failure_started_at"):
            metrics["failure_started_at"] = now
        metrics["last_failure_at"] = now
        metrics["last_error"] = str(error or "")[:500] or None
        metrics["last_status"] = http_status if http_status is not None else "error"
    if fallback_to:
        metrics["fallback_to"] = normalize_provider_id(fallback_to)
    return metrics


def _entry_severity(
    success: bool,
    http_status: int | None,
    error: str | None,
    latency_ms: float = 0.0,
    consecutive_failures: int = 0,
) -> str:
    if not success:
        err = str(error or "").lower()
        try:
            code = int(http_status) if http_status is not None else 0
        except Exception:
            code = 0
        if code in (401, 403, 429) or code >= 500:
            return "failing"
        if any(tok in err for tok in (
            "timed out", "timeout", "rate limit", "unauthorized", "forbidden",
            "quota", "payment required", "invalid key", "no api key", "not configured",
            " 429", " 401", " 403", " 5",
        )):
            return "failing"
        if consecutive_failures >= 3:
            return "failing"
        return "warning"
    # Successful but slow calls are amber; every other success is green.
    if float(latency_ms or 0.0) > 4000:
        return "warning"
    return "ok"


def _severity_from_metrics(metrics: dict[str, Any] | None) -> str:
    if not metrics:
        return "unknown"
    total = int(metrics.get("total_calls") or 0)
    if not total:
        return "unknown"
    consecutive = int(metrics.get("consecutive_failures") or 0)
    if consecutive:
        return _entry_severity(
            False,
            metrics.get("last_status") if isinstance(metrics.get("last_status"), int) else None,
            metrics.get("last_error"),
            float(metrics.get("avg_latency_ms") or 0.0),
            consecutive,
        )
    return _entry_severity(
        True, None, None, float(metrics.get("avg_latency_ms") or 0.0), 0
    )


def get_provider_metrics() -> dict[str, dict[str, Any]]:
    """Snapshot of the shared metrics store used by calls and pings."""
    with _TELEMETRY_LOCK:
        return {pid: dict(metrics) for pid, metrics in _PROVIDER_METRICS.items()}


def record_provider_call(
    provider: str = "",
    capability: str = "",
    model: str = "",
    success: bool = True,
    latency_ms: float = 0.0,
    http_status: int | None = None,
    error: str | None = None,
    fallback_target: str | None = None,
    fallback_from: str | None = None,
    kind: str = "primary",
    started_at: float | None = None,
    ended_at: float | None = None,
    detail: str | None = None,
    status: str | None = None,
    provider_id: str | None = None,
    ok: bool | None = None,
    pipeline: str | None = None,
    fallback_to: str | None = None,
) -> int:
    """Record one live provider call into the shared telemetry/metrics store.

    ``ok``/``provider_id``/``pipeline``/``fallback_to`` are the request-facing
    aliases used by chat, image, video and tool-call instrumentation; the older
    ``success``/``provider``/``capability`` names remain supported.
    """
    global _TELEMETRY_SEQ
    now = time.time()
    started = float(started_at) if started_at else now
    ended = float(ended_at) if ended_at else now
    pid = normalize_provider_id(provider_id or provider)
    call_ok = bool(ok) if ok is not None else bool(success)
    resolved_fallback = fallback_to or fallback_target
    resolved_pipeline = str(pipeline or capability or kind or "call")
    latency = round(float(latency_ms or 0.0), 1)
    err_text = str(error or "")[:500] or None
    with _TELEMETRY_LOCK:
        metrics = _update_metrics_locked(
            pid,
            ok=call_ok,
            latency_ms=latency,
            http_status=http_status,
            error=err_text,
            pipeline=resolved_pipeline,
            fallback_to=resolved_fallback,
        )
        severity = status or _entry_severity(
            call_ok, http_status, err_text, latency,
            int(metrics.get("consecutive_failures") or 0),
        )
        _TELEMETRY_SEQ += 1
        entry: dict[str, Any] = {
            "id": _TELEMETRY_SEQ,
            "provider": pid,
            "provider_id": pid,
            "provider_raw": str(provider_id or provider or ""),
            "capability": str(capability or resolved_pipeline),
            "pipeline": resolved_pipeline,
            "model": str(model or ""),
            "kind": str(kind or "primary"),
            "success": call_ok,
            "latency_ms": latency,
            "http_status": int(http_status) if http_status is not None else None,
            "error": err_text,
            "fallback_target": normalize_provider_id(resolved_fallback) if resolved_fallback else None,
            "fallback_to": normalize_provider_id(resolved_fallback) if resolved_fallback else None,
            "fallback_from": normalize_provider_id(fallback_from) if fallback_from else None,
            "started_at": started,
            "ended_at": ended,
            "timestamp": started,
            "detail": str(detail)[:300] if detail else None,
            "severity": severity,
        }
        _TELEMETRY.append(entry)
    return entry["id"]


def mark_last_failure_fallback(provider: str, target: str) -> None:
    """Annotate the most recent failed call for *provider* with its fallback target."""
    pid = normalize_provider_id(provider)
    tid = normalize_provider_id(target)
    if not pid or not tid:
        return
    with _TELEMETRY_LOCK:
        for entry in reversed(_TELEMETRY):
            if entry.get("provider") == pid and not entry.get("success") and not entry.get("fallback_target"):
                entry["fallback_target"] = tid
                entry["fallback_to"] = tid
                return


def record_provider_ping(
    provider: str,
    ok: bool,
    latency_ms: float = 0.0,
    http_status: int | None = None,
    message: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record a health ping in the SAME store as live provider calls.

    Pings increment ``total_calls``, success/failure counters and avg latency,
    and append a ``kind='ping'`` entry to the rolling routing log returned by
    ``GET /api/dev/telemetry``.
    """
    global _TELEMETRY_SEQ
    pid = normalize_provider_id(provider)
    ping_ok = bool(ok)
    ping_latency = round(float(latency_ms or 0.0), 1)
    reason = str(message or "")[:500]
    extra = extra or {}
    pipeline = str(extra.get("capability") or extra.get("pipeline") or "health")
    now = time.time()
    with _TELEMETRY_LOCK:
        metrics = _update_metrics_locked(
            pid,
            ok=ping_ok,
            latency_ms=ping_latency,
            http_status=http_status,
            error=reason if not ping_ok else None,
            pipeline=pipeline,
        )
        severity = _entry_severity(
            ping_ok, http_status, reason if not ping_ok else None,
            ping_latency, int(metrics.get("consecutive_failures") or 0),
        )
        rec = {
            "provider": pid,
            "provider_id": pid,
            "ok": ping_ok,
            "latency_ms": ping_latency,
            "http_status": int(http_status) if http_status is not None else None,
            "message": reason[:400],
            "error": reason[:400] if not ping_ok else None,
            "severity": severity,
            "status": severity,
            "last_status": metrics.get("last_status"),
            "last_error": metrics.get("last_error"),
            "failure_started_at": metrics.get("failure_started_at"),
            "consecutive_failures": metrics.get("consecutive_failures"),
            "timestamp": now,
            "extra": dict(extra),
        }
        _PROVIDER_PINGS[pid] = rec
        _TELEMETRY_SEQ += 1
        entry: dict[str, Any] = {
            "id": _TELEMETRY_SEQ,
            "provider": pid,
            "provider_id": pid,
            "provider_raw": str(provider or ""),
            "capability": pipeline,
            "pipeline": pipeline,
            "model": str(extra.get("model") or ""),
            "kind": str(extra.get("kind") or "ping"),
            "success": ping_ok,
            "latency_ms": ping_latency,
            "http_status": int(http_status) if http_status is not None else None,
            "error": reason[:500] if not ping_ok else None,
            "fallback_target": None,
            "fallback_to": None,
            "fallback_from": None,
            "started_at": now,
            "ended_at": now,
            "timestamp": now,
            "detail": reason[:300] if not ping_ok else None,
            "severity": severity,
        }
        _TELEMETRY.append(entry)
    return rec


def get_provider_pings() -> dict[str, dict[str, Any]]:
    with _TELEMETRY_LOCK:
        return {k: dict(v) for k, v in _PROVIDER_PINGS.items()}


def telemetry_snapshot(provider: str | None = None, limit: int = 2500) -> list[dict[str, Any]]:
    with _TELEMETRY_LOCK:
        entries = [dict(e) for e in _TELEMETRY]
    if provider:
        pid = normalize_provider_id(provider)
        entries = [e for e in entries if e.get("provider") == pid]
    if limit and limit > 0:
        entries = entries[-limit:]
    return entries


def clear_provider_telemetry() -> None:
    """Test/debug helper; not exposed through a public route."""
    global _TELEMETRY_SEQ
    with _TELEMETRY_LOCK:
        _TELEMETRY.clear()
        _PROVIDER_PINGS.clear()
        _PROVIDER_METRICS.clear()
        _TELEMETRY_SEQ = 0


class Capability(str, Enum):
    TEXT = "text"
    IMAGE = "image"
    VIDEO = "video"
    EMBEDDINGS = "embeddings"
    AUDIO = "audio"
    SPEECH = "speech"
    CODE = "code"


@dataclass
class ProviderResult:
    success: bool
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    provider_name: str = ""
    latency_ms: float = 0.0


@dataclass
class RoutingLogEntry:
    capability: str
    provider_name: str
    success: bool
    latency_ms: float
    error: str | None = None
    timestamp: float = 0.0


class BaseProvider(ABC):
    """Abstract base for every generation provider."""

    name: str = ""
    capability: Capability | None = None
    health: str = "unknown"  # "healthy" | "degraded" | "down"
    priority: int = 100       # lower = tried first
    quota_remaining: int | None = None

    def __init__(self) -> None:
        self._consecutive_failures = 0
        self._total_requests = 0
        self._total_latency_ms = 0.0

    @abstractmethod
    def execute(self, **kwargs: Any) -> ProviderResult:
        ...

    @property
    def avg_latency_ms(self) -> float:
        if self._total_requests == 0:
            return 0.0
        return self._total_latency_ms / self._total_requests

    def record(self, result: ProviderResult) -> None:
        self._total_requests += 1
        self._total_latency_ms += result.latency_ms
        if result.success:
            self._consecutive_failures = 0
            self.health = "healthy"
        else:
            self._consecutive_failures += 1
            if self._consecutive_failures >= 3:
                self.health = "degraded"
            if self._consecutive_failures >= 10:
                self.health = "down"


# ──────────────────────────────────────────────────────────────
# Image providers
# ──────────────────────────────────────────────────────────────

class ComfySpaceImageProvider(BaseProvider):
    """Unified create/edit path on our own CPU image Space."""

    name = "HF"
    capability = Capability.IMAGE
    priority = 1
    health = "healthy"

    def execute(self, **kwargs: Any) -> ProviderResult:
        from core.image_gen import generate_comfy_space_image

        start = time.perf_counter()
        mode_label = "edit" if kwargs.get("reference_image") else "create"
        print(
            f"[ComfySpaceImageProvider] Priority #1 {mode_label} — "
            f"prompt={str(kwargs.get('prompt', ''))[:100]!r}"
        )
        try:
            result = generate_comfy_space_image(
                prompt=kwargs.get("prompt", ""),
                reference_image=kwargs.get("reference_image"),
                size=kwargs.get("size"),
                mode=kwargs.get("mode"),
                steps=kwargs.get("steps", 4),
                strength=kwargs.get("strength", 0.65),
            )
            elapsed = (time.perf_counter() - start) * 1000
            print(f"[ComfySpaceImageProvider] {mode_label} succeeded in {elapsed:.0f}ms")
            return ProviderResult(
                success=True,
                data=result,
                provider_name=self.name,
                latency_ms=elapsed,
            )
        except Exception as exc:
            elapsed = (time.perf_counter() - start) * 1000
            print(
                f"[ComfySpaceImageProvider] {mode_label} FAILED in {elapsed:.0f}ms — "
                f"{type(exc).__name__}: {exc}"
            )
            return ProviderResult(
                success=False,
                error=str(exc),
                provider_name=self.name,
                latency_ms=elapsed,
            )



class CloudflareImageProvider(BaseProvider):
    """Fast watermark-free image fallback via Cloudflare Workers AI (Flux 1 Schnell)."""

    name = "cloudflare_flux"
    capability = Capability.IMAGE
    priority = 2
    health = "healthy"
    required_keys: List[str] = ["CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"]

    def execute(self, **kwargs: Any) -> ProviderResult:
        from core.image_gen import generate_cloudflare_image

        print("[CloudflareImageProvider] Stage 2 fallback - Cloudflare Workers AI Flux 1 Schnell")
        start = time.perf_counter()
        try:
            payload = generate_cloudflare_image(
                prompt=kwargs["prompt"],
                reference_image=kwargs.get("reference_image"),
                size=kwargs.get("size"),
                mode=kwargs.get("mode"),
                steps=kwargs.get("steps", 8),
            )
            latency_ms = (time.perf_counter() - start) * 1000
            return ProviderResult(
                success=True,
                provider_name=self.name,
                data=payload if isinstance(payload, dict) else {"result": payload},
                latency_ms=latency_ms,
            )
        except Exception as exc:
            latency_ms = (time.perf_counter() - start) * 1000
            print(f"[CloudflareImageProvider] FAILED in {latency_ms:.0f}ms - {exc}")
            return ProviderResult(
                success=False,
                provider_name=self.name,
                error=str(exc)[:300],
                latency_ms=latency_ms,
            )

class HuggingFaceImageProvider(BaseProvider):
    """Primary free-cloud image path (Kontext edit / schnell text-to-image)."""

    name = "HuggingFace"
    capability = Capability.IMAGE
    priority = 10
    health = "healthy"

    def execute(self, **kwargs: Any) -> ProviderResult:
        from core.image_gen import generate_image as image_gen

        start = time.perf_counter()
        try:
            result = image_gen(
                prompt=kwargs.get("prompt", ""),
                api_key=kwargs.get("api_key"),
                enhance=kwargs.get("enhance", True),
                reference_image=kwargs.get("reference_image"),
                size=kwargs.get("size"),
                mode=kwargs.get("mode"),
                model=kwargs.get("model"),
                prefer="hf_only",
            )
            elapsed = (time.perf_counter() - start) * 1000
            return ProviderResult(
                success=True,
                data=result,
                provider_name=self.name,
                latency_ms=elapsed,
            )
        except Exception as exc:
            elapsed = (time.perf_counter() - start) * 1000
            return ProviderResult(
                success=False,
                error=str(exc),
                provider_name=self.name,
                latency_ms=elapsed,
            )


class PollinationsImageProvider(BaseProvider):
    name = "Pollinations"
    capability = Capability.IMAGE
    priority = 20
    health = "healthy"

    def execute(self, **kwargs: Any) -> ProviderResult:
        from core.image_gen import generate_image as pollinations_gen

        start = time.perf_counter()
        try:
            result = pollinations_gen(
                prompt=kwargs.get("prompt", ""),
                api_key=kwargs.get("api_key"),
                enhance=kwargs.get("enhance", True),
                reference_image=kwargs.get("reference_image"),
                size=kwargs.get("size"),
                mode=kwargs.get("mode"),
                model=kwargs.get("model"),
                prefer="pollinations",
            )
            elapsed = (time.perf_counter() - start) * 1000
            return ProviderResult(
                success=True,
                data=result,
                provider_name=self.name,
                latency_ms=elapsed,
            )
        except Exception as exc:
            elapsed = (time.perf_counter() - start) * 1000
            return ProviderResult(
                success=False,
                error=str(exc),
                provider_name=self.name,
                latency_ms=elapsed,
            )


class GeminiImageProvider(BaseProvider):
    """First image path: Google AI Studio native image generation/editing."""

    name = "Gemini"
    capability = Capability.IMAGE
    priority = 5
    health = "healthy"

    def execute(self, **kwargs: Any) -> ProviderResult:
        from core.image_gen import generate_image as image_gen

        start = time.perf_counter()
        try:
            result = image_gen(
                prompt=kwargs.get("prompt", ""),
                api_key=kwargs.get("api_key"),
                enhance=kwargs.get("enhance", True),
                reference_image=kwargs.get("reference_image"),
                size=kwargs.get("size"),
                mode=kwargs.get("mode"),
                model=kwargs.get("model"),
                prefer="gemini_only",
            )
            elapsed = (time.perf_counter() - start) * 1000
            return ProviderResult(
                success=True,
                data=result,
                provider_name=self.name,
                latency_ms=elapsed,
            )
        except Exception as exc:
            elapsed = (time.perf_counter() - start) * 1000
            return ProviderResult(
                success=False,
                error=str(exc),
                provider_name=self.name,
                latency_ms=elapsed,
            )


# ──────────────────────────────────────────────────────────────
# Video providers (stubs for future use)
# ──────────────────────────────────────────────────────────────

class PlaceholderVideoProvider(BaseProvider):
    name = "PlaceholderVideo"
    capability = Capability.VIDEO
    priority = 10
    health = "healthy"

    def execute(self, **kwargs: Any) -> ProviderResult:
        return ProviderResult(
            success=False,
            error="Video generation not yet available",
            provider_name=self.name,
        )


# ──────────────────────────────────────────────────────────────
# Provider Manager
# ──────────────────────────────────────────────────────────────

class ProviderManager:
    """Routes generation requests to the best available provider with automatic
    fallback on failure.  Internal-only; never expose provider details to users."""

    def __init__(self) -> None:
        self._providers: dict[Capability, list[BaseProvider]] = {
            Capability.TEXT: [],
            Capability.IMAGE: [
                ComfySpaceImageProvider(),
                CloudflareImageProvider(),
                GeminiImageProvider(),
                HuggingFaceImageProvider(),
                PollinationsImageProvider(),
            ],
            Capability.VIDEO: [
                PlaceholderVideoProvider(),
            ],
            Capability.EMBEDDINGS: [],
            Capability.AUDIO: [],
            Capability.SPEECH: [],
            Capability.CODE: [],
        }

        # Auto-discover and register third-party providers
        self._register_discovered("core.provider_alibaba")

        self.routing_log: list[RoutingLogEntry] = []
        self._max_log_entries = 500

    # ── Internal auto-discovery ────────────────────────────────

    def _register_discovered(self, module_path: str) -> None:
        try:
            import importlib
            mod = importlib.import_module(module_path)
            if not hasattr(mod, "discover"):
                return
            providers = mod.discover()
            for p in providers:
                if p.capability in self._providers:
                    self._providers[p.capability].append(p)
        except Exception as exc:
            print(f"[PROVIDER] Discovery from {module_path} skipped: {exc}")

    # ── public API used by app.py ─────────────────────────────

    def execute(self, capability: Capability, prefer: str | None = None, **kwargs: Any) -> ProviderResult:
        """Try every registered provider for *capability* in priority order until
        one succeeds.  Returns the first successful result; if all fail, returns
        the last failure.

        ``prefer`` names a provider to try FIRST (e.g. "QwenImage" for paid-tier
        or Studio storyboards). The rest still act as fallbacks, so a preferred
        provider being down degrades instead of failing.
        """
        providers = sorted(
            self._providers.get(capability, []),
            key=lambda p: (p.priority, p.avg_latency_ms),
        )
        want = str(prefer or "").strip().lower()
        hf_names = {"huggingface", "hugging face", "hf"}
        edit_modes = {"i2i", "image_to_image", "image-to-image", "edit", "edit_image"}
        is_reference_edit = bool(kwargs.get("reference_image")) or str(
            kwargs.get("mode") or ""
        ).strip().lower() in edit_modes
        # Identity-preserving edits must never be attempted by a text-only or
        # hosted backup provider, even when OpenRouter/Gemini is the active chat
        # provider. Only the Hugging Face Kontext/Qwen path may receive the
        # original reference bytes.
        if want in ("hf_only", "hf-only") or (
            capability == Capability.IMAGE and is_reference_edit and not want
        ):
            providers = [p for p in providers if p.name.lower() in hf_names]
        elif want in hf_names:
            providers = (
                [p for p in providers if p.name.lower() in hf_names]
                + [p for p in providers if p.name.lower() not in hf_names]
            )
        elif want:
            providers = (
                [p for p in providers if p.name.lower() == want]
                + [p for p in providers if p.name.lower() != want]
            )

        if not providers:
            return ProviderResult(
                success=False,
                error=f"No providers registered for {capability.value}",
            )

        last_result: ProviderResult | None = None
        provider_list = list(providers)
        for i, provider in enumerate(provider_list):
            if provider.health == "down":
                self._log(provider, False, 0.0, "provider marked down")
                continue

            result = provider.execute(**kwargs)
            provider.record(result)
            next_provider = provider_list[i + 1] if i + 1 < len(provider_list) else None
            self._log(
                provider, result.success, result.latency_ms, result.error,
                fallback_to=(next_provider.name if (next_provider and next_provider.health != "down") else None),
            )

            if result.success:
                return result

            last_result = result
            # Notify of fallback when another provider remains
            if next_provider is not None:
                if next_provider.health != "down":
                    try:
                        mark_last_failure_fallback(provider.name, next_provider.name)
                    except Exception:
                        pass
                    ProviderAdapter.notify_fallback(
                        provider.name,
                        next_provider.name,
                        reason=(result.error or "")[:120],
                    )

        return ProviderResult(
            success=False,
            error=(last_result.error if last_result else "All providers failed"),
        )

    # ── developer-mode queries (never user-facing) ────────────

    def provider_status(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for capability, providers in self._providers.items():
            for p in providers:
                entries.append({
                    "name": p.name,
                    "capability": capability.value,
                    "health": p.health,
                    "priority": p.priority,
                    "quota_remaining": p.quota_remaining,
                    "avg_latency_ms": round(p.avg_latency_ms, 1),
                    "total_requests": p._total_requests,
                })
        return entries

    def recent_routing_log(self, limit: int = 100) -> list[dict[str, Any]]:
        return [
            {
                "capability": e.capability,
                "pipeline": e.capability,
                "provider": normalize_provider_id(e.provider_name),
                "provider_raw": e.provider_name,
                "success": e.success,
                "latency_ms": round(e.latency_ms, 1),
                "error": e.error,
                "timestamp": e.timestamp,
                "kind": "primary",
            }
            for e in self.routing_log[-limit:]
        ]

    def metrics(self) -> dict[str, Any]:
        total = sum(
            p._total_requests
            for providers in self._providers.values()
            for p in providers
        )
        failed = sum(
            p._consecutive_failures
            for providers in self._providers.values()
            for p in providers
        )
        return {
            "total_requests": total,
            "consecutive_failures": failed,
            "providers_healthy": sum(
                1
                for providers in self._providers.values()
                for p in providers
                if p.health == "healthy"
            ),
            "providers_degraded": sum(
                1
                for providers in self._providers.values()
                for p in providers
                if p.health == "degraded"
            ),
            "providers_down": sum(
                1
                for providers in self._providers.values()
                for p in providers
                if p.health == "down"
            ),
        }

    # ── internals ─────────────────────────────────────────────

    def _log(self, provider: BaseProvider, success: bool, latency_ms: float,
             error: str | None = None, fallback_to: str | None = None) -> None:
        entry = RoutingLogEntry(
            capability=provider.capability.value if provider.capability else "",
            provider_name=provider.name,
            success=success,
            latency_ms=latency_ms,
            error=error,
            timestamp=time.time(),
        )
        self.routing_log.append(entry)
        if len(self.routing_log) > self._max_log_entries:
            self.routing_log = self.routing_log[-self._max_log_entries:]
        try:
            record_provider_call(
                provider_id=provider.name,
                provider=provider.name,
                capability=(provider.capability.value if provider.capability else ""),
                model="",
                ok=success,
                success=success,
                latency_ms=latency_ms,
                http_status=None,
                error=error,
                fallback_to=fallback_to,
                pipeline=(provider.capability.value if provider.capability else "generation"),
                kind="primary",
                started_at=entry.timestamp,
                ended_at=time.time(),
            )
        except Exception:
            pass


# ── Tier -> image provider mapping (env-controlled) ───────────────
# Pollinations stays the free-tier provider; Qwen is the higher-quality one.
# Override either without touching code.

def image_provider_for_tier(tier: str = "free") -> str:
    paid = str(tier or "").strip().lower() in ("paid", "pro", "premium")
    if paid:
        return os.getenv("IMAGE_PROVIDER_PAID", "QwenImage").strip()
    return os.getenv("IMAGE_PROVIDER_FREE", "Pollinations").strip()


# Storyboards are the showcase surface, so they default to the good model.
def studio_image_provider() -> str:
    return os.getenv("STUDIO_IMAGE_PROVIDER", "QwenImage").strip()


# Module-level singleton
_manager: ProviderManager | None = None


def get_manager() -> ProviderManager:
    global _manager
    if _manager is None:
        _manager = ProviderManager()
    return _manager


# ──────────────────────────────────────────────────────────────
# Per-key provider registry (Developer Mode cards)
# Every key in .env / os.environ gets its own dedicated card —
# never grouped.  Priority: Primary > Fallback > Auxiliary.
# ──────────────────────────────────────────────────────────────

# (display_name, role, priority_label, [env_var_names])
KNOWN_PROVIDERS: list[tuple[str, str, str, list[str]]] = [
    ("Cloudflare Vision",     "Vision / Chat",        "Primary",    ["CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"]),
    ("Cloudflare Flux",       "Image",                "Primary",    ["CLOUDFLARE_IMAGE_MODEL"]),
    ("Cloudflare R2",         "Storage",              "Primary",    ["R2_ACCOUNT_ID", "R2_BUCKET", "R2_ENDPOINT"]),
    ("NVIDIA NIM",            "Vision / Chat",        "Fallback",   ["NVIDIA_API_KEY"]),
    ("Baseten",               "Model Inference",        "Fallback",   ["BASETEN_API_KEY"]),
    ("Groq",                  "Chat",                 "Primary",    ["GROQ_API_KEY"]),
    ("OpenRouter",            "Chat",                 "Fallback",   ["OPENROUTER_API_KEY"]),
    ("Google Gemini",         "Chat / Vision",        "Fallback",   ["GOOGLE_GENERATIVE_AI_API_KEY"]),
    ("Alibaba / Qwen Studio", "Video / Image",        "Primary",    ["ALIBABA_MODEL_STUDIO_API_KEY"]),
    ("HuggingFace",           "Image / Video",        "Fallback",   ["HF_TOKEN"]),
    ("Pollinations",          "Image",                "Fallback",   ["IMAGE_PROVIDER_FREE"]),
    ("TinyFish",              "Web Crawl / Search",   "Primary",    ["TINYFISH_API_KEY"]),
    ("Google Search",         "Web Search",           "Primary",    ["GOOGLE_SEARCH_API_KEY"]),
    ("NewsCatcher",           "News Feed",            "Primary",    ["NEWSCATCHER_API_KEY"]),
    ("Currents",              "News Feed",            "Fallback",   ["CURRENTS_API_KEY"]),
    ("API-Sports",            "Sports Data",          "Primary",    ["API_SPORTS_KEY"]),
    ("MongoDB",               "Database",             "Primary",    ["MONGODB_URI"]),
    ("Pinecone",              "Vector DB",            "Primary",    ["PINECONE_API_KEY"]),
    ("VirusTotal",            "Link Security",        "Primary",    ["VIRUSTOTAL_API_KEY"]),
    ("Resend",                "Email",                "Primary",    ["RESEND_API_KEY"]),
    ("OpenCode",              "Coding Agent",         "Auxiliary",  ["OPENCODE_API_KEY"]),
]


def _env_has_any(vars_list: list[str]) -> bool:
    """True if *any* of the given env vars is set and non-empty."""
    return any(str(os.getenv(v) or "").strip() for v in vars_list)


def _hydrate_provider_entry(entry: dict[str, Any], metrics: dict[str, dict[str, Any]],
                            pings: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Attach canonical id, shared metrics and status color to one card."""
    pid = normalize_provider_id(entry.get("id") or entry.get("name") or "")
    entry["id"] = pid
    metric = dict(metrics.get(pid) or _blank_metrics(pid))
    ping = dict(pings.get(pid) or {})
    entry["metrics"] = metric
    entry["total_calls"] = metric.get("total_calls", 0)
    entry["success_calls"] = metric.get("success_calls", 0)
    entry["failed_calls"] = metric.get("failed_calls", 0)
    entry["total_requests"] = metric.get("total_calls", 0)
    entry["avg_latency_ms"] = metric.get("avg_latency_ms", 0.0)
    entry["latency_ms"] = ping.get("latency_ms", metric.get("avg_latency_ms", 0.0))
    entry["last_status"] = metric.get("last_status")
    entry["last_error"] = metric.get("last_error")
    entry["failure_started_at"] = metric.get("failure_started_at")
    entry["consecutive_failures"] = metric.get("consecutive_failures", 0)
    entry["fallback_to"] = metric.get("fallback_to")
    entry["ping"] = ping
    # Pings and real calls both write the same metrics record, so the derived
    # severity already reflects the newest event. A stale ping must never keep
    # a card red after a newer, successful chat/tool call has cleared it.
    severity = _severity_from_metrics(metric)
    if severity == "unknown" and ping.get("severity"):
        severity = ping["severity"]
    entry["severity"] = severity
    entry["health"] = (
        "healthy" if severity == "ok" else
        "degraded" if severity == "warning" else
        "down" if severity == "failing" else
        "unknown"
    )
    return entry


def get_configured_providers() -> list[dict[str, Any]]:
    """Return every configured provider as its own card entry.

    Scans os.environ (which load_dotenv() already populated from .env at
    import time) and builds one entry per known provider whose key(s) are
    present, plus auto-discovered entries for any additional *API_KEY /
    *TOKEN / *URI variables not already covered.  Every entry carries a
    canonical ``id`` plus live metrics from the shared store.
    """
    entries: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    seen_ids: set[str] = set()
    covered_env: set[str] = set()

    for name, role, priority, env_vars in KNOWN_PROVIDERS:
        covered_env.update(env_vars)
        if not _env_has_any(env_vars):
            continue
        key = name.lower()
        pid = normalize_provider_id(name)
        if key in seen_names or pid in seen_ids:
            continue
        seen_names.add(key)
        seen_ids.add(pid)
        entries.append({
            "id": pid,
            "name": name,
            "capability": role,
            "priority": priority,
            "health": "unknown",
            "quota_remaining": None,
            "avg_latency_ms": 0.0,
            "total_requests": 0,
            "_env_vars": env_vars,
        })

    # Auto-discovery: any additional *API_KEY / *TOKEN / *URI not covered above.
    for k, v in os.environ.items():
        kl = k.lower()
        is_secret = kl.endswith("_api_key") or kl.endswith("_token") or kl.endswith("_uri")
        if not is_secret:
            continue
        if not str(v or "").strip():
            continue
        if k in covered_env:
            continue
        # Derive a human name from the env var name.
        base = kl
        for suffix in ("_api_key", "_token", "_uri"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
                break
        parts = [p for p in base.split("_") if p]
        disp = " ".join(p.capitalize() for p in parts)
        pid = normalize_provider_id(disp)
        if disp.lower() in seen_names or pid in seen_ids:
            continue
        seen_names.add(disp.lower())
        seen_ids.add(pid)
        entries.append({
            "id": pid,
            "name": disp,
            "capability": "AI",
            "priority": "Primary",
            "health": "unknown",
            "quota_remaining": None,
            "avg_latency_ms": 0.0,
            "total_requests": 0,
            "_env_vars": [k],
        })

    # Sort so Primary first, then Fallback, then Auxiliary.
    pri_order = {"Primary": 0, "Fallback": 1, "Auxiliary": 2}
    entries.sort(key=lambda e: (pri_order.get(e["priority"], 9), e["name"].lower()))
    metrics = get_provider_metrics()
    pings = get_provider_pings()
    return [_hydrate_provider_entry(e, metrics, pings) for e in entries]


def get_provider_statuses() -> list[dict[str, Any]]:
    """Alias used by the Developer Mode API: cards with live metrics applied."""
    return get_configured_providers()
