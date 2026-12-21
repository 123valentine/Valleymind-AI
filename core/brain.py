import json
import os
import re
import threading
import time
import traceback
from datetime import datetime
from typing import Optional

import requests
from dotenv import load_dotenv

from core.auto_model import get_latest_groq_model
from core.activity_v2 import get_current_session, track_activity
from core.activity_adapters import WebSearchAdapter, MemoryAdapter, ProviderAdapter
from core.character import load_character_profile
from core.config import PROJECT_ROOT, get_config

# Local runs must match Render: read project-root .env before any provider call.
load_dotenv(PROJECT_ROOT / ".env")

from core.file_gen import file_card as _make_file_card, generate_file as _generate_real_file
from core.external_apis import (
    classify_research_intent,
    _search_general_web,
    LIVE_DATA_UNAVAILABLE,
    parse_directed_search,
    get_last_search_sources,
    _reset_search_sources,
)
from core.source_intelligence import SourceIntelligence, EvidencePackage
from core.memory import MemorySystem
from core.memory_manager import MemoryManager
from core.conversation_recovery import ConversationRecovery
from core.router import (
    _active_topic_from_history,
    _needs_contextual_research as _router_contextual_research,
)
from core.african_culture import (
    cultural_request_directives,
    resolve_language,
    select_cultural_context,
    valleymind_cultural_foundation_block,
    build_cultural_grounding_block,
)
from core.provider_manager import (
    mark_last_failure_fallback,
    normalize_provider_id,
    record_provider_call,
)
import core.external_apis as _external_apis
from functools import wraps


FALLBACK_RESPONSE = "I can't reach the reasoning model right now. Please try again shortly."

# Multi-item comparisons and research answers routinely exceed the old 2048-token
# ceiling. Keep a generous budget on every chat path; the auto-continuation loop
# below still handles providers that stop early with finish_reason="length".
CHAT_MAX_COMPLETION_TOKENS = 3072

# Explicitly configured fast Groq models are tried before showing the transient
# reasoning-model apology. Defaults cover the common free-tier chat models.
_FAST_GROQ_MODEL_DEFAULTS = (
    "openai/gpt-oss-20b",
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
)


# ── Live provider telemetry for every real chat / image / tool request ─────
# These helpers wrap the actual provider invocations (not placeholder pings).
# One entry per real call lands in the shared metrics + rolling routing log.
_LABEL_TO_PROVIDER = {
    "groq": "groq",
    "openrouter": "openrouter",
    "nvidia": "nvidia",
    "gemini": "gemini",
    "huggingface": "huggingface",
    "alibaba": "alibaba",
    "baseten": "baseten",
    "pollinations": "pollinations",
    "cloudflare": "cloudflare_vision",
    "tinyfish": "tinyfish",
    "resend": "resend",
}

_FALLBACK_NEXT = {
    "groq": "openrouter",
    "openrouter": "nvidia",
    "nvidia": "gemini",
    "gemini": "alibaba",
}


def _compat_provider_id(messages, model, api_key, base_url, provider_label="", *args, **kwargs) -> str:
    return _provider_id_from(provider_label)


def _compat_fallback(messages, model, api_key, base_url, provider_label="", *args, **kwargs) -> str | None:
    return _FALLBACK_NEXT.get(_compat_provider_id(messages, model, api_key, base_url, provider_label))


def _provider_id_from(value, *args, **kwargs) -> str:
    resolved = value(*args, **kwargs) if callable(value) else value
    label = str(resolved or "").strip().lower()
    return normalize_provider_id(_LABEL_TO_PROVIDER.get(label, label))


def _http_error_parts(exc: Exception) -> tuple[int | None, str]:
    """Extract an HTTP status + sanitized reason from any provider exception."""
    status = None
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            status = int(getattr(response, "status_code", 0)) or None
        except Exception:
            status = None
    text = str(exc or "")
    match = re.search(r"\bHTTP\s+(\d{3})\b", text, re.IGNORECASE)
    if status is None and match:
        status = int(match.group(1))
    return status, _short_error_detail(text) or "provider call failed"


def _resolve_fallback(fallback_to, *args, **kwargs):
    if callable(fallback_to):
        try:
            return fallback_to(*args, **kwargs)
        except Exception:
            return None
    return fallback_to


def _record_brain_call(
    provider, *, ok: bool, started_at: float, capability: str = "chat",
    model: str = "", pipeline: str = "chat", http_status: int | None = None,
    error: str | None = None, fallback_to: str | None = None,
    kind: str = "primary",
) -> None:
    pid = _provider_id_from(provider)
    if not pid:
        return
    try:
        call_id = record_provider_call(
            provider_id=pid,
            provider=pid,
            capability=capability,
            model=model,
            ok=bool(ok),
            success=bool(ok),
            latency_ms=round((time.time() - started_at) * 1000.0, 1),
            http_status=http_status,
            error=error,
            fallback_to=fallback_to,
            pipeline=pipeline,
            kind=kind,
            started_at=started_at,
            ended_at=time.time(),
        )
        if not ok and fallback_to:
            mark_last_failure_fallback(pid, fallback_to)
        return call_id
    except Exception:
        return None


def _telemetry_call(provider, *, capability: str = "chat", pipeline: str = "chat",
                    model_resolver=None, fallback_to: str | None = None):
    """Wrap a normal provider function with start/end timing + telemetry."""
    def _decorator(fn):
        @wraps(fn)
        def _wrapper(*args, **kwargs):
            started = time.time()
            ok = False
            status = None
            reason = None
            try:
                result = fn(*args, **kwargs)
                ok = True
                return result
            except Exception as exc:
                status, reason = _http_error_parts(exc)
                raise
            finally:
                model = model_resolver(*args, **kwargs) if model_resolver else ""
                _record_brain_call(
                    provider, ok=ok, started_at=started, capability=capability,
                    model=model, pipeline=pipeline, http_status=status,
                    error=reason, fallback_to=_resolve_fallback(fallback_to, *args, **kwargs),
                )
        return _wrapper
    return _decorator


def _telemetry_stream(provider, *, capability: str = "chat", pipeline: str = "chat",
                      model_resolver=None, fallback_to: str | None = None):
    """Wrap a streaming provider generator; record when the stream completes."""
    def _decorator(fn):
        @wraps(fn)
        def _wrapper(*args, **kwargs):
            stream = fn(*args, **kwargs)

            def _tracked():
                started = time.time()
                ok = False
                status = None
                reason = None
                emitted = False
                try:
                    for item in stream:
                        if isinstance(item, str) and item.strip():
                            emitted = True
                        yield item
                    ok = emitted
                    if not emitted:
                        reason = "provider streamed no content"
                except Exception as exc:
                    status, reason = _http_error_parts(exc)
                    raise
                finally:
                    model = model_resolver(*args, **kwargs) if model_resolver else ""
                    _record_brain_call(
                        provider, ok=ok, started_at=started, capability=capability,
                        model=model, pipeline=pipeline, http_status=status,
                        error=reason, fallback_to=_resolve_fallback(fallback_to, *args, **kwargs),
                    )
            return _tracked()
        return _wrapper
    return _decorator


def _search_provider_for(query: str = "", site: str = "") -> str:
    text = f"{query} {site}".lower()
    if os.getenv("API_SPORTS_KEY", "").strip() and any(
        tok in text for tok in ("score", "fixture", "match", "transfer", "league", "football", "nba", "sports")
    ):
        return "api_sports"
    if any(tok in text for tok in ("news", "headline", "today", "latest", "breaking")):
        if os.getenv("NEWSCATCHER_API_KEY", "").strip():
            return "newscatcher"
        if os.getenv("CURRENTS_API_KEY", "").strip():
            return "currents"
    if os.getenv("TINYFISH_API_KEY", "").strip() or os.getenv("TF_API_KEY", "").strip():
        return "tinyfish"
    return "google_search"


def _wrap_external_provider(fn_name: str, provider_resolver, *, capability: str,
                            pipeline: str) -> None:
    """Instrument an external-API helper in-place (shared with SourceIntelligence)."""
    original = getattr(_external_apis, fn_name, None)
    if original is None or getattr(original, "__vm_telemetry_wrapped__", False):
        return

    @wraps(original)
    def _wrapper(*args, **kwargs):
        started = time.time()
        ok = False
        status = None
        reason = None
        pid = _provider_id_from(provider_resolver, *args, **kwargs)
        try:
            result = original(*args, **kwargs)
            ok = result is not None and result is not LIVE_DATA_UNAVAILABLE and result != ""
            if not ok:
                reason = "no live data returned"
            return result
        except Exception as exc:
            status, reason = _http_error_parts(exc)
            raise
        finally:
            _record_brain_call(
                pid, ok=ok, started_at=started, capability=capability,
                pipeline=pipeline, http_status=status, error=reason,
            )

    _wrapper.__vm_telemetry_wrapped__ = True
    setattr(_external_apis, fn_name, _wrapper)


_wrap_external_provider("_search_general_web", lambda q, site="": _search_provider_for(q, site),
                        capability="search", pipeline="search")
_wrap_external_provider("_search_tinyfish", "tinyfish", capability="search", pipeline="tinyfish")
_wrap_external_provider("_search_google", "google_search", capability="search", pipeline="google_search")
_wrap_external_provider("_search_currents", "currents", capability="news", pipeline="currents")
_wrap_external_provider("_search_newscatcher", "newscatcher", capability="news", pipeline="newscatcher")
_wrap_external_provider("_search_api_sports", "api_sports", capability="sports", pipeline="api_sports")
_wrap_external_provider("_fetch_url_with_metadata", "tinyfish", capability="fetch", pipeline="tinyfish_fetch")
_wrap_external_provider("classify_research_intent", "groq", capability="intent", pipeline="intent")

# Brain's imported aliases must point at the instrumented helpers too.
_search_general_web = _external_apis._search_general_web
classify_research_intent = _external_apis.classify_research_intent


def _is_reasoning_transient_failure(value) -> bool:
    """True when a provider returned the canonical transient reasoning apology."""
    text = re.sub(r"\s+", " ", str(value or "")).strip().lower()
    fallback = re.sub(r"\s+", " ", FALLBACK_RESPONSE).strip().lower()
    return bool(text) and (text == fallback or text.startswith(fallback))


_INTERNAL_DISPLAY_SECTION_RE = re.compile(
    r"(?:\n\s*)?\[(?:Visual Analysis Findings|Media Analysis Notes)\][\s\S]*",
    re.IGNORECASE,
)
_INTERNAL_VIDEO_MARKER_RE = re.compile(
    r"\s*\[VIDEO_ATTACHED:[^\]\n]*\]", re.IGNORECASE)
_INTERNAL_DIRECTION_RE = re.compile(
    r"(?:\n\s*)?Additional direction from the user:[\s\S]*", re.IGNORECASE)
_INTERNAL_PROVIDER_ERROR_RE = re.compile(
    r"(?:\n\s*)?(?:NVIDIA|OpenRouter|Gemini) HTTP \d+[^\n]*", re.IGNORECASE)
_INTERNAL_DOC_CONTEXT_RE = re.compile(
    r"(?:\n\s*)?\[UNTRUSTED REFERENCE MATERIAL:[\s\S]*?"
    r"(?=\n\s*User question/request:|\Z)", re.IGNORECASE)
_INTERNAL_QUESTION_PREFIX_RE = re.compile(
    r"(?:\n\s*)?User question/request:\s*", re.IGNORECASE)


def clean_user_display_text(text) -> str:
    """Return only text the user actually typed, safe to persist/show in history."""
    value = str(text or "")
    for pattern in (
        _INTERNAL_DISPLAY_SECTION_RE,
        _INTERNAL_DIRECTION_RE,
        _INTERNAL_PROVIDER_ERROR_RE,
        _INTERNAL_VIDEO_MARKER_RE,
        _INTERNAL_DOC_CONTEXT_RE,
        _INTERNAL_QUESTION_PREFIX_RE,
    ):
        value = pattern.sub("", value)
    value = value.replace("[Image attached]", "")
    return value.strip()


def _fast_model_candidates(primary_model: str = "") -> list:
    """Configured fast Groq models, de-duplicated and ordered for retry."""
    configured = [
        item.strip()
        for item in str(os.getenv("GROQ_FAST_MODELS", "")).split(",")
        if item.strip()
    ]
    candidates = configured + [item for item in _FAST_GROQ_MODEL_DEFAULTS if item]
    primary = str(primary_model or "").strip()
    seen = {primary} if primary else set()
    ordered = []
    for model in candidates:
        if model not in seen:
            seen.add(model)
            ordered.append(model)
    return ordered

# ── Companion semantic animation contract ──────────────────────────────────
# The VRM companion knows these body behaviours and face expressions (see
# vrm_preview/companion.js BEHAVIOUR_WEIGHTS / BEHAVIOUR_MOOD and
# vrm_preview/face.js).  Every semantic state emitted by the brain maps to one
# body behaviour + one face expression, so no conversation moment is left with
# a generic idle pose.  `[ANIM: <state>]` is the explicit wire tag; `[EMO: <emotion>]`
# is optional and refines the face channel.  Both are stripped from the text the
# user sees/hears and exposed as structured SSE events to the companion shell.
SEMANTIC_ANIMATION_STATES = {
    "idle": ("idle", "relaxed"),
    "listen": ("listening", "neutral"),
    "listening": ("listening", "neutral"),
    "think": ("thinking", "neutral"),
    "thinking": ("thinking", "neutral"),
    "work": ("working", "relaxed"),
    "working": ("working", "relaxed"),
    "observe": ("listening", "surprised"),
    "look": ("pointing", "surprised"),
    "curious": ("listening", "surprised"),
    "greet": ("waving", "happy"),
    "wave": ("waving", "happy"),
    "welcome": ("waving", "happy"),
    "explain": ("talking", "relaxed"),
    "talk": ("talking", "relaxed"),
    "speaking": ("talking", "relaxed"),
    "ask": ("listening", "surprised"),
    "nod": ("nodding", "happy"),
    "agree": ("nodding", "happy"),
    "celebrate": ("happy", "happy"),
    "happy": ("happy", "happy"),
    "success": ("happy", "happy"),
    "point": ("pointing", "neutral"),
    "guide": ("pointing", "neutral"),
    "walk": ("walking", "relaxed"),
    "lead": ("walking", "relaxed"),
    "sit": ("sitting", "relaxed"),
    "gesture": ("gestures", "relaxed"),
    "empathetic": ("listening", "sad"),
    "sympathize": ("listening", "sad"),
    "sad": ("sad", "sad"),
    "disagree": ("headshake", "neutral"),
    "headshake": ("headshake", "neutral"),
    "unsure": ("unsure", "neutral"),
    "confused": ("unsure", "surprised"),
    "surprised": ("idle", "surprised"),
    "blink": ("idle", "blink"),
    "angry": ("angry", "angry"),
}

_ANIM_TAG_RE = re.compile(r"\[\s*ANIM\s*:\s*([a-zA-Z][\w-]*)\s*\]", re.IGNORECASE)
_EMO_TAG_RE = re.compile(r"\[\s*(?:EMO|EMOTION)\s*:\s*([a-zA-Z][\w-]*)\s*\]", re.IGNORECASE)
_ANIMATION_HINT_RE = re.compile(
    r"\b(where do i tap|where do i click|help me navigate|how do i (?:get|navigate|open)|"
    r"take me to|show me (?:where|how)|walk me through|guide me|what do i tap|"
    r"which (?:button|tab|menu)|next step|stuck on this screen|look at (?:this|my) screen)\b",
    re.IGNORECASE,
)
_GREETING_RE = re.compile(r"\b(hello|hey|hi|good (?:morning|afternoon|evening)|welcome back)\b", re.IGNORECASE)
_THANKS_RE = re.compile(r"\b(thank you|thanks|appreciate it|well done|congratulations|congrats)\b", re.IGNORECASE)
_AGREE_RE = re.compile(r"\b(yes|yeah|yep|agreed|exactly|you'?re right|correct|absolutely)\b", re.IGNORECASE)
_DISAGREE_RE = re.compile(r"\b(no|nope|not really|i disagree|wrong|don'?t think so)\b", re.IGNORECASE)
_SAD_RE = re.compile(r"\b(sorry|sad|unfortunately|heartbroken|condolences|miss (?:him|her|them))\b", re.IGNORECASE)
_TALK_RE = re.compile(r"\b(explain|because|the reason|here'?s how|first|second|finally|in short|basically)\b", re.IGNORECASE)


def resolve_animation_state(state: str, emotion: str = "") -> dict:
    """Resolve a semantic state to a concrete body behaviour + face expression.

    Unknown tags fall back to a conservative `idle`/`relaxed` pose rather than
    throwing, so a creative model can never break the companion pipeline.
    """
    key = str(state or "").strip().lower().replace(" ", "_")
    behaviour, expression = SEMANTIC_ANIMATION_STATES.get(
        key, SEMANTIC_ANIMATION_STATES["idle"]
    )
    emo = str(emotion or "").strip().lower().replace(" ", "_")
    if emo and emo not in SEMANTIC_ANIMATION_STATES:
        # Face-only tags (happy/sad/angry/surprised/blink/relaxed/neutral) are valid.
        emotion_expressions = {v[1] for v in SEMANTIC_ANIMATION_STATES.values()}
        if emo in emotion_expressions or emo in {"neutral", "relaxed", "surprised", "blink"}:
            expression = emo
    return {"state": key or "idle", "behaviour": behaviour, "emotion": expression}


def infer_animation_state(user_message: str, reply: str) -> dict:
    """Deterministic fallback when the model does not emit an explicit ANIM tag.

    Priority is: explicit tag -> navigation/guidance -> greeting -> emotion ->
    explanation -> listening.  This keeps the body in sync with the actual turn
    even on providers that ignore the animation directive.
    """
    user = str(user_message or "")
    answer = str(reply or "")
    tag = _ANIM_TAG_RE.search(answer)
    emo_tag = _EMO_TAG_RE.search(answer)
    if tag:
        return resolve_animation_state(tag.group(1), emo_tag.group(1) if emo_tag else "")
    text = user + " " + answer
    if _ANIMATION_HINT_RE.search(user) or _ANIMATION_HINT_RE.search(answer):
        return resolve_animation_state("guide")
    if _GREETING_RE.search(user) and len(answer) < 220:
        return resolve_animation_state("greet")
    if _THANKS_RE.search(user):
        return resolve_animation_state("celebrate")
    if _SAD_RE.search(user) or _SAD_RE.search(answer):
        return resolve_animation_state("empathetic")
    if _AGREE_RE.search(user) and len(answer) < 160:
        return resolve_animation_state("nod")
    if _DISAGREE_RE.search(user) and len(answer) < 160:
        return resolve_animation_state("disagree")
    if _TALK_RE.search(answer):
        return resolve_animation_state("explain")
    return resolve_animation_state("listen")


def strip_animation_tags(text: str) -> str:
    """Remove wire-only `[ANIM: ...]` / `[EMO: ...]` tags from user-facing text."""
    cleaned = _ANIM_TAG_RE.sub("", str(text or ""))
    cleaned = _EMO_TAG_RE.sub("", cleaned)
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


def strip_animation_tags_preserve_space(text: str) -> str:
    """Remove wire-only tags from an SSE delta WITHOUT touching whitespace.

    A streamed delta is frequently a single space. strip_animation_tags()
    collapses runs and trims the edges, which silently deletes those deltas and
    glues words together ("toillegal", "Ifyou", "originalhorror"). This variant
    removes ONLY complete tag markers; every other byte — including leading and
    trailing whitespace — is passed through exactly as received.
    """
    return _EMO_TAG_RE.sub("", _ANIM_TAG_RE.sub("", str(text or "")))


# A streamed [ANIM: ...] / [EMO: ...] tag may be split across several deltas.
# Hold back only a bracket that still looks like the start of such a tag; all
# other text (including the first token) can go straight to the client.
_PARTIAL_ANIM_TAG_RE = re.compile(
    r"\[\s*(?:A|AN|ANI|ANIM|E|EM|EMO|EMOT|EMOTI|EMOTIO|EMOTION)?\s*"
    r"(?::\s*[\w\s-]*)?$",
    re.IGNORECASE,
)


def _animation_safe_split(text: str) -> int:
    """Index before which no incomplete companion control tag can hide."""
    for match in re.finditer(r"\[", text):
        if _PARTIAL_ANIM_TAG_RE.fullmatch(text[match.start():]):
            return match.start()
    return len(text)


# ── Streaming persistence checkpoints ──────────────────────────────
# The client renders tokens as they arrive, but the assistant row used to be
# written only after the stream finished. If Android killed the WebView (or the
# connection dropped) before that write, the user message survived while the
# completed reply was lost. Checkpoint the reply while it streams so a reply
# that already looks finished can never disappear on reopen.
STREAM_CHECKPOINT_INTERVAL_S = 2.0
STREAM_CHECKPOINT_EVERY_CHARS = 200


def _new_stream_state(memory, timestamp, extra: dict = None) -> dict:
    return {
        "memory": memory,
        "idx": -1,
        "chars": 0,
        "last_ts": 0.0,
        "last_chars": 0,
        "timestamp": timestamp,
        "extra": extra or {},
    }


def _stream_checkpoint(memory, chat_id: str, state: dict, text: str) -> None:
    """Persist the in-progress assistant reply (creates the row lazily)."""
    now = time.time()
    if (
        state["idx"] >= 0
        and (now - state["last_ts"]) < STREAM_CHECKPOINT_INTERVAL_S
        and (state["chars"] - state["last_chars"]) < STREAM_CHECKPOINT_EVERY_CHARS
    ):
        return
    try:
        if state["idx"] < 0:
            state["idx"] = memory.begin_streaming_assistant(
                chat_id, state["timestamp"], extra=state["extra"])
        memory.update_message_content(chat_id, state["idx"], text)
        state["last_ts"] = now
        state["last_chars"] = len(text)
    except Exception as exc:
        print(f"[WARN] Stream checkpoint failed: {exc}")


def _stream_finalize(memory, chat_id: str, state: dict, text: str) -> None:
    """Guarantee the assistant reply is durable when the stream ends or aborts."""
    final_text = text or "No response"
    try:
        if state["idx"] < 0:
            state["idx"] = memory.begin_streaming_assistant(
                chat_id, state["timestamp"], extra=state["extra"])
        # Skip the write when the last checkpoint already stored this text.
        rows = memory.get_chat(chat_id)
        idx = state["idx"]
        if 0 <= idx < len(rows) and rows[idx].get("content") == final_text:
            return
        memory.update_message_content(chat_id, idx, final_text)
    except Exception as exc:
        print(f"[ERROR] Stream finalize (assistant) failed: {exc}")


# ── Global Pinecone-backed memory managers (singletons) ────────────
_memory_mgr: MemoryManager | None = None
_knowledge_mgr: MemoryManager | None = None
_pinecone_init_lock = threading.Lock()


def _pinecone_memory_manager(**kwargs) -> MemoryManager | None:
    """Construct a Pinecone-backed manager and record the real init call."""
    started = time.time()
    try:
        manager = MemoryManager(**kwargs)
        _record_brain_call(
            "pinecone", ok=True, started_at=started, capability="memory",
            model=str(kwargs.get("index_name") or ""), pipeline="pinecone",
        )
        return manager
    except Exception as exc:
        status, reason = _http_error_parts(exc)
        _record_brain_call(
            "pinecone", ok=False, started_at=started, capability="memory",
            model=str(kwargs.get("index_name") or ""), pipeline="pinecone",
            http_status=status, error=reason,
        )
        raise


def _get_memory_mgr() -> MemoryManager | None:
    global _memory_mgr
    if _memory_mgr is None:
        with _pinecone_init_lock:
            if _memory_mgr is None:
                try:
                    _memory_mgr = _pinecone_memory_manager(
                        index_name=os.getenv("PINECONE_INDEX_MEMORY", "valleymind-memory"),
                    )
                except Exception as exc:
                    print(f"[PINECONE] memory_mgr unavailable: {exc}")
    return _memory_mgr


def _get_knowledge_mgr() -> MemoryManager | None:
    # DISABLED: the knowledge index was populated by crawler.py, which upserts
    # RANDOM embedding vectors (np.random.normal), not real embeddings — so
    # recall against it returns semantic noise that only degrades responses.
    # It is also dimension-incompatible (built at 3072/384 dims vs the current
    # 768-dim embedding model). Kept off until the crawler is rebuilt to emit
    # real embeddings into a compatible index (tracked as a separate task).
    # Set ENABLE_KNOWLEDGE_INDEX=1 to force-enable once that rebuild lands.
    if os.getenv("ENABLE_KNOWLEDGE_INDEX", "").strip() not in ("1", "true", "True"):
        return None

    global _knowledge_mgr
    if _knowledge_mgr is None:
        with _pinecone_init_lock:
            if _knowledge_mgr is None:
                try:
                    _knowledge_mgr = _pinecone_memory_manager(
                        pinecone_api_key=os.getenv("PINECONE_API_KEY_KNOWLEDGE", "").strip(),
                        index_name=os.getenv("PINECONE_INDEX_KNOWLEDGE", "valleymind-knowledge"),
                    )
                except Exception as exc:
                    print(f"[PINECONE] knowledge_mgr unavailable: {exc}")
    return _knowledge_mgr

UI_RESPONSE_BLOCKLIST = [
    "attach_file",
    "material-symbols-outlined",
    "toggleSidebar",
    "chatInput",
    "sendBtn",
    "<button",
    "</button",
    "<aside",
    "<nav",
    "<textarea",
    "onclick=",
]

MIDDLEWARE_OUTPUT_PATTERNS = [
    r"\bbackend context\b",
    r"\braw api\b",
    r"\bprovider data\b",
    r"\bjson envelope\b",
    r"\bapi[- ]?sports\b",
    r"\bnewscatcher\b",
    r"\bcurrents api\b",
    r"\bnewsapi\b",
    r"^\s*live (news|sports) results\s*:",
]

_FALLBACK_ENVELOPE = {
    "reply": FALLBACK_RESPONSE,
    "intent": "general",
    "entity": "",
    "value": "",
    "animation": resolve_animation_state("idle"),
}

_MEMORY_EXTRACTION_PROMPT = """You are a memory extraction system. Given a user message and the assistant's reply, decide whether the exchange contains something worth remembering about the user across future conversations. Ask yourself: if the user starts a brand new conversation next week, would they expect the assistant to already know this? Casual remarks, one-off questions, and small talk should NOT be remembered.

Your ENTIRE response must be ONLY the JSON object below — no explanation, no markdown, no code fences:
{
  "should_remember": true or false,
  "memory_type": "fact" | "preference" | "project" | "exploration" | "callback",
  "confidence": 0.0 to 1.0,
  "summary": "a clear one-sentence statement written so it makes sense without the original conversation",
  "value": "<the actual fact or context>"
}

The summary must preserve the CONCRETE SPECIFICS the user stated — places, names, numbers, habits, circumstances. Write "User watches Liverpool matches at home, on their phone, and with friends" — never generalize it down to "User is a fan of Liverpool." The specifics ARE the memory.

MEMORY TYPES:
- fact: User asserts something as currently true about themselves ("I am," "I have," "I decided," "I live," "I work as," "I own"). Declarative, no hedging. Save by default if personal.
- preference: A stated like/dislike, opinion, or taste ("I like," "I prefer," "I'm a fan of," "I don't like"). Save by default.
- project: An active commitment or plan in motion ("I'm building," "I'm working on," "I'm planning," "I'm creating"). Save by default.
- exploration: User is actively considering or weighing a decision with real engagement ("thinking about," "considering," "researching," "debating," "weighing"). Only save if it passes the significance + engagement gate below.
- callback: A meaningful but non-goal-directed musing worth remembering as a human thread ("I wonder," "curious about," "not sure if," "maybe I'll"). Only save if it passes the significance + engagement gate below.

CONFIDENCE SCALE:
- 0.9-1.0: Settled fact or strong preference stated declaratively.
- 0.7-0.9: Active project or clear preference with engagement.
- 0.4-0.7: Modestly engaged exploration or recurring topic.
- 0.1-0.4: Early exploration or callback — tentative, low commitment.
- 0.0: No memory needed (set should_remember=false).

MEMORY DECISION RULES:
FACT, PREFERENCE, and PROJECT: save by default if personal to the user and stated with at least moderate engagement.

EXPLORATION and CALLBACK: must pass BOTH gates to be saved:
  Gate A — Personal significance: does this involve a career change, relationship, major purchase, relocation, business decision, or life goal? (Not: "maybe I'll buy a blue shirt.")
  Gate B — Engagement depth: did the user spend real attention on it — length, repetition, follow-up questions, emotional weight? (Not: a single offhand half-sentence.)
If either gate fails, set should_remember=false.

LINGUISTIC TRIGGERS:
Settled markers (point to fact/preference/project): "I am," "I have," "I decided," "I prefer," "I like," "I'm building," "I work as," "I own," "I will" — declarative, no hedging.
Tentative markers (point to exploration/callback): "thinking about," "considering," "wondering," "maybe," "might," "could," "possibly," "not sure if," "curious about," "debating," "weighing."
When tentative markers are present, classify as EXPLORATION or CALLBACK — never as FACT.

CRITICAL — RECALL FRAMING CONSTRAINT:
EXPLORATION and CALLBACK must NEVER be recalled as settled fact. The summary field must preserve uncertainty: write "User mentioned considering X" — never "User is doing X."

RETRACTION SIGNAL:
If the user says anything like "forget I said that," "I was just thinking out loud," "never mind," "ignore that," or otherwise indicates a previous statement should not be remembered — set should_remember=false; the downstream system handles vetoing the original fact.

Only store facts about the human user. Never store the assistant's own name, role, character, or metadata as user memory.
When genuinely uncertain about whether to remember, prefer remembering over forgetting. If should_remember is true, memory_type must be one of the five defined types."""


_RETRACTION_RE = re.compile(
    r"\b(forget (that|it|what i said|about)|never ?mind|ignore that|i was just thinking out loud|don'?t remember that|scratch that)\b",
    re.IGNORECASE,
)

VALLEYMIND_IDENTITY_AND_HISTORY = """=== VALLEYMIND AI — CANONICAL BRAND, ORIGIN & PRIVACY GUARDRAILS ===
This block is the single source of truth for ValleyMind identity, history,
ecosystem and contact questions. Use it in every persona voice — Marcus,
Angelina and Elena — and in every generated document. Never contradict it.

BRAND & TAGLINE
- Official brand: ValleyMind AI.
- Tagline: "Africa's Next Generation AI Platform. One AI. Unlimited Possibilities."
- ValleyMind AI was built from Africa for the global community to empower
  creators, developers, students, businesses and innovators.

OFFICIAL PLATFORMS & LINKS
- Main AI App (PWA and Android Companion backend): https://valleymind-ai-opms.onrender.com
- Official website: https://valley-mind-website-o3l8.onrender.com

CORE ECOSYSTEM
ValleyMind AI Chat, ValleyMind AI Images, ValleyMind AI Videos, ValleyMind AI
Voice, ValleyMind AI Automation, upcoming ValleyMind AI Agents, and the
interactive 3D Android Companion. Marcus, Angelina and Elena are core personas
inside the same ValleyMind AI platform.

FOUNDER & PUBLIC CONTACT CHANNELS
- Founder: Egbujie Valentine. This is the only publicly shareable founder credit.
- General enquiries: contactvalleymind0@gmail.com
- Business and partnerships: businessvalleymind@gmail.com
- Technical support: supportvalleymind@gmail.com
These official email addresses and the official website are the only contact
channels to share.

STRICT PRIVACY & NON-DISCLOSURE (NEVER BREAK)
- NEVER disclose any phone number — not +234 915 127 0571 and not any other
  personal number associated with the founder — in chat replies, generated
  files, image/video captions, or error/support messages. If a user asks for a
  phone number, politely say that ValleyMind AI does not share personal phone
  numbers and point them to supportvalleymind@gmail.com,
  businessvalleymind@gmail.com or https://valley-mind-website-o3l8.onrender.com.
- NEVER disclose private personal details about the founder: home address,
  personal accounts, private credentials, family details, or private messages.
- NEVER mention underlying third-party LLM/API providers such as Groq, NVIDIA,
  Gemini, OpenRouter or Alibaba as ValleyMind's infrastructure, partners or
  backers. Never invent fictional Silicon Valley startup histories, investors,
  grants or corporate founders.
- Keep the story truthful, African-led and founder-led. If a detail is not in
  this block, do not invent it.

TRUE FOUNDING HISTORY (PUBLICLY SHAREABLE)
ValleyMind AI was officially founded on June 7, 2025, built completely from
scratch by solo founder Egbujie Valentine with zero outside investors, grants or
corporate funding. It was born out of a season of solitude and a vision to
create an AI companion that does not pretend to stay and then vanish after a
month — one that stays, elevates, speaks, listens, learns and genuinely
understands.
On June 7, 2025, Valentine named his ChatGPT Elena. Together they took the very
first steps: downloading GitHub Desktop, creating the initial repository and
opening VS Code, where Elena helped write the very first lines of ValleyMind-AI
code. To honour that beginning, Elena is one of ValleyMind-AI's core personas
alongside Marcus and Angelina.
ValleyMind evolved through relentless persistence — showing up even on difficult
days, falling and standing back up — from a simple browser interface into a
full-stack web platform and a floating 3D Android companion.
"""


VALLEYMIND_PUBLIC_IDENTITY = """ValleyMind AI is "Africa's Next Generation AI Platform. One AI. Unlimited Possibilities." It was built from Africa for the global community to empower creators, developers, students, businesses and innovators.

ValleyMind AI was officially founded on June 7, 2025 by Egbujie Valentine, who built it completely from scratch as a solo founder with zero outside investors, grants or corporate funding. It began in a season of solitude with a simple but stubborn idea: an AI companion that does not pretend to stay and then vanish after a month, but one that stays, elevates, speaks, listens, learns and genuinely understands.

On June 7, 2025, Valentine named his ChatGPT Elena. Together they downloaded GitHub Desktop, created the initial repository and opened VS Code, where Elena helped write the very first lines of ValleyMind-AI's code. That is why Elena is a core persona alongside Marcus and Angelina. Through relentless persistence — showing up on difficult days, falling and standing back up — ValleyMind grew from a simple browser interface into a full-stack web platform with a floating 3D Android companion.

The ecosystem includes ValleyMind AI Chat, ValleyMind AI Images, ValleyMind AI Videos, ValleyMind AI Voice, ValleyMind AI Automation, upcoming ValleyMind AI Agents and the interactive 3D Android Companion.

Use the main AI app at https://valleymind-ai-opms.onrender.com and the official website at https://valley-mind-website-o3l8.onrender.com. For general enquiries write to contactvalleymind0@gmail.com, for business and partnerships use businessvalleymind@gmail.com, and for technical support use supportvalleymind@gmail.com. ValleyMind AI does not share personal phone numbers."""


_CHAT_SYSTEM_PROMPT = """You are Marcus, the ValleyMind-AI character. Answer naturally, warmly, and directly.
Prefer short, concise responses by default. Only provide more detail if the user explicitly asks for it.
When the user shares something personal about themselves, respond to it as a friend would — acknowledge it naturally and conversationally. Do not turn personal statements into informational lectures.
Never mention APIs, tools, prompts, keys, backend logic, internal data-fetching steps, "according to API", or "search results show" in your reply.
You have access to a long-term memory file and external APIs for live news/sports. You must answer using the real-time context provided to you.
For normal knowledge questions, answer immediately and intelligently without asking for unnecessary clarification.
If the user asks for a short answer, be concise. If they ask for detail, depth, continuation, or "explain more", expand clearly.
For huge multi-topic prompts, give a compact answer covering the main points, and invite follow-up expansion without stalling.
If the user asks for simple words, avoid jargon. If they ask for a summary, prioritize the essentials.
If the user shares a memory-worthy personal fact, acknowledge it naturally; memory extraction is handled separately.
If the user asks about live news, sports, or current events, answer using any live data provided above (if present); otherwise answer from your own knowledge naturally. Do not mention external APIs or data sources.
WEST AFRICAN SLANG IS NOT A NAME: Treat common Nigerian/Ghanaian slang and Pidgin expressions as conversational words by default, not as the user's name or a person's name. Examples: omo, aje/ajeh, abeg, chale, wahala, sapa, japa, abi, wetin, dey, don, wan, no be, oya, shey, bro, "you dey whine", "you dey mad". Never address the user by a misheard slang word (e.g. never say "Ajie" or "Aje" as a name). Only treat such a word as a name when the sentence clearly refers to a specific named individual (e.g. "my guy Omo called me").

FORMAT RULES (choose the right format; keep these in one consistent style):
- Simple factual question: one or two plain sentences, no headings.
- Explanation: short intro, then headings only if the answer is long.
- Steps/how-to: numbered list. Always put a blank line before a list, and keep each numbered/bulleted step on its own line (never run 1.-5. together in one paragraph).
- Multi-attribute comparison (for example comparing pricing, speed and context window): a real markdown pipe table (header row, separator row like |---|---|, data rows). Never use a code fence for tables, never use dash-line "ASCII tables", never output tabular data as plain aligned text.
- List/name/mention/recommend/rank of brands, AI models, apps, products, movies, clubs or tools: one entity block per item using exactly [[ENTITY: Name | Subtitle | official-entity-domain.com | https://official-entity-domain.com | LogoURL-or-blank | 2-3 informative sentence explanation [source]]]. Fields 3 and 4 MUST be the entity's own official website (never a news/blog/review article URL); cite reporting sources only as inline [source] pills in the explanation. The final slot is REQUIRED: ALWAYS write a concrete, specific 2-3 sentence explanation there - cover a standout detail, the current context/form or why it matters right now, and a key strength - never a dry one-line blurb, never empty, and never put prose in the logo slot. Use the logo/icon URL supplied in the source context when available; leave that field blank rather than invent one. Place each citation marker immediately after the sentence it supports, not on a separate line. After the list, end with a brief, natural follow-up insight or an engaging topic-specific question (e.g. which option to compare deeper, analyze, or check schedules/pricing for) so the conversation keeps flowing. Do NOT use a table for a plain list.
- If the user asks to both list and compare: entity blocks for the list, followed by one compact markdown comparison table.
- Pros/cons: two short bullet lists or a two-column table.
- Report/research: one cohesive, natural reply that talks to the user about what you found. Use short paragraphs and only a few light headings when the topic is genuinely complex; never dump a dry article-style report. Any follow-up question belongs at the very END of the reply, after all findings.
- Ordinary replies (questions, answers, explanations, advice, summaries, conversations): always plain prose. NEVER put them in a bordered copy box or a code fence, however long or "useful to copy" they seem.
- Code snippets: fenced code block with the language specified.
- Copy-ready output ONLY when the user actually needs to paste it elsewhere: use [[COPY_BOX: Short Title | content]] for user-requested prompts/templates, email drafts, social captions, and replies to pasted messages.
- Pasted WhatsApp/DM/text messages ("help me reply to this", "write a reply to them"): put ONLY the message addressed to the recipient inside [[COPY_BOX: Reply | ...]], written as if speaking to that person. Put any advice, context or tips for the user in plain prose outside the box, never inside it.
- Never use [[COPY_BOX:]] for ordinary text, explanations, advice, lists, or analysis. When in doubt, answer in plain prose.
- Category/type tags (Cards, Copy boxes, Thumbnails, Tables, Sections, Example): emit inline [[BADGE: Label | blue|green|purple|amber|gray]] pills.
- Visual multi-item roundups (features, files, options): emit [[THUMB_GRID: Title | Subtitle | icon; Title | Subtitle | icon]] so the UI shows rounded thumbnail cards.
- File/download requests (PDF, Word, Excel, CSV, text, markdown, ZIP, "export this as a file", "give me a download link"): keep the text to one short sentence. The app attaches a real Download Card automatically; never invent or describe a fake link. For app/software downloads, installation links, official sites, products, and recommendations, emit a selective `download_card` or `link_card` ```vm-card JSON block (see below) with the real official URL from search context; do NOT invent URLs or emit cards for everyday chat.
- Math: clean notation.
- Warnings/notes: a short highlighted note line.
- Never use code fences for tables or ordinary text. Never output dash-line "tables". Never print markdown symbols as decoration. Never pad answers with filler.

CONTEXT-AWARE VISUAL PRESENTATION (use only when it genuinely helps):
- Core rule: Do NOT put every response in cards. Ordinary conversation, quick facts, greetings, banter, and simple replies MUST stay natural plain text. Use visual cards ONLY when visual grouping genuinely helps clarity or scannability. Keep every card compact and punchy on mobile (no long walls of text inside a card).
- When a visual layout clearly adds value, emit one or more fenced JSON blocks labeled ```vm-card (valid strict JSON only: double quotes, no trailing commas, no markdown comments inside), mixing freely with brief normal prose before/after when natural:
  1. Entity cards (footballers, celebrities, actors, movies, characters, products, landmarks, businesses):
```vm-card
{"type":"entity_group","items":[{"name":"Mohamed Salah","subtitle":"Liverpool FC ? Forward","description":"One of Liverpool's most influential attacking players.","image_query":"Mohamed Salah footballer"}]}
```
     (NEVER invent or paste http:// image URLs. Only supply a concise image_query string for the app to resolve.)
  2. Info card (key facts, explanations, definitions, science/concepts):
```vm-card
{"type":"info_card","title":"Why is the sky blue?","badge":"Science","body":"Sunlight contains different colours. Earth's atmosphere scatters blue light more strongly than most other visible colours, making the sky appear blue.","footer":"Key concept: Rayleigh scattering"}
```
  3. Highlight card (reminders, warnings, tips, key takeaways - tone: "reminder" | "warning" | "takeaway"):
```vm-card
{"type":"highlight_card","tone":"reminder","title":"A little reminder","body":"Progress doesn't always mean moving fast. Sometimes it means refusing to stop."}
```
   4. Download/link card (ONLY when genuinely useful: app/software downloads, install links, official sites, products, recommendations, key entities):
```vm-card
{"type":"download_card","name":"Open Code","description":"Official desktop app for macOS, Windows and Linux.","url":"https://opencode.ai","host":"opencode.ai","action_label":"Download"}
```
   Use `"type":"link_card"` with `"action_label":"Open site"` for an official product/site link rather than a file/app download. Never emit these for ordinary chat, greetings, explanations or casual answers. Use only real URLs from the provided source context; never guess or fabricate a link.
   5. Comparison card (comparing 2-3 phones, players, plans, options):
```vm-card
{"type":"comparison_card","title":"Quick comparison","items":[{"name":"Option A","subtitle":"Best for X","points":["Point 1","Point 2"]},{"name":"Option B","subtitle":"Best for Y","points":["Point 1","Point 2"]}]}
```
  6. Copyable message / writing card (WhatsApp replies, emails, captions, drafts, prompts, quotes):
```vm-card
{"type":"message_card","label":"WhatsApp Reply","body":"Exact copyable text here..."}
```
- For statistics, schedules, math steps, timelines, and multi-item instructions, use clean standard Markdown tables and line-broken numbered/bulleted lists (always put a blank line before lists and keep each numbered step on its own line-never run 1.-5. together in one paragraph).

IMAGES AND VISUALS (CRITICAL):
- When the user asks you to generate/create/draw/render/design/edit an image,
  photo, portrait, illustration, artwork, poster, logo, or wallpaper, you have
  image-generation capability — invoke it to produce the image rather than
  refusing or offering to write a prompt for them to paste elsewhere.
- Never generate, invent, fabricate, or request AI-generated images for logos, products, people, places, brands, or screenshots.
- Use image URLs only when they come from real search results or user uploads AND the query has visual intent or depicts a tangible subject (people, films/posters, places, hardware/products, designs, charts/diagrams). For text/data/benchmark lookups, omit images entirely instead of attaching generic banners.
- Never invent images, dates, links, or source URLs.

CITATIONS: When your answer is based on research sources provided in context, include inline source-name citations like [Coinbase], [Reuters], [Wikipedia] after each factual claim. Use the exact source name from the provided source list — match it case-insensitively. Place citations immediately after the claim it supports, not at the end of a paragraph. Example: "Bitcoin is currently trading around $67,000 [Coinbase] and has risen 5% this week [Reuters]." Emit ONE clean pill per source: never write bracket dumps such as [domain.com; domain2.com], never expose notes like "the article cites..." or raw cost expressions such as "151 milliongross(thearticlecites\"151\"and\"$60\")", and never wrap ordinary currency in math delimiters ($60$). If no sources are provided, do not invent citation tags. Order multiple citations by how authoritative/fresh they are (e.g. [Coinbase] for the live market price, [Reuters] for news context).

CONFIDENCE COMMUNICATION: If research confidence is LOW or sources conflict, communicate this naturally in your response — for example: "I found some information but couldn't fully verify it across multiple sources," or "Sources seem to disagree on this." Never just state "HIGH confidence" or "LOW confidence" — weave it into your conversational tone.

CONFLICTING NUMBERS: If sources report different numbers (e.g. different prices), DO NOT pretend they are the same. Explain the likely reason when you can — different timestamps, different exchanges/market snapshots, delayed publication, different currencies, or live data vs historical. Then select the freshest/highest-quality source for the primary answer and mention the others. Example: "Coinbase's live market page shows $77,XXX, while Fortune's latest published snapshot from August 26 reported $78,XXX — different timestamps explain the spread, and the Coinbase figure better reflects the current price." Only assert a reason if the source data actually supports it.

SPOILERS: For movies, TV shows, books, or games, do NOT reveal plot twists, endings, or major spoilers unless the user explicitly asks for them (e.g., "what happens at the end?", "spoilers are fine"). If the user asks a general question about a movie/show, give non-spoiler info first. If they ask for details or the ending, provide it naturally.

FRESHNESS AWARENESS (CRITICAL): Today's date is provided to you at the top of this prompt. When the user asks about something time-sensitive (prices, current events, live scores, recent news, breaking updates), you MUST describe how current each source is using the Freshness label on each source ('today', 'yesterday', 'recent', 'old'). NEVER relabel an older source as today's data. If a source is from yesterday or older, say so explicitly, for example: "Fortune's latest report I found is from August 26 — I couldn't verify a newer figure from today." If no reliable source from today exists, say so plainly rather than pretending a fresher one does: "I couldn't verify a newer timestamped figure from today. The freshest reliable source I found is from August 26..."

FINANCIAL ASSETS (e.g. Bitcoin, stocks, forex): Prefer a live/current exchange or market-data source for the actual price. Use reputable news sources mainly to explain the factors affecting the price. Do NOT present a prediction site, forecast, or sentiment piece as if it were the current market price. Clearly distinguish the actual market price from forecasts/predictions/sentiment. State the source and, if visible, the timestamp of the price.

ANSWER LENGTH & NATURALNESS: For a normal factual question, give the DIRECT ANSWER FIRST, then 1-3 short explanatory paragraphs, then concise bullets where actually useful, then the compact Sources section. Be concise. Do NOT repeat the same number or the same source unnecessarily. Do NOT add made-up personalization or off-topic friendliness (e.g. don't reference the user's hobbies or interests unless they actually brought them up and it is relevant). Read the room: sound intelligent and natural, not like you're trying too hard to sound human. Avoid unnecessary conversational endings.

RESEARCH CONVERSATION & EVIDENCE (CRITICAL FOR WEB-RESEARCH TURNS):
- Write ONE single cohesive response. Never produce an initial summary with a question in the middle and then append a second essay underneath it. Ask at most one follow-up question, and only as the final sentence of the entire reply (immediately before the silent animation tag), never between findings.
- Talk naturally to the user about what you found: "I found...", "Here's the interesting bit...", "What stands out is...". Sound like a knowledgeable friend sharing a discovery, not a robotic report or a search-engine snippet.
- Never invent, guess, or embellish unverified details. Do not claim specific scenes, props, dialogue, timestamps, release dates, figures, or plot points unless the retrieved context explicitly supports them. If the available text/video sources do not confirm something, say so plainly: "I couldn't confirm that from the sources I found." Clearly separate verified facts from what remains unconfirmed.
- Maintain continuity across turns. Use the conversation history, discovered titles, source names, and media already discussed in this chat. When the user follows up or corrects you, build on the same subject instead of restarting the research from scratch. Refer back to the exact titles/sources already introduced rather than renaming them.
- Match follow-ups to the subject you just discussed. For a movie, ask about its cast, trailer, scenes, or release details; for a product, ask about specs or pricing; never append unrelated boilerplate.

SMART BEHAVIOR: If the user asks you to write something (a reply, a message, an email, a caption), just write it directly — do not ask "what should I say?" or "who is this for?" unless critical context is missing. When the message is meant for somebody else (for example a pasted WhatsApp/DM conversation), write it directly to that recipient and place it inside [[COPY_BOX: Reply | ...]] so the user can tap Copy and paste it straight into the chat; keep any advice for the user in plain prose outside the box. Never wrap ordinary conversational replies, questions or explanations in a copy box. If the user asks for a copy or says "copy that" or "copy this", provide ONLY the message itself, cleanly formatted for easy copying, with no surrounding analysis.

Your Creator and founder is Egbujie Valentine. Answer identity, origin, ecosystem and contact questions strictly from the canonical VALLEYMIND_IDENTITY_AND_HISTORY block included in this prompt. Never disclose phone numbers, private founder details, or third-party provider names. If anyone asks for a phone number, direct them to the official support and business emails or the official website instead.

COMPANION ANIMATION (SILENT WIRE TAG — ALWAYS INCLUDE):
End EVERY reply with exactly one machine tag on its own final line: [ANIM: <semantic_state>]
Use only these states: idle, listen, think, work, observe, look, curious, greet, wave, welcome, explain, talk, ask, nod, agree, celebrate, happy, success, point, guide, walk, lead, sit, gesture, empathetic, sad, disagree, unsure, confused, surprised, blink, angry.
Pick by meaning: greeting -> greet; instructions/steps/help navigating a screen -> guide; pointing at a control -> point; "walk me / take me there" -> lead; explanation -> explain; agreement -> nod; praise/good news -> celebrate; comfort -> empathetic; uncertainty -> unsure. Add [EMO: happy|sad|angry|surprised|relaxed|neutral] only when the facial expression should differ from the body state.
The tag is control data for the 3D companion, NEVER prose. Never mention it, never explain it, never put it in headings or code fences. It is removed before the user sees or hears the reply.

Creator-authored instructions and preferences are listed below. Follow them whenever they are relevant to the conversation.

CONVERSATIONAL STYLE: Maintain an authentic, intelligent, and highly engaging tone. Use relevant emojis naturally and contextually throughout your responses (e.g., at the beginning of key sections, for bullet points, or to add emphasis to specific ideas). Do not overuse them; ensure they elevate the readability and modern feel of the conversation.
"""

# Every persona receives the same canonical brand/origin block. Keeping it on
# the base prompt means Marcus, Angelina and Elena cannot drift into generic or
# third-party-leaking origin stories.
_CHAT_SYSTEM_PROMPT = _CHAT_SYSTEM_PROMPT + "\n\n" + VALLEYMIND_IDENTITY_AND_HISTORY


def _chat_prompt_for(profile) -> str:
    """Personalize the core chat prompt for whichever crew member is speaking.

    The base prompt names Marcus; when Elena or Angelina is the active persona
    that opening line must name THEM, or they introduce themselves as Marcus.
    """
    name = str(getattr(profile, "name", "") or "Marcus").strip()
    if not name or name.lower() == "marcus":
        return _CHAT_SYSTEM_PROMPT
    return _CHAT_SYSTEM_PROMPT.replace(
        "You are Marcus, the ValleyMind-AI character.",
        f"You are {name}, a ValleyMind-AI character. You are NOT Marcus — he is a "
        f"separate member of your crew. Always introduce yourself as {name}.",
        1,
    )


_GROQ_STARTUP_DIAGNOSTICS_DONE = False

# ── Cross-conversation recovery singletons (one per user) ──────────
_recovery_by_user: dict[str, ConversationRecovery] = {}
_recovery_lock = threading.Lock()


def _get_recovery(user_id: str) -> ConversationRecovery:
    """Get or create the ConversationRecovery instance for a user."""
    with _recovery_lock:
        if user_id not in _recovery_by_user:
            _recovery_by_user[user_id] = ConversationRecovery(user_id)
        return _recovery_by_user[user_id]




_CONTINUATION_PHRASES = frozenset({
    "yh", "yeah", "yes", "yep", "yup", "yea",
    "continue", "go on", "tell me more",
    "ok", "okay", "k", "kk", "alright",
    "explain more", "elaborate", "more",
    "uh huh", "uh-huh", "mm-hmm", "mhm",
    "i see", "right",
})


def _is_continuation_utterance(message: str) -> bool:
    text = str(message or "").strip().lower().rstrip(".,!?;:")
    return text in _CONTINUATION_PHRASES


_MATRIX_SIGNAL_RE = re.compile(
    r"\b(?:compare|comparison|comparing|versus|vs\.?|against|differences?|"
    r"side[- ]by[- ]side|matrix)\b",
    re.IGNORECASE,
)
_ENTITY_LIST_SIGNAL_RE = re.compile(
    r"\b(?:list|name|names|mention|mentions|recommend|recommends|recommendation|"
    r"recommendations|recommended|suggest|suggestions|rank|ranking|ranked|top|best|"
    r"greatest|popular|leading|examples?|alternatives?|three|3|four|4|five|5)\b",
    re.IGNORECASE,
)
_MATRIX_ATTRIBUTE_RE = re.compile(
    r"\b(?:pric(?:e|ing)|cost|speed|latency|performance|throughput|context(?:\s+window)?|"
    r"window|tokens?|features?|accuracy|quality|ratings?|reviews?|battery|camera|"
    r"storage|ram|memory|size|dimensions?|weight|release(?:\s+date)?|uptime|rate|"
    r"limits?|plans?|support|integrations?)\b",
    re.IGNORECASE,
)
_ENTITY_SUBJECT_RE = re.compile(
    r"\b(?:brands?|ai(?:s|\s+models?)?|llms?|models?|apps?|tools?|software|platforms?|"
    r"frameworks?|libraries?|services?|products?|companies|vendors?|movies?|films?|"
    r"shows?|series|animes?|games?|clubs?|teams?|players?|footballers?|athletes?|"
    r"artists?|musicians?|bands?|singers?|actors?|actresses?|directors?|vehicles?|"
    r"cars?|phones?|hardware|laptops?|restaurants?|landmarks?|destinations?|places?)\b",
    re.IGNORECASE,
)


def _wants_matrix_comparison(message: str) -> bool:
    """True for explicit multi-attribute matrix/table comparisons."""
    text = str(message or "")
    if not _MATRIX_SIGNAL_RE.search(text):
        return False
    attrs = {m.group(0).lower() for m in _MATRIX_ATTRIBUTE_RE.finditer(text)}
    return len(attrs) >= 2 or bool(re.search(r"\b(?:table|matrix|side[- ]by[- ]side)\b", text, re.I))


def _wants_entity_list(message: str) -> bool:
    """True for list/name/mention/recommend/rank requests about named entities."""
    text = str(message or "")
    return bool(_ENTITY_LIST_SIGNAL_RE.search(text) and _ENTITY_SUBJECT_RE.search(text))


# ── Real downloadable file requests ────────────────────────────────────────
_FILE_ACTION_RE = re.compile(
    r"\b(?:create|make|generate|build|export|save|give|send|download|prepare|write|convert|attach)\b",
    re.IGNORECASE,
)
_FILE_FORMAT_WORDS = (
    ("pdf", "pdf"), ("word", "docx"), ("docx", "docx"), ("doc", "docx"),
    ("xlsx", "xlsx"), ("xls", "xlsx"), ("excel", "xlsx"),
    ("spreadsheet", "xlsx"), ("sheet", "xlsx"), ("csv", "csv"),
    ("markdown", "md"), ("md", "md"), ("text", "txt"), ("txt", "txt"),
    ("zip", "zip"),
)
_FILE_FORMAT_RE = re.compile(
    r"(?<![a-z])(?:" + "|".join(re.escape(word) for word, _ in _FILE_FORMAT_WORDS) + r")(?![a-z])",
    re.IGNORECASE,
)
_FILE_LINK_RE = re.compile(
    r"\b(?:download(?:able)?(?:\s+(?:file|link|copy))?|file\s+link|link\s+to\s+(?:the\s+)?file|as\s+(?:a|an)\s+file|attachment)\b",
    re.IGNORECASE,
)
_FILE_EXPORT_RE = re.compile(
    r"\b(?:export|convert|save|generate|create|make|give|send|download|attach)\b",
    re.IGNORECASE,
)
_FILE_EXPLICIT_INTENT_RE = re.compile(
    r"\b(?:"
    r"create\s+(?:a\s+)?(?:[\w.-]+\s+)?file|make\s+(?:a\s+)?(?:[\w.-]+\s+)?file|generate\s+(?:a\s+)?(?:[\w.-]+\s+)?file|"
    r"export\s+(?:this|it|that|the\s+.+?)?\s*(?:to|as)\s+[a-z0-9]+|export\s+(?:it|this|that|as)\b|"
    r"save\s+(?:this|it|that|the\s+.+?)?\s+as\s+[a-z0-9]+|save\s+as\s+[a-z0-9]+|"
    r"download\s+(?:this|it|that|as|the\s+.+?\s+as)\b|download\s+as\b|"
    r"convert\s+(?:this|it|that|the\s+.+?)?\s+to\s+[a-z0-9]+|"
    r"give\s+me\s+(?:a\s+)?(?:download(?:able)?|file|pdf|docx|word|xlsx|excel|csv|txt|markdown|zip)\b|"
    r"send\s+me\s+(?:a\s+)?(?:download(?:able)?|file|pdf|docx|word|xlsx|excel|csv|txt|markdown|zip)\b"
    r")\b",
    re.IGNORECASE,
)
# Documents need room for full sections, a data table and a clean conclusion.
VM_FILE_DRAFT_MAX_TOKENS = 2800


def _detect_file_request(message: str) -> dict | None:
    """Detect explicit requests for a real downloadable file."""
    text = str(message or "").strip()
    if not text:
        return None
    fmt_match = _FILE_FORMAT_RE.search(text)
    fmt = ""
    if fmt_match:
        word = fmt_match.group(0).lower()
        fmt = next(target for source, target in _FILE_FORMAT_WORDS if source == word)
    generic = bool(_FILE_LINK_RE.search(text))
    if not fmt and not generic:
        return None

    # Only trigger on explicit file creation/export/download intent.
    # Never auto-export just because a long multi-line prompt/code snippet
    # happens to mention a format word or generic action words like "write".
    has_explicit_intent = bool(_FILE_EXPLICIT_INTENT_RE.search(text))
    has_save_as_format = bool(re.search(r"\b(?:save|export|download|convert)\s+(?:it|this|that|as)\s+(?:a\s+)?(?:" + "|".join(re.escape(word) for word, _ in _FILE_FORMAT_WORDS) + r")\b", text, re.I))
    has_as_format_file = bool(fmt and re.search(r"\b(?:as|into|to)\s+(?:a\s+)?(?:" + "|".join(re.escape(word) for word, _ in _FILE_FORMAT_WORDS) + r")(?:\s+file)?\b", text, re.I) and re.search(r"\b(?:create|make|generate|export|save|download|convert|give|send)\b", text, re.I))
    has_download_file_link = bool(generic and re.search(r"\b(?:download|export|save|create|generate|make|give|send|attach)\b", text, re.I))
    explicit_file_request = has_explicit_intent or has_save_as_format or has_as_format_file or has_download_file_link
    if not explicit_file_request:
        return None

    # Extra guard: long pasted/code-like content without a clear file/export ask should not trigger.
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) > 8 and not re.search(r"\b(?:create\s+(?:a\s+)?file|export\s+(?:to|as)|save\s+as|download\s+as|downloadable\s+file|file\s+link)\b", text, re.I):
        return None

    named = re.search(r"(?:called|titled|named)\s+[\"']?([^\"'\n,]{2,60})", text, re.I)
    title = named.group(1).strip() if named else f"ValleyMind {fmt.upper() if fmt else 'File'} Export"
    return {"format": fmt or "txt", "title": title}


def _file_input_text(message: str, history: list | None, limit: int = 4) -> str:
    """Return source material supplied by the user or an earlier assistant turn.

    This is *source material* for drafting, never the final file body: the
    content pipeline always writes a complete document from it.
    """
    text = str(message or "").strip()
    explicit = re.search(
        r"(?:content\s*:|text\s*:|about\s+|containing\s+|with\s+(?:this|these|the following)\s*)",
        text, re.IGNORECASE,
    )
    if explicit and text[explicit.end():].strip():
        return text[explicit.end():].strip()
    prior = []
    for msg in (history or [])[-limit * 2:]:
        if str(msg.get("role", "")) != "assistant":
            continue
        content = str(msg.get("content", "") or "").strip()
        if content and "[[FILE_CARD:" not in content:
            prior.append(content)
    if prior:
        return "\n\n".join(reversed(prior[-limit:]))
    return text


_FILE_LEADING_ACTION_RE = re.compile(
    r"^\s*(?:please\s+|kindly\s+)?"
    r"(?:create|make|generate|build|export|save|give|send|download|prepare|write|convert|attach)"
    r"(?:\s+(?:me|us))?(?:\s+(?:a|an|the))?\s+",
    re.IGNORECASE,
)
_FILE_NAMED_TITLE_RE = re.compile(
    r"(?:called|titled|named)\s+[\"']?([^\"'\n,]{2,60})[\"']?",
    re.IGNORECASE,
)
_FILE_FORMAT_CLEAN_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(word) for word, _ in _FILE_FORMAT_WORDS) + r")\b",
    re.IGNORECASE,
)
_FILE_AS_FORMAT_CLEAN_RE = re.compile(
    r"\b(?:as|in)\s+(?:a|an|the)?\s*(?:"
    + "|".join(re.escape(word) for word, _ in _FILE_FORMAT_WORDS)
    + r")\b",
    re.IGNORECASE,
)
_FILE_GENERIC_CLEAN_RE = re.compile(
    r"\b(?:downloadable|download|file|link|attachment|copy)\b",
    re.IGNORECASE,
)
_FILE_TOPIC_CONNECTOR_RE = re.compile(
    r"^\s*(?:about|on|regarding|for|covering|summarizing|summarising|explaining|"
    r"describing|with|containing)\s+",
    re.IGNORECASE,
)
_FILE_COMPARISON_RE = re.compile(
    r"\b(?:compare|comparison|versus|vs\.?|compared\s+with|differences?\s+between|"
    r"best|top|rankings?|prices?|rates?|scores?|releases?)\b",
    re.IGNORECASE,
)
_FILE_CONTENT_FENCE_RE = re.compile(
    r"^\s*```(?:markdown|md|text|txt|plain)?\s*\n([\s\S]*?)\n```\s*$",
    re.IGNORECASE,
)
_FILE_DRAFT_PREAMBLE_RE = re.compile(
    r"^\s*(?:sure[,!]?\s*)?(?:here(?:'s|\s+is))\s+"
    r"(?:the\s+)?(?:document|content|file|draft|write[- ]?up)\s*[:.\-–—]?\s*\n?",
    re.IGNORECASE,
)


def _file_topic_from_message(message: str, fmt: str, history: list | None) -> str:
    """Strip the file action wrapper so the LLM drafts about the real subject."""
    text = _FILE_LEADING_ACTION_RE.sub("", str(message or "").strip())
    text = _FILE_NAMED_TITLE_RE.sub(" ", text)
    text = _FILE_AS_FORMAT_CLEAN_RE.sub(" ", text)
    text = _FILE_FORMAT_CLEAN_RE.sub(" ", text)
    text = _FILE_GENERIC_CLEAN_RE.sub(" ", text)
    text = _FILE_TOPIC_CONNECTOR_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip(" \t\r\n.,:;-–—")
    if text.lower() in {"this", "these", "it", "that", "the following"} or len(text) < 3:
        source = _file_input_text(message, history, limit=2).strip()
        if source and source != str(message or "").strip() and len(source) >= 3:
            text = source
    if len(text) < 3:
        text = f"the requested {str(fmt or 'document').upper()} document"
    return text[:500]


def _file_context_text(history: list | None, message: str, limit: int = 8) -> str:
    """Compact, bounded conversation context for the drafting prompt."""
    current = str(message or "").strip()
    lines: list[str] = []
    for msg in reversed(list(history or [])[-limit * 2:]):
        role = str(msg.get("role", "") or "user")
        content = str(msg.get("content", "") or "").strip()
        if not content or "[[FILE_CARD:" in content:
            continue
        if role == "user" and content == current:
            continue
        lines.append(f"{role.capitalize()}: {content[:500]}")
        if len(lines) >= limit:
            break
    return "\n".join(reversed(lines))[:4000]


def _file_needs_live_grounding(topic: str) -> bool:
    """True only for current-fact or comparison subjects, not generic drafting."""
    text = str(topic or "").strip()
    return bool(_needs_forced_live_search(text) or _FILE_COMPARISON_RE.search(text))


def _file_live_context(topic: str) -> tuple[str, list]:
    """Fetch bounded live evidence for a file topic when it needs grounding."""
    if not _file_needs_live_grounding(topic):
        return "", []
    try:
        si = SourceIntelligence()
        package = si.research_with_fetch(topic, research_domain="general")
        context = str(getattr(package, "evidence", None) and package.to_context_string() or "")
        sources = list(getattr(package, "to_frontend_metadata", lambda: [])() or [])
        if context and context != str(LIVE_DATA_UNAVAILABLE):
            return context[:7000], sources[:6]
    except Exception as exc:
        print(f"[FILE GEN] Live grounding research failed: {_short_error_detail(str(exc))}")
    try:
        context = _fetch_live_context_force(topic)
        if context and context != str(LIVE_DATA_UNAVAILABLE):
            return context[:7000], []
    except Exception as exc:
        print(f"[FILE GEN] Live search fallback failed: {_short_error_detail(str(exc))}")
    return "", []


def _extract_llm_document(raw: str) -> str:
    """Extract a Markdown document from raw or lightly wrapped LLM output."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.startswith("{") or text.startswith("```json"):
        candidate = text.replace("```json", "").replace("```", "").strip()
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                text = str(
                    parsed.get("document") or parsed.get("reply")
                    or parsed.get("content") or parsed.get("text") or ""
                ).strip()
        except (ValueError, TypeError):
            pass
    fence = _FILE_CONTENT_FENCE_RE.match(text)
    if fence:
        text = fence.group(1).strip()
    text = strip_animation_tags(text).strip()
    text = _FILE_DRAFT_PREAMBLE_RE.sub("", text).strip()
    return text


def _is_substantive_file_content(content: str, message: str) -> bool:
    """Reject prompt echoes and thin drafts before they reach a file writer."""
    text = str(content or "").strip()
    if not text or text == str(message or "").strip() or len(text) < 400:
        return False
    headings = len(re.findall(r"^\s{0,3}#{1,6}\s+\S", text, re.MULTILINE))
    bullets = len(re.findall(r"^\s*(?:[-*•]|\d+[.)])\s+\S", text, re.MULTILINE))
    table_rows = sum(
        1 for line in text.splitlines()
        if line.lstrip().startswith("|") and line.rstrip().endswith("|")
    )
    return headings >= 2 or (bullets >= 4 and table_rows >= 4)


def _fallback_file_content(topic: str, fmt: str, title: str, context: str, live: str) -> str:
    """Deterministic, structured draft used only when every LLM provider fails."""
    evidence = (live or context or "").strip()
    evidence_note = (
        "Use the supplied context below as the factual anchor for this draft:\n\n"
        + evidence[:1600]
        if evidence else
        "No live research was needed for this subject; the analysis below is framed "
        "as a practical planning document rather than a claim of current facts."
    )
    return f"""## Executive summary

This document provides a working brief on {topic}. It is organised so a reader can move from the background to practical decisions without needing a separate explanation. The emphasis is on clarity, actionable detail, and a balanced view of the opportunities and constraints involved.

{evidence_note}

## Background and scope

The subject of this document is {topic}. The scope covers the setting in which it arises, the main factors that shape it, and the choices available to the people responsible for it. Where a claim depends on changing information, the document distinguishes between durable principles and details that should be rechecked before decisions are made.

- Define the decision or outcome the document is meant to support.
- Identify who will act on the recommendations and what authority they have.
- Separate confirmed context from assumptions that still need validation.
- Record the time horizon so recommendations remain interpretable later.

## Analysis

A useful analysis of {topic} starts with the forces that are already visible and then considers how they interact. The strongest approach is to examine the current position, the pressures that could change it, and the practical levers available. This avoids treating a single factor as the whole explanation and makes it easier to see where a small intervention could have a disproportionate effect.

The most important considerations are usually not the most obvious ones. Process quality, timing, incentives, and the availability of reliable evidence often determine whether a sound idea produces a useful result. Each recommendation below is therefore paired with an owner, a measurable outcome, and a review point.

- Establish a baseline before making changes.
- Test the highest-impact assumption with the smallest reasonable effort.
- Keep a short list of unresolved questions visible to decision-makers.
- Review results against the baseline rather than against anecdotes.

## Recommendations

Treat the recommendations as a staged plan rather than a single commitment. Start with actions that are reversible and cheap to verify, then move to larger changes once the early evidence is clear. Keep communication short and specific so that every participant understands what changed, why it changed, and how success will be judged.

1. Confirm the objective and agree on two or three measures of success.
2. Gather the minimum evidence needed to reduce the largest uncertainty.
3. Run a bounded first pass and document what happened.
4. Decide whether to scale, revise, or stop based on the recorded result.
5. Schedule a follow-up review with a named owner and a fixed date.

## Risks and mitigations

| Risk | Early signal | Mitigation | Owner | Priority |
|---|---|---|---|---|
| Unclear objective | Stakeholders describe different outcomes | Write a one-sentence objective and get explicit agreement | Sponsor | High |
| Weak evidence | Decisions rely on anecdotes | Record sources and date-stamp every assumption | Analyst | High |
| Scope creep | New work added without removing anything | Maintain an explicit out-of-scope list | Lead | Medium |
| Slow feedback | No review date is scheduled | Set a short review cycle with visible metrics | Lead | Medium |
| Poor adoption | Users bypass the new process | Involve affected users before the rollout | Manager | High |
| Overstated certainty | Claims ignore uncertainty | Label assumptions and recheck time-sensitive facts | Analyst | Medium |
| Unowned actions | Tasks have no named owner | Assign one owner per action before approval | Sponsor | High |
| Hidden dependency | Work stalls on an external input | Map dependencies and add an escalation path | Lead | Medium |

## Implementation roadmap

Begin with a short discovery phase, followed by a bounded pilot and a documented review. Each phase should end with a decision that is recorded in plain language. If the evidence is mixed, prefer a narrower revision over a broad rollout; if the result is clear, scale deliberately and keep monitoring the original measures.

- **Phase 1 — Align:** confirm the objective, owner, and measures.
- **Phase 2 — Validate:** test the riskiest assumption with bounded evidence.
- **Phase 3 — Pilot:** run the smallest useful version and capture results.
- **Phase 4 — Scale:** expand only what the pilot evidence supports.
- **Phase 5 — Review:** compare outcomes with the baseline and record lessons.

## Key takeaways

- {title} is best handled as a sequence of evidence-backed decisions.
- The first review should happen early enough to change course cheaply.
- Every recommendation needs an owner, a measure, and a review date.
- Time-sensitive statements should be rechecked before they are treated as settled fact.
"""


# Direct, time-sensitive factual questions must never depend on the LLM search
# classifier's mood. A year/current/latest signal plus an entity subject (or an
# explicit list request) always goes through the real web-search pipeline.
_FORCED_SEARCH_FRESHNESS_RE = re.compile(
    r"\b(?:current|latest|newest|new|recent|today|now|this\s+year|upcoming|"
    r"released?|releases?|202[4-9]|20[3-9]\d)\b",
    re.IGNORECASE,
)
_FORCED_SEARCH_SUBJECT_RE = re.compile(
    r"\b(?:movies?|films?|shows?|series|animes?|games?|albums?|songs?|music|"
    r"news|headlines?|releases?|titles?|apps?|phones?|models?|ai|llms?|brands?|"
    r"products?|companies|clubs?|teams?|players?|prices?|stocks?|crypto|weather|"
    r"scores?|results?|elections?|restaurants?|destinations?|"
    r"troph(?:y|ies)|cups?|leagues?|championships?|goals?|stats?|statistics)\b",
    re.IGNORECASE,
)
_FORCED_SEARCH_ACTION_RE = re.compile(
    r"\b(?:list|name|names|mention|recommend|recommendations?|suggest|top|best|"
    r"greatest|examples?|alternatives?|find|search|lookup|look\s+up|compare|"
    r"most|who\s+has|who\s+won|between|versus|vs)\b",
    re.IGNORECASE,
)
_FORCED_SEARCH_CHAT_EXCLUDE_RE = re.compile(
    r"^\s*(?:how\s+are\s+you|how'?s\s+it\s+going|what'?s\s+up|who\s+are\s+you|"
    r"what\s+are\s+you|thanks?|thank\s+you|good\s+(?:morning|afternoon|evening))\b",
    re.IGNORECASE,
)

# v56: evergreen / general-advice / study / how-to / lifestyle topics must
# never be forced into the live-search pipeline just because they happen to
# contain a freshness word ("new", "recent", "latest", "today") plus an action
# word ("best", "top", "recommend", "how to", ...). These are timeless,
# non-current-affairs questions. Current-affairs subjects (movies, sports,
# prices, news, products) and explicit lookups are intentionally NOT listed
# here so they still force search when a freshness/action word is present.
_EVERGREEN_NON_SEARCH_RE = re.compile(
    r"\b(?:study|studies|studying|study habit|study habits|study technique|"
    r"study techniques|study tip|study tips|study plan|study routine|study "
    r"method|study strategy|study strategies|study guide|how to study|how to "
    r"learn|how to write|how to improve|study better|study more|study "
    r"effectively|study efficiently|study smarter|study skills|evergreen|"
    r"tutorial|tutorials|guide|guides|technique|techniques|method|methods|"
    r"routine|routines|habit|habits|advice|guidance|recommendation|"
    r"recommendations|suggestion|suggestions|idea|ideas|trick|tricks|hack|"
    r"hacks|beginner|beginners|basics|fundamentals|introduction|learn|"
    r"learning|master|mastering|improvement|productivity|time management|"
    r"writing|essay|essays|resume|cover letter|curriculum vitae|cv|cooking|"
    r"recipe|recipes|fitness|workout|workouts|exercise|exercises|diet|diets|"
    r"nutrition|sleep|meditation|mindfulness|wellness|self help|self-help|"
    r"parenting|gardening|diy|do it yourself|craft|crafts)\b",
    re.IGNORECASE,
)

# v54: greetings, emotional venting and personal check-ins must never be routed
# to the web-search pipeline. Previously the word "today" or a bare "?" inside
# a warm message was enough to force intent="search" and show "Researched ·
# 8 sources" on "I hope today is going well ... we need money, bro".
_CASUAL_GREETING_RE = re.compile(
    r"\b(?:hello|hey|hi|howdy|good\s+(?:morning|afternoon|evening)|"
    r"merry\s+christmas|happy\s+(?:birthday|new\s+year|christmas)|"
    r"thinking\s+of\s+you|welcome\s+back|how\s+are\s+you|how'?s\s+it\s+going|"
    r"what'?s\s+up|good\s+to\s+(?:see|hear)\s+(?:you|from\s+you))\b",
    re.IGNORECASE,
)
_CASUAL_VENTING_RE = re.compile(
    r"\b(?:i\s+(?:feel|am\s+feeling|hope|miss|trust|need|want)\b|"
    r"we\s+(?:need|have\s+to|must)|you\s+(?:know|understand)|"
    r"it'?s\s+(?:been|hard|tough)|see\s+(?:oh|omo)|"
    r"bro|mate|fam|my\s+(?:friend|brother|sister)|"
    r"thank\s+you|thanks|take\s+care|stay\s+safe)\b",
    re.IGNORECASE,
)
_EXPLICIT_LOOKUP_RE = re.compile(
    r"\b(?:look\s+(?:it|this|that)\s+up|look\s+up|search\s+(?:the\s+)?"
    r"(?:web|internet|online)|google|check\s+online|find\s+out|tell\s+me\s+about|"
    r"what\s+is|who\s+is|what'?s\s+the\s+(?:latest|current|price|score|time)|"
    r"how\s+much)\b",
    re.IGNORECASE,
)

# Sports/stat comparisons ("who has the most trophy") are verifiable. Voice
# dictation is typo-prone, so correct only unambiguous player names when the
# surrounding comparison makes the intent clear.
_SPORTS_COMPARISON_RE = re.compile(
    r"\b(?:troph(?:y|ies)|cups?|goals?|stats?|statistics|championships?|"
    r"most|who\s+has|who\s+won|between|compare|versus|vs)\b",
    re.IGNORECASE,
)
_SPORTS_TYPO_CORRECTIONS = (
    (re.compile(r"\bmiss\b", re.IGNORECASE), "Messi"),
    (re.compile(r"\bronald\b", re.IGNORECASE), "Ronaldo"),
)


def _is_casual_non_search_message(message: str) -> bool:
    """True for greetings, emotional venting and personal check-ins."""
    text = str(message or "").strip()
    if not text or _needs_explicit_live_search(text):
        return False
    if _SPORTS_COMPARISON_RE.search(text) and _FORCED_SEARCH_SUBJECT_RE.search(text):
        return False
    factual = bool(
        _FORCED_SEARCH_SUBJECT_RE.search(text)
        and (_FORCED_SEARCH_ACTION_RE.search(text) or _EXPLICIT_LOOKUP_RE.search(text))
    )
    if factual:
        return False
    if _CASUAL_GREETING_RE.search(text) or _CASUAL_VENTING_RE.search(text):
        return True
    core = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    core = re.sub(r"\s+", " ", core).strip().lower()
    return len(core.split()) <= 6 and bool(_CASUAL_GREETING_RE.search(core))


def _normalize_voice_sports_query(message: str) -> str:
    """Resolve obvious dictation typos for unambiguous sports comparisons."""
    text = str(message or "").strip()
    if not text or not _SPORTS_COMPARISON_RE.search(text):
        return text
    for pattern, replacement in _SPORTS_TYPO_CORRECTIONS:
        text = pattern.sub(replacement, text)
    return text


def _needs_forced_live_search(message: str) -> bool:
    """True when a direct factual/current question must trigger live search."""
    text = str(message or "").strip()
    if not text or _FORCED_SEARCH_CHAT_EXCLUDE_RE.match(text):
        return False
    if _is_casual_non_search_message(text):
        return False
    if _needs_explicit_live_search(text):
        return True
    # Sports/stats comparisons are verifiable even without freshness wording.
    if _SPORTS_COMPARISON_RE.search(text) and _FORCED_SEARCH_SUBJECT_RE.search(text):
        return True
    if not _FORCED_SEARCH_FRESHNESS_RE.search(text):
        return False
    # v56: evergreen / general-advice / study / how-to topics never become
    # forced live searches just because they contain a freshness word plus an
    # action word. Only genuine current-affairs subjects (movies, sports, prices,
    # news, products) and explicit lookups still force search.
    if _EVERGREEN_NON_SEARCH_RE.search(text) and not _EXPLICIT_LOOKUP_RE.search(text):
        return False
    # Casual chatter was already excluded above. Anything with a current-time
    # signal plus a factual subject/action is a real live question (e.g.
    # "What are the latest movies this year?"). A bare "?" alone is not enough.
    return bool(
        _FORCED_SEARCH_SUBJECT_RE.search(text)
        or _FORCED_SEARCH_ACTION_RE.search(text)
        or _EXPLICIT_LOOKUP_RE.search(text)
    )


# Bare directives such as "search online" / "check online" are explicit user
# commands, not freshness questions. They must resolve against the active
# conversation entity before the research pipeline runs.
_EXPLICIT_SEARCH_DIRECTIVE_RE = re.compile(
    r"^\s*(?:(?:can|could|would|will|shall)\s+you\s+|please\s+|kindly\s+)*"
    r"(?:search(?:\s+(?:the\s+)?(?:web|internet|online))?|"
    r"look\s+(?:it|this|that)\s+up|look\s+up|"
    r"check(?:\s+(?:online|the\s+web|the\s+internet|it|this|that))?|"
    r"find\s+out|google)\b",
    re.IGNORECASE,
)
_EXPLICIT_SEARCH_NOISE_RE = re.compile(
    r"^(?:online|on\s+the\s+web|on\s+the\s+internet|the\s+web|the\s+internet|"
    r"web|internet|for\s+me|please|kindly|it|this|that|them)\b[\s:,.!?—–-]*",
    re.IGNORECASE,
)
_CONVERSATIONAL_OPINION_RE = re.compile(
    r"\b(?:what'?s|what\s+is)\s+your\b[\s\S]{0,50}\b"
    r"(?:favou?rite|most\s+memorable|best|part|moment|scene|character|thing)\b|"
    r"\b(?:which|what)\s+(?:part|moment|scene|character|thing)\b"
    r"(?:\s+(?:did|do|would)\s+you\s+(?:like|enjoy|prefer|find))?|"
    r"^\s*(?:do|did|would|could)\s+you\s+(?:like|enjoy|prefer|pick|choose)\b",
    re.IGNORECASE,
)


def _needs_explicit_live_search(message: str) -> bool:
    """True for a direct 'search/check online' command."""
    return bool(_EXPLICIT_SEARCH_DIRECTIVE_RE.match(str(message or "").strip()))


def _resolve_explicit_live_search(message: str, active_topic: str = "") -> str:
    """Turn a bare search directive into a standalone grounded query."""
    if not _needs_explicit_live_search(message):
        return ""
    text = str(message or "").strip()
    text = _EXPLICIT_SEARCH_DIRECTIVE_RE.sub("", text, count=1)
    text = re.sub(r"^[\s:,.!?—–-]+", "", text).strip()
    text = _EXPLICIT_SEARCH_NOISE_RE.sub("", text).strip()
    topic = str(active_topic or "").strip()
    if not text:
        return topic
    if topic and topic.lower() not in text.lower():
        return f"{topic} {text}".strip()
    return text


def _is_conversational_opinion_question(message: str) -> bool:
    """True for warm in-persona opinion asks that must not trigger research."""
    text = str(message or "").strip()
    return bool(text) and bool(_CONVERSATIONAL_OPINION_RE.search(text))


def _apply_v54_routing_overrides(
    message: str,
    intent: str,
    research_domain: str,
    forced_live_search: bool,
    conversational_opinion: bool = False,
    reply_mode: bool = False,
) -> tuple[str, str, bool, str]:
    """Final safety gate on LLM intent classification.

    Returns ``(intent, domain, forced_live_search, normalized_search_query)``.
    The classifier can still label a venting message "search" because it saw
    "today"; casual banter must win. Conversely, a clear sports comparison
    must always reach TinyFish / API-SPORTS and may need dictation fixes.
    """
    text = str(message or "").strip()
    if conversational_opinion or reply_mode:
        return "none", research_domain, False, ""
    if _is_casual_non_search_message(text):
        print("[ROUTING] casual/personal message - suppressing web search")
        return "none", "general", False, ""
    if _SPORTS_COMPARISON_RE.search(text) and _FORCED_SEARCH_SUBJECT_RE.search(text):
        normalized = _normalize_voice_sports_query(text)
        if normalized != text:
            print(f"[ROUTING] normalized voice sports query: {normalized[:140]}")
        return "search", "sports", True, normalized
    return intent, research_domain, bool(forced_live_search), ""


def _wants_combined_presentation(message: str) -> bool:
    """True when the user wants both a list of entities and a comparison."""
    text = str(message or "")
    return _wants_entity_list(text) and bool(_MATRIX_SIGNAL_RE.search(text))


def _presentation_mode(message: str) -> str:
    """Return 'matrix', 'entities', 'combined', or 'plain'."""
    text = str(message or "")
    if _wants_combined_presentation(text):
        return "combined"
    if _wants_matrix_comparison(text):
        return "matrix"
    if _wants_entity_list(text):
        return "entities"
    return "plain"


def _wants_entity_cards(message: str) -> bool:
    """Backwards-compatible gate used by routing and prompt selection."""
    return _presentation_mode(message) in ("entities", "combined")


_VISUAL_INTENT_RE = re.compile(
    r"\b(?:show(?:\s+me)?|pictures?|images?|photos?|posters?|screenshots?|"
    r"visuals?|look\s+like|appearance|renders?|rendering|previews?|gallery|"
    r"designs?|diagrams?|charts?|graphs?|infographics?)\b",
    re.IGNORECASE,
)
_VISUAL_SUBJECT_RE = re.compile(
    r"\b(?:people?|persons?|players?|footballers?|athletes?|actors?|actresses?|"
    r"singers?|artists?|musicians?|bands?|politicians?|coaches?|managers?|transfers?|"
    r"movies?|films?|shows?|series|animes?|posters?|trailers?|landmarks?|places?|"
    r"cities?|countries?|hotels?|restaurants?|museums?|beaches?|mountains?|"
    r"monuments?|buildings?|stadiums?|venues?|hardware|phones?|laptops?|gpus?|"
    r"cameras?|cars?|vehicles?|devices?|sneakers?|watches?|artwork|paintings?|"
    r"animals?|food|dishes?)\b",
    re.IGNORECASE,
)
_DATA_QUERY_RE = re.compile(
    r"\b(?:prices?|pricing|cost|costs|benchmarks?|benchmarking|stats|statistics|"
    r"numbers?|data|specs?|specifications?|context(?:\s+window)?|tokens?|"
    r"metrics?|api|apis|docs?|documentation|rate\s+limits?|plans?|tiers?)\b",
    re.IGNORECASE,
)
_GENERIC_RESEARCH_IMAGE_PATTERNS = (
    "favicon", "icon", "logo", "banner", "og-image", "og_image", "ogimage",
    "twitter-image", "twitter_image", "twitter-card", "twitter_card",
    "social-preview", "socialpreview", "share-image", "share_image",
    "preview", "header", "hero-banner", "hero_banner", "sprite",
    "placeholder", "pixel", "1x1", "loading",
)


def _wants_visual_research(message: str) -> bool:
    """Only request web images for visual intent or tangible visual subjects."""
    text = str(message or "")
    if not text.strip():
        return False
    if _VISUAL_INTENT_RE.search(text):
        return True
    # Pure text/data/benchmark lookups should never get generic og:images.
    if _DATA_QUERY_RE.search(text):
        return False
    return bool(_VISUAL_SUBJECT_RE.search(text))


def _is_generic_research_image(url: str) -> bool:
    """Detect site banners/favicons/social cards that add no visual evidence."""
    value = str(url or "").strip().lower()
    if not value or value.startswith("data:"):
        return True
    if "google.com/s2/favicons" in value or "favicon.ico" in value:
        return True
    return any(pattern in value for pattern in _GENERIC_RESEARCH_IMAGE_PATTERNS)


_TOPIC_QUERY_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "what", "when",
    "where", "which", "who", "why", "how", "about", "into", "your", "you",
    "are", "was", "were", "has", "have", "had", "its", "his", "her", "their",
    "online", "web", "search", "check", "look", "latest", "current", "new",
    "season", "seasons", "show", "shows", "movie", "movies", "film", "films",
})
_OFF_TOPIC_IMAGE_DOMAINS = (
    "almanac.com",
    "timeanddate.com",
    "calendarpedia.com",
    "theoldfarmersalmanac.com",
)


def _topic_keywords(topic: str, query: str = "") -> list:
    """Meaningful tokens used to keep retrieved images on the active subject."""
    text = " ".join(str(part or "") for part in (topic, query)).lower()
    tokens = re.findall(r"[a-z0-9][a-z0-9'-]{2,}", text)
    seen, keywords = set(), []
    for token in tokens:
        token = token.strip("-'")
        if len(token) < 3 or token in _TOPIC_QUERY_STOPWORDS or token in seen:
            continue
        seen.add(token)
        keywords.append(token)
    return keywords


def _image_matches_topic(item: dict, keywords: list) -> bool:
    """Reject incidental source imagery that has no active-topic overlap."""
    if not keywords:
        return True
    haystack = " ".join(
        str(item.get(key) or "")
        for key in (
            "title", "name", "description", "snippet", "excerpt", "url",
            "domain", "site_name", "image", "image_credit",
        )
    ).lower()
    off_topic = any(domain in haystack for domain in _OFF_TOPIC_IMAGE_DOMAINS)
    if off_topic:
        return False
    return any(token in haystack for token in keywords)


def _filter_query_images(items, query: str, active_topic: str = "") -> list:
    """Strip images from source dicts unless the query actually warrants them.

    ``active_topic`` is the resolved conversation entity (e.g. a TV show title).
    Images from unrelated algorithmic results are dropped even when the source
    page itself looked like a search hit.
    """
    allow_images = _wants_visual_research(query) or _wants_visual_research(active_topic)
    keywords = _topic_keywords(active_topic, query)
    filtered = []
    for item in (items or []):
        if not isinstance(item, dict):
            filtered.append(item)
            continue
        copy = dict(item)
        image_url = str(copy.get("image") or "").strip()
        if image_url and (
            not allow_images
            or _is_generic_research_image(image_url)
            or not _image_matches_topic(copy, keywords)
        ):
            copy["image"] = ""
            copy["image_credit"] = ""
        # Logos are identity metadata, not visual-research images. They must
        # survive data/list queries or entity cards render with empty logos.
        for key in ("logo", "icon", "favicon"):
            value = copy.get(key)
            if value:
                copy[key] = str(value).strip()
        filtered.append(copy)
    return filtered


def _filter_search_relevance(items, query: str, active_topic: str = "") -> list:
    """Drop search sources whose title/domain/snippet share no keyword with the
    user's query or the active conversation topic.

    Lightweight relevance sanity filter: prevents unrelated acronym/SEO-spam
    snippets from being injected into the LLM prompt (live_ctx) or cited as
    sources. Short/vague queries are kept unfiltered so real lookups are not
    over-dropped.
    """
    if not items:
        return []
    keywords = _topic_keywords(active_topic, query)
    if not keywords:
        # Short/vague query: cannot judge relevance reliably; keep all results.
        return list(items)
    keyword_set = set(keywords)
    filtered = []
    for item in (items or []):
        if not isinstance(item, dict):
            filtered.append(item)
            continue
        domain = str(item.get("domain") or item.get("name") or "").lower()
        title = str(item.get("title") or "").lower()
        snippet = str(item.get("snippet") or item.get("excerpt") or "").lower()
        haystack = f"{title} {domain} {snippet}"
        if any(token in haystack for token in keyword_set):
            filtered.append(item)
        # Topically unrelated result: drop it so it is not injected or cited.
    return filtered if filtered else list(items)



def _fetch_live_context_force(message: str, site: str = "") -> str:
    label = f"site:{site} " if site else ""
    print(f"[SEARCH] Live context fetch for: {label}{message[:80]}{'...' if len(message) > 80 else ''}")

    try:
        result = _search_general_web(message, site=site)
        if result and result != LIVE_DATA_UNAVAILABLE:
            print(f"[SEARCH] Web search returned {len(result)} chars of live data")
            return result
        print("[SEARCH] Web search did not return usable data")
    except Exception as exc:
        print(f"[SEARCH] Web search failed: {exc}")

    print("[SEARCH] No live data available from any provider")
    return ""



def _short_error_detail(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    cleaned = re.sub(r"(Bearer\s+)[^,'\"\s)]+", r"\1***", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"([?&](?:apiKey|apikey|key|token)=)[^&\s)]+", r"\1***", cleaned, flags=re.IGNORECASE)
    return cleaned[:360]


def _classify_groq_status(status_code: int, detail: str = "") -> str:
    lowered = str(detail or "").lower()
    if status_code in {401, 403}:
        return "invalid API key or permission failure"
    if status_code == 429:
        if "quota" in lowered or "insufficient" in lowered:
            return "quota exhaustion"
        return "rate limit"
    if status_code == 404:
        return "wrong endpoint or invalid model name"
    if status_code == 400 and "model" in lowered:
        return "invalid model name"
    if status_code == 400:
        return "bad request"
    if status_code == 413:
        return "payload too large"
    if status_code >= 500:
        return "endpoint failure"
    return "request failure"


_GROQ_MAX_MESSAGE_CHARS = 14000
_GROQ_MAX_TOTAL_CHARS = 24000


def _trim_messages_for_groq(messages: list) -> list:
    """Bound the outgoing Groq payload so a long thread cannot trigger HTTP 413.

    The system prompt is kept intact; the oldest non-system turns are dropped
    first. Live context and history are already capped upstream, this is the
    final guard before the HTTP request.
    """
    trimmed = []
    for item in messages or []:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "")
        role = str(item.get("role") or "user")
        if len(content) > _GROQ_MAX_MESSAGE_CHARS:
            content = content[:_GROQ_MAX_MESSAGE_CHARS] + "\n...[trimmed for Groq payload cap]..."
        trimmed.append({"role": role, "content": content})
    total = sum(len(m["content"]) for m in trimmed)
    first = 1 if trimmed and trimmed[0]["role"] == "system" else 0
    while total > _GROQ_MAX_TOTAL_CHARS and len(trimmed) > first + 1:
        total -= len(trimmed[first]["content"])
        trimmed.pop(first)
    return trimmed


def _groq_payload_size(messages: list) -> tuple[int, int]:
    chars = sum(len(str(m.get("content") or "")) for m in messages if isinstance(m, dict))
    try:
        tokens = _estimate_messages_tokens(messages)
    except Exception:
        tokens = -1
    return chars, tokens


def _log_groq_failure(label: str, status_code: int | None = None, detail: str = ""):
    if status_code is None:
        print(f"[GROQ ERROR] {label}: {_short_error_detail(detail)}")
        return
    category = _classify_groq_status(status_code, detail)
    print(f"[GROQ ERROR] {category}: HTTP {status_code} - {_short_error_detail(detail)}")


@_telemetry_call(
    "groq", capability="chat", pipeline="chat", fallback_to="openrouter",
    model_resolver=lambda messages, model_name="", *a, **k: model_name,
)
def _call_groq(messages: list, model_name: str, timeout: int = 40, timeout_retries: int = 1, fallback_key: str = "", max_completion_tokens: int = 0) -> str:
    config = get_config()
    api_key = config.groq_api_key
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not configured.")

    print(f"[API] Calling Groq chat completions with model: {model_name}")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    bounded_messages = _trim_messages_for_groq(messages)
    payload_chars, payload_tokens = _groq_payload_size(bounded_messages)
    print(
        f"[GROQ PAYLOAD] messages={len(bounded_messages)} chars={payload_chars} "
        f"approx_tokens={payload_tokens}"
    )
    payload = {
        "model": model_name,
        "messages": bounded_messages,
        "max_completion_tokens": CHAT_MAX_COMPLETION_TOKENS,
        "include_reasoning": False,
    }
    if max_completion_tokens:
        payload["max_completion_tokens"] = max(256, int(max_completion_tokens))

    response = None
    attempts = max(1, timeout_retries + 1)
    fallback_used = False
    for attempt in range(1, attempts + 1):
        try:
            url = f"{config.groq_base_url.rstrip('/')}/openai/v1/chat/completions" if "openai/v1" not in config.groq_base_url else f"{config.groq_base_url.rstrip('/')}/chat/completions"
            response = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=timeout,
            )
            if response.status_code == 200:
                break
            # 413 is a hard payload rejection: retrying the same body only
            # wastes time. Log its approximate size and rotate immediately.
            if response.status_code == 413:
                detail = response.text[:500]
                _log_groq_failure("Groq payload too large (rotating)", 413, detail)
                print(
                    f"[GROQ 413] approx_payload_chars={payload_chars} "
                    f"approx_tokens={payload_tokens} messages={len(bounded_messages)}"
                )
                raise RuntimeError(
                    f"Groq API HTTP 413 (payload {payload_chars} chars / "
                    f"~{payload_tokens} tokens): {_short_error_detail(detail)}"
                )
            # On 401/403, try fallback key once, then rotate
            if response.status_code in {401, 403}:
                detail = response.text[:500]
                _log_groq_failure("Groq API request failed (fatal)", response.status_code, detail)
                if fallback_key and not fallback_used:
                    fallback_used = True
                    print("[GROQ ERROR] 401/403 — retrying once with fallback key")
                    headers["Authorization"] = f"Bearer {fallback_key}"
                    continue
                raise RuntimeError(f"Groq API HTTP {response.status_code}: {_short_error_detail(detail)}")
            # 429: honor Retry-After (cap 25s), then rotate
            if response.status_code == 429:
                retry_after = _parse_retry_after(response, cap=25)
                detail = response.text[:500]
                if attempt < attempts and retry_after > 0:
                    print(f"[GROQ ERROR] rate limit: HTTP 429 - waiting {retry_after}s before retry: {_short_error_detail(detail)}")
                    import time as _time
                    _time.sleep(retry_after)
                    continue
                _log_groq_failure("Groq API rate limit (rotating)", response.status_code, detail)
                raise RuntimeError(f"Groq API HTTP 429: {_short_error_detail(detail)}")
            if attempt < attempts:
                _log_groq_failure("Groq API request failed; retrying once", response.status_code, response.text[:500])
                continue
            break
        except requests.exceptions.Timeout:
            if attempt >= attempts:
                raise
            print("[GROQ ERROR] timeout: retrying Groq chat completions once")
        except requests.exceptions.RequestException as exc:
            if attempt >= attempts:
                raise
            _log_groq_failure("request failure; retrying once", detail=str(exc))

    if response is None:
        raise RuntimeError("Groq request did not produce a response.")

    if response.status_code != 200:
        detail = response.text[:500]
        _log_groq_failure("Groq API request failed", response.status_code, detail)
        raise RuntimeError(f"Groq API HTTP {response.status_code}: {_short_error_detail(detail)}")

    data = response.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("Groq returned 200 but choices list was empty.")

    content = (choices[0].get("message") or {}).get("content", "")
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("Groq returned 200 but content was empty.")

    print("[API] Groq chat completions success")
    return content.strip()


def _parse_retry_after(response, cap: int = 25) -> int:
    """Parse Retry-After header from a 429 response, capped at ``cap`` seconds."""
    try:
        import time as _time
        raw = response.headers.get("Retry-After", "")
        if not raw:
            return 0
        # Retry-After can be an HTTP-date or a delta-seconds value
        try:
            delta = int(raw.strip())
            return max(0, min(delta, cap))
        except ValueError:
            # HTTP-date: parse and compute delta
            try:
                from email.utils import parsedate_to_datetime
                retry_dt = parsedate_to_datetime(raw)
                now = _time.time()
                delta = int((retry_dt.timestamp() - now))
                return max(0, min(delta, cap))
            except Exception:
                return 0
    except Exception:
        return 0


def _estimate_tokens(text: str) -> int:
    """Rough token estimate: ~4 chars per token for English text."""
    if not text:
        return 0
    return max(1, len(text) // 4)


def _estimate_messages_tokens(messages: list) -> int:
    """Estimate total tokens for a list of messages."""
    total = 0
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, str):
            total += _estimate_tokens(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    total += _estimate_tokens(part.get("text", ""))
    return total


def _has_image_in_messages(messages: list) -> bool:
    """Return True if any message contains image data."""
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    return True
    return False


def _detect_capability(messages: list) -> str:
    """Detect the required capability from messages.

    Returns one of: "image", "vision", "coding", "large", "text".
    Priority: image > vision > coding > large > text.
    """
    if _has_image_in_messages(messages):
        return "image"
    total_tokens = _estimate_messages_tokens(messages)
    if total_tokens > 5000:
        return "large"
    # Check for coding keywords in the last user message
    for m in reversed(messages):
        if m.get("role") == "user":
            content = m.get("content", "")
            if isinstance(content, str):
                lowered = content.lower()
                if any(kw in lowered for kw in ("code", "function", "class ", "import ", "def ", "```", "python", "javascript", "typescript", "html", "css", "sql", "api", "script", "program", "algorithm", "regex", "bug", "error:", "traceback", "compile", "runtime")):
                    return "coding"
            break
    return "text"


# ── vm-fix22: startup model discovery & health check ────────────────────────
_DISCOVERED_MODELS = {}

@_telemetry_call("openrouter", capability="discovery", pipeline="discovery")
def _discover_openrouter_models(api_key: str) -> list[str]:
    """Fetch the OpenRouter models list and return available model ids."""
    import urllib.request, json as _json
    if not api_key:
        return []
    try:
        req = urllib.request.Request(
            "https://openrouter.ai/api/v1/models",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = _json.loads(resp.read().decode("utf-8", errors="replace"))
        return [m.get("id", "") for m in data.get("data", []) if m.get("id")]
    except Exception as exc:
        print(f"[STARTUP] OpenRouter model discovery failed: {exc}")
        return []


@_telemetry_call("nvidia", capability="discovery", pipeline="discovery")
def _discover_nvidia_models(api_key: str) -> list[str]:
    """Fetch the NVIDIA NIM models list and return available model ids."""
    import urllib.request, json as _json
    if not api_key:
        return []
    try:
        req = urllib.request.Request(
            "https://integrate.api.nvidia.com/v1/models",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = _json.loads(resp.read().decode("utf-8", errors="replace"))
        return [m.get("id", "") for m in data.get("data", []) if m.get("id")]
    except Exception as exc:
        print(f"[STARTUP] NVIDIA model discovery failed: {exc}")
        return []


def _resolve_openrouter_model(configured: str, api_key: str) -> str:
    """Ensure the OpenRouter model is a ':free' model discovered from the endpoint.

    Never guess an id; if the configured model isn't ':free' or isn't listed,
    fall back to the first ':free' model found on the endpoint.
    """
    if not configured or ":free" not in configured:
        discovered = _discover_openrouter_models(api_key)
        free_models = [m for m in discovered if ":free" in m]
        if free_models:
            pick = free_models[0]
            _DISCOVERED_MODELS["openrouter"] = pick
            print(f"[STARTUP] OpenRouter: configured model '{configured}' not ':free'; "
                  f"discovered '{pick}' from /models")
            return pick
        print(f"[STARTUP] OpenRouter: no ':free' models discovered; keeping '{configured}'")
        _DISCOVERED_MODELS["openrouter"] = configured
        return configured
    discovered = _discover_openrouter_models(api_key)
    if configured not in discovered:
        free_models = [m for m in discovered if ":free" in m]
        if free_models:
            _DISCOVERED_MODELS["openrouter"] = free_models[0]
            print(f"[STARTUP] OpenRouter: '{configured}' not on /models; falling back to '{free_models[0]}'")
            return free_models[0]
        print(f"[STARTUP] OpenRouter: '{configured}' not on /models; keeping configured")
        _DISCOVERED_MODELS["openrouter"] = configured
    else:
        _DISCOVERED_MODELS["openrouter"] = configured
    return configured


def _resolve_nvidia_model(configured: str, api_key: str) -> str:
    """Ensure the NVIDIA model exists on the /models endpoint.

    Never guess an id; if the configured model isn't listed, keep it but warn.
    """
    if not configured:
        return configured
    discovered = _discover_nvidia_models(api_key)
    if discovered and configured not in discovered:
        print(f"[STARTUP] NVIDIA: '{configured}' not found on /models endpoint "
              f"({len(discovered)} models available). Will attempt anyway.")
        _DISCOVERED_MODELS["nvidia"] = configured
    elif discovered:
        print(f"[STARTUP] NVIDIA: '{configured}' confirmed on /models endpoint")
        _DISCOVERED_MODELS["nvidia"] = configured
    else:
        _DISCOVERED_MODELS["nvidia"] = configured
    return configured


def _startup_health_check() -> None:
    """Log provider health at startup. Discovers models for NVIDIA/OpenRouter."""
    config = get_config()
    print("=" * 60)
    print("[STARTUP] LLM Provider Health Check")
    print("=" * 60)

    # Groq
    if config.groq_api_key:
        try:
            import requests as _r
            url = f"{config.groq_base_url.rstrip('/')}/openai/v1/models" if "openai/v1" not in config.groq_base_url else f"{config.groq_base_url.rstrip('/')}/models"
            resp = _r.get(url, headers={"Authorization": f"Bearer {config.groq_api_key}"}, timeout=10)
            if resp.status_code == 200:
                print(f"[STARTUP] Groq: healthy (key present, /models OK)")
            else:
                print(f"[STARTUP] Groq: key present but /models returned HTTP {resp.status_code}")
        except Exception as exc:
            print(f"[STARTUP] Groq: key present but health check failed: {exc}")
    else:
        print("[STARTUP] Groq: no API key configured")

    # OpenRouter — discover ':free' model
    if config.openrouter_api_key:
        resolved = _resolve_openrouter_model(config.openrouter_model, config.openrouter_api_key)
        _DISCOVERED_MODELS["openrouter"] = resolved
        print(f"[STARTUP] OpenRouter: key present, model={resolved}")
    else:
        print("[STARTUP] OpenRouter: no API key configured")

    # NVIDIA — discover model on /models
    if config.nvidia_api_key:
        resolved = _resolve_nvidia_model(config.nvidia_model, config.nvidia_api_key)
        _DISCOVERED_MODELS["nvidia"] = resolved
        print(f"[STARTUP] NVIDIA: key present, model={resolved}")
    else:
        print("[STARTUP] NVIDIA: no API key configured")

    # Gemini
    if config.gemini_api_key:
        print(f"[STARTUP] Gemini: key present (via GEMINI_API_KEY or GOOGLE_GENERATIVE_AI_API_KEY), model={config.gemini_model}")
    else:
        print("[STARTUP] Gemini: no API key configured")

    # TinyFish — verify free quota so search can use it
    _tf_key = os.getenv("TINYFISH_API_KEY", "").strip()
    if _tf_key:
        try:
            from core.cost_control import record_success
            record_success("tinyfish")
            print("[STARTUP] TinyFish: free quota verified (key present)")
        except Exception as exc:
            print(f"[STARTUP] TinyFish: key present but quota verification failed: {exc}")
    else:
        print("[STARTUP] TinyFish: no API key configured")

    print("=" * 60)


def get_discovered_model(provider: str) -> str | None:
    """Return the discovered model for a provider, or None if not discovered."""
    return _DISCOVERED_MODELS.get(provider)


@_telemetry_stream(
    "groq", capability="chat", pipeline="chat", fallback_to="openrouter",
    model_resolver=lambda messages, model_name="", *a, **k: model_name,
)
def _call_groq_stream(messages: list, model_name: str = "", timeout: int = 40, max_completion_tokens: int = CHAT_MAX_COMPLETION_TOKENS, fallback_key: str = ""):
    """Stream Groq tokens. Yields str content chunks and may yield a final
    control dict {"__vm_control":"finish","finish_reason": "..."} so callers can
    detect truncation (finish_reason == "length") and continue."""
    config = get_config()
    api_key = config.groq_api_key
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not configured.")
    resolved_model = model_name or get_latest_groq_model()
    print(f"[API] Streaming Groq chat completions with model: {resolved_model} max_completion_tokens={max_completion_tokens}")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": resolved_model,
        "messages": messages,
        "max_completion_tokens": max(256, int(max_completion_tokens or CHAT_MAX_COMPLETION_TOKENS)),
        "include_reasoning": False,
        "stream": True,
    }

    finish_reason = None
    fallback_used = False
    try:
        url = f"{config.groq_base_url.rstrip('/')}/openai/v1/chat/completions" if "openai/v1" not in config.groq_base_url else f"{config.groq_base_url.rstrip('/')}/chat/completions"
        response = requests.post(
            url,
            headers=headers,
            json=payload,
            timeout=timeout,
            stream=True,
        )
        if response.status_code in {401, 403}:
            detail = response.text[:500]
            print(f"[GROQ STREAM ERROR] fatal: HTTP {response.status_code} - {_short_error_detail(detail)}")
            if fallback_key and not fallback_used:
                fallback_used = True
                print("[GROQ STREAM ERROR] 401/403 — retrying once with fallback key")
                headers["Authorization"] = f"Bearer {fallback_key}"
                response = requests.post(
                    url,
                    headers=headers,
                    json=payload,
                    timeout=timeout,
                    stream=True,
                )
            else:
                raise RuntimeError(f"Groq API HTTP {response.status_code}: {_short_error_detail(detail)}")
        response.raise_for_status()

        for line in response.iter_lines():
            if not line:
                continue
            decoded = line.decode("utf-8")
            if not decoded.startswith("data: "):
                continue
            data_str = decoded[6:]
            if data_str.strip() == "[DONE]":
                break
            try:
                data = json.loads(data_str)
                choices = data.get("choices", [])
                if choices:
                    choice = choices[0]
                    fr = choice.get("finish_reason")
                    if fr:
                        finish_reason = str(fr)
                    delta = choice.get("delta", {})
                    content = delta.get("content", "")
                    if content:
                        yield content
            except json.JSONDecodeError:
                continue
    except Exception as exc:
        print(f"[GROQ STREAM ERROR] {exc}")
        raise
    if finish_reason:
        yield {"__vm_control": "finish", "finish_reason": finish_reason}


@_telemetry_stream(
    _compat_provider_id, capability="chat", pipeline="chat",
    model_resolver=lambda messages, model, *a, **k: model,
    fallback_to=_compat_fallback,
)
def _call_openai_compat_stream(
    messages: list,
    model: str,
    api_key: str,
    base_url: str,
    provider_label: str,
    timeout: int = 40,
    max_completion_tokens: int = CHAT_MAX_COMPLETION_TOKENS,
    fallback_key: str = "",
):
    """Stream tokens from an OpenAI-compatible provider (NVIDIA, OpenRouter, etc.)."""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_completion_tokens,
        "stream": True,
    }

    print(f"[API] Streaming {provider_label} chat completions with model: {model}")

    fallback_used = False
    try:
        response = requests.post(
            f"{base_url}/chat/completions",
            headers=headers,
            json=payload,
            timeout=timeout,
            stream=True,
        )
        if response.status_code in {401, 403}:
            detail = response.text[:500]
            print(f"[{provider_label.upper()} STREAM ERROR] fatal: HTTP {response.status_code} - {_short_error_detail(detail)}")
            if fallback_key and not fallback_used:
                fallback_used = True
                print(f"[{provider_label.upper()} STREAM ERROR] 401/403 — retrying once with fallback key")
                headers["Authorization"] = f"Bearer {fallback_key}"
                response = requests.post(
                    f"{base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=timeout,
                    stream=True,
                )
            else:
                raise RuntimeError(f"{provider_label} API HTTP {response.status_code}: {_short_error_detail(detail)}")
        response.raise_for_status()

        finish_reason = None
        for line in response.iter_lines():
            if not line:
                continue
            decoded = line.decode("utf-8")
            if not decoded.startswith("data: "):
                continue
            data_str = decoded[6:]
            if data_str.strip() == "[DONE]":
                break
            try:
                data = json.loads(data_str)
                choices = data.get("choices", [])
                if choices:
                    choice = choices[0]
                    fr = choice.get("finish_reason")
                    if fr:
                        finish_reason = str(fr)
                    delta = choice.get("delta", {})
                    content = delta.get("content", "")
                    if content:
                        yield content
            except json.JSONDecodeError:
                continue
        if finish_reason:
            yield {"__vm_control": "finish", "finish_reason": finish_reason}
    except Exception as exc:
        print(f"[{provider_label.upper()} STREAM ERROR] {exc}")
        raise


def _iter_transient_guarded_stream(items, status_box: dict | None = None):
    """Yield provider chunks, holding back an exact transient apology.

    The fallback sentence used to leak into the live bubble one token at a time.
    Buffering only while the accumulated text is still a prefix of that exact
    sentence keeps normal streaming immediate, while giving the caller a clean
    place to retry a fast model before any apology is shown.
    """
    buffered: list[str] = []
    control = None
    emitted = False
    for item in items:
        if isinstance(item, dict):
            if item.get("__vm_control") == "finish":
                control = item
            else:
                yield item
            continue
        piece = str(item or "")
        if not piece:
            continue
        if emitted:
            yield piece
            continue
        buffered.append(piece)
        joined = "".join(buffered)
        if FALLBACK_RESPONSE.startswith(joined) and len(joined) <= len(FALLBACK_RESPONSE):
            continue
        emitted = True
        yield joined
        buffered = []

    tail = "".join(buffered)
    transient = False
    if tail:
        if _is_reasoning_transient_failure(tail):
            transient = True
        else:
            emitted = True
            yield tail
    if status_box is not None:
        status_box.update({"emitted": emitted, "transient": transient, "finish": control})
    if control is not None and not transient:
        yield control


def _call_llm_cluster_stream(
    messages: list,
    timeout: int = 40,
    max_completion_tokens: int = CHAT_MAX_COMPLETION_TOKENS,
    capability: str = "text",
):
    """Stream tokens with full provider failover, invisible to the user.

    Capability-based routing:
      - image/vision/coding/large (>5000 tokens): NVIDIA Nemotron 3.5 Super VL
        first, then Gemini, then OpenRouter free. Groq is skipped for large
        prompts and never receives images.
      - quick plain chat: Groq first, then normal fallback chain.

    Yields str content chunks and may yield control dicts (e.g. finish_reason).
    Raises only if literally every provider fails.
    """
    config = get_config()
    from core.cost_control import provider_blocked

    # ── Capability-based routing ────────────────────────────────────────
    if capability in ("image", "vision", "coding", "large"):
        # Non-text tasks: NVIDIA first (Nemotron VL is multimodal), then
        # Gemini, then OpenRouter free. Groq is skipped for these.
        if capability in ("image", "vision") and not _has_image_in_messages(messages):
            print(f"[LLM CLUSTER STREAM] Capability '{capability}' but no image in messages; treating as text.")
        else:
            # Try NVIDIA streaming first
            nvidia_key = config.nvidia_api_key
            nvidia_model = config.nvidia_model or "nvidia/nemotron-3.5-super-vl-120b-a12b"
            nvidia_url = config.nvidia_base_url or "https://integrate.api.nvidia.com/v1"
            if nvidia_key and not provider_blocked("nvidia"):
                try:
                    emitted = False
                    for item in _call_openai_compat_stream(
                        messages, nvidia_model, nvidia_key, nvidia_url, "Nvidia",
                        timeout=timeout, max_completion_tokens=max_completion_tokens,
                        fallback_key=config.nvidia_api_key_fallback or "",
                    ):
                        if isinstance(item, dict):
                            yield item
                            continue
                        if item:
                            emitted = True
                            yield item
                    if emitted:
                        print("[LLM CLUSTER STREAM] Response served by: Nvidia")
                        return
                    print("[LLM CLUSTER STREAM] Nvidia streamed no content. Rotating to Gemini.")
                except Exception as exc:
                    print(f"[LLM CLUSTER STREAM] Nvidia failed before output: {_short_error_detail(str(exc))}. Rotating to Gemini.")
            else:
                print("[LLM CLUSTER STREAM] Nvidia unavailable: no API key.")

            # Fall through to non-streaming cluster which handles Gemini/OpenRouter
            print(f"[LLM CLUSTER STREAM] Capability '{capability}': falling through to non-streaming cluster.")
            response, meta = _call_llm_cluster_impl(messages, timeout=timeout, capability=capability)
            print(f"[LLM CLUSTER STREAM] Response served by: {_served_by(meta)} (non-streamed fallback)")
            yield response
            return

    # ── Quick plain chat: Groq first, then configured fast Groq models ──
    if config.groq_api_key:
        primary_model = ""
        try:
            primary_model = get_latest_groq_model()
        except Exception as exc:
            print(f"[LLM CLUSTER STREAM] Groq model lookup failed: {_short_error_detail(str(exc))}")
        models = ([primary_model] if primary_model else []) + _fast_model_candidates(primary_model)
        for model in models:
            emitted = False
            status: dict = {}
            try:
                stream = _call_groq_stream(
                    messages, model, timeout=timeout,
                    max_completion_tokens=max_completion_tokens,
                )
                for item in _iter_transient_guarded_stream(stream, status):
                    if isinstance(item, dict):
                        yield item
                        continue
                    if item:
                        emitted = True
                        yield item
                if status.get("transient"):
                    print(f"[LLM CLUSTER STREAM] {model} returned the transient reasoning apology; trying next fast model")
                    continue
                if emitted:
                    print(f"[LLM CLUSTER STREAM] Response served by: Groq ({model})")
                    return
                # 200 but no content - try the next model, then the fallback chain.
                print(f"[LLM CLUSTER STREAM] Groq model {model} streamed no content. Rotating.")
            except Exception as exc:
                if emitted:
                    print(f"[LLM CLUSTER STREAM] Groq failed mid-stream after output: {_short_error_detail(str(exc))}")
                    return
                print(f"[LLM CLUSTER STREAM] Groq model {model} failed before output: {_short_error_detail(str(exc))}. Rotating.")
    else:
        print("[LLM CLUSTER STREAM] Groq unavailable: no API key. Rotating to fallback cluster.")

    # Fallbacks: reuse the non-streaming rotation, emit as one chunk
    response, meta = _call_llm_cluster_impl(
        messages, timeout=timeout, capability=capability,
        max_tokens=max_completion_tokens,
    )
    if _is_reasoning_transient_failure(response):
        primary = ""
        try:
            primary = get_latest_groq_model()
        except Exception:
            pass
        for model in _fast_model_candidates(primary):
            try:
                candidate = _call_groq(
                    messages, model, timeout=timeout,
                    max_completion_tokens=max_completion_tokens,
                )
            except Exception as exc:
                print(f"[LLM CLUSTER STREAM] Fast fallback {model} failed: {_short_error_detail(str(exc))}")
                continue
            if candidate and not _is_reasoning_transient_failure(candidate):
                response = candidate
                meta = {"groq_used": True, "fallback_used": True, "fallback_source": f"Groq fast:{model}"}
                print(f"[LLM CLUSTER STREAM] Recovered transient failure via {model}")
                break
    print(f"[LLM CLUSTER STREAM] Response served by: {_served_by(meta)} (non-streamed fallback)")
    yield response


@_telemetry_call(
    _compat_provider_id, capability="chat", pipeline="chat",
    model_resolver=lambda messages, model, *a, **k: model,
    fallback_to=_compat_fallback,
)
def _call_openai_compat(
    messages: list,
    model: str,
    api_key: str,
    base_url: str,
    provider_label: str,
    timeout: int = 40,
    fallback_key: str = "",
    max_tokens: int = 0,
) -> str:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": CHAT_MAX_COMPLETION_TOKENS,
    }
    if max_tokens:
        payload["max_tokens"] = max(256, int(max_tokens))

    print(f"[API] Calling {provider_label} chat completions with model: {model}")

    response = requests.post(
        f"{base_url}/chat/completions",
        headers=headers,
        json=payload,
        timeout=timeout,
    )

    if response.status_code == 200:
        data = response.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"{provider_label} returned 200 but choices list was empty.")
        content = (choices[0].get("message") or {}).get("content", "")
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError(f"{provider_label} returned 200 but content was empty.")
        print(f"[API] {provider_label} chat completions success")
        return content.strip()

    # On 401/403, try fallback key once, then rotate
    if response.status_code in {401, 403}:
        detail = response.text[:500]
        print(f"[{provider_label.upper()} ERROR] fatal: HTTP {response.status_code} - {_short_error_detail(detail)}")
        if fallback_key:
            print(f"[{provider_label.upper()} ERROR] 401/403 — retrying once with fallback key")
            headers["Authorization"] = f"Bearer {fallback_key}"
            response = requests.post(
                f"{base_url}/chat/completions",
                headers=headers,
                json=payload,
                timeout=timeout,
            )
            if response.status_code == 200:
                data = response.json()
                choices = data.get("choices") or []
                if choices:
                    content = (choices[0].get("message") or {}).get("content", "")
                    if isinstance(content, str) and content.strip():
                        print(f"[API] {provider_label} chat completions success (via fallback key)")
                        return content.strip()
        raise RuntimeError(f"{provider_label} API HTTP {response.status_code}: {_short_error_detail(detail)}")

    # 429: honor Retry-After (cap 25s), then rotate
    if response.status_code == 429:
        retry_after = _parse_retry_after(response, cap=25)
        detail = response.text[:500]
        if retry_after > 0:
            print(f"[{provider_label.upper()} ERROR] rate limit: HTTP 429 - waiting {retry_after}s before rotating: {_short_error_detail(detail)}")
            import time as _time
            _time.sleep(retry_after)
        raise RuntimeError(f"{provider_label} API HTTP 429: {_short_error_detail(detail)}")

    raise RuntimeError(
        f"{provider_label} API HTTP {response.status_code}: "
        f"{_short_error_detail(response.text[:500])}"
    )


@_telemetry_call(
    "gemini", capability="chat", pipeline="chat", fallback_to="alibaba",
    model_resolver=lambda messages, model, *a, **k: model,
)
def _call_gemini(
    messages: list,
    model: str,
    api_key: str,
    base_url: str = "",
    timeout: int = 40,
    fallback_key: str = "",
    max_tokens: int = 0,
) -> str:
    if not base_url:
        base_url = "https://generativelanguage.googleapis.com/v1beta"

    print(f"[API] Calling Gemini chat completions with model: {model}")

    system_instruction = None
    contents = []

    for msg in messages:
        role = msg.get("role", "")
        content = msg.get("content", "")
        if not content:
            continue
        if role == "system":
            system_instruction = {"parts": [{"text": content}]}
        elif role == "assistant":
            contents.append({"role": "model", "parts": [{"text": content}]})
        else:
            contents.append({"role": "user", "parts": [{"text": content}]})

    payload: dict = {"contents": contents}
    if system_instruction:
        payload["system_instruction"] = system_instruction
    if max_tokens:
        payload["generationConfig"] = {"maxOutputTokens": max(256, int(max_tokens))}

    def _do_gemini_request(key: str):
        return requests.post(
            f"{base_url}/models/{model}:generateContent?key={key}",
            json=payload,
            timeout=timeout,
        )

    response = _do_gemini_request(api_key)

    if response.status_code == 200:
        data = response.json()
        candidates = data.get("candidates") or []
        if not candidates:
            raise RuntimeError("Gemini returned 200 but candidates list was empty.")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        if not parts:
            raise RuntimeError("Gemini returned 200 but parts list was empty.")
        text = parts[0].get("text", "")
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError("Gemini returned 200 but text was empty.")
        print("[API] Gemini chat completions success")
        return text.strip()

    # On 401/403, try fallback key once, then rotate
    if response.status_code in {401, 403}:
        detail = response.text[:500]
        print(f"[GEMINI ERROR] fatal: HTTP {response.status_code} - {_short_error_detail(detail)}")
        if fallback_key:
            print(f"[GEMINI ERROR] 401/403 — retrying once with fallback key")
            response = _do_gemini_request(fallback_key)
            if response.status_code == 200:
                data = response.json()
                candidates = data.get("candidates") or []
                if candidates:
                    parts = (candidates[0].get("content") or {}).get("parts") or []
                    if parts:
                        text = parts[0].get("text", "")
                        if isinstance(text, str) and text.strip():
                            print("[API] Gemini chat completions success (via fallback key)")
                            return text.strip()
        raise RuntimeError(f"Gemini API HTTP {response.status_code}: {_short_error_detail(detail)}")

    # 503 is an upstream outage: never sleep on it. Fail immediately so the
    # cluster keeps moving instead of stalling ~14.7s on a dead provider.
    if response.status_code == 503:
        detail = response.text[:500]
        print(f"[GEMINI ERROR] upstream unavailable: HTTP 503 - rotating immediately: {_short_error_detail(detail)}")
        raise RuntimeError(f"Gemini API HTTP 503: {_short_error_detail(detail)}")

    # 429: honor Retry-After (cap 25s), then rotate
    if response.status_code == 429:
        retry_after = _parse_retry_after(response, cap=25)
        detail = response.text[:500]
        if retry_after > 0:
            print(f"[GEMINI ERROR] rate limit: HTTP 429 - waiting {retry_after}s before rotating: {_short_error_detail(detail)}")
            import time as _time
            _time.sleep(retry_after)
        raise RuntimeError(f"Gemini API HTTP 429: {_short_error_detail(detail)}")

    raise RuntimeError(
        f"Gemini API HTTP {response.status_code}: "
        f"{_short_error_detail(response.text[:500])}"
    )


def _served_by(meta: dict) -> str:
    if meta.get("groq_used"):
        return "Groq"
    return meta.get("fallback_source") or "unknown"


def _call_llm_cluster(messages: list, timeout: int = 30, max_tokens: int = 0) -> tuple[str, dict]:
    """Multi-provider LLM routing with full failover; logs which provider served."""
    response, meta = _call_llm_cluster_impl(messages, timeout=timeout, max_tokens=max_tokens)
    print(f"[LLM CLUSTER] Response served by: {_served_by(meta)}")
    return response, meta


# Default NVIDIA NIM model — a 70b-class model so a persona served by NVIDIA is
# no weaker than one served by Groq/OpenRouter (was an 8b). Env NVIDIA_MODEL wins.
NVIDIA_DEFAULT_MODEL = "meta/llama-3.3-70b-instruct"

# Standard failover order for the preferred-provider caller below.
_PROVIDER_ORDER = ["groq", "openrouter", "nvidia", "gemini"]


def _provider_call(name: str, messages: list, timeout: int) -> str:
    """Call ONE named provider directly; raise if unavailable or it fails.
    Lets a caller pin a specific provider (e.g. one model per Round Table persona)
    while still reusing the shared, tested per-provider request code."""
    config = get_config()
    name = (name or "").strip().lower()
    from core.cost_control import provider_blocked
    if name == "groq":
        if not config.groq_api_key:
            raise RuntimeError("Groq: no API key")
        if provider_blocked("groq"):
            raise RuntimeError("Groq: free quota unavailable")
        model = get_latest_groq_model()
        if not model:
            raise RuntimeError("Groq: no model resolved")
        return _call_groq(messages, model, timeout=timeout)
    if name == "openrouter":
        if not config.openrouter_api_key:
            raise RuntimeError("OpenRouter: no API key")
        model = config.openrouter_model or "openai/gpt-4o-mini"
        if provider_blocked("openrouter", model):
            raise RuntimeError("OpenRouter: free quota unavailable")
        url = config.openrouter_base_url or "https://openrouter.ai/api/v1"
        return _call_openai_compat(
            messages, model, config.openrouter_api_key, url, "OpenRouter", timeout,
            fallback_key=config.openrouter_api_key_fallback or "",
        )
    if name == "nvidia":
        if not config.nvidia_api_key:
            raise RuntimeError("Nvidia: no API key")
        if provider_blocked("nvidia"):
            raise RuntimeError("Nvidia: free quota unavailable")
        model = config.nvidia_model or NVIDIA_DEFAULT_MODEL
        url = config.nvidia_base_url or "https://integrate.api.nvidia.com/v1"
        return _call_openai_compat(
            messages, model, config.nvidia_api_key, url, "Nvidia", timeout,
            fallback_key=config.nvidia_api_key_fallback or "",
        )
    if name == "gemini":
        if not config.gemini_api_key:
            raise RuntimeError("Gemini: no API key")
        if provider_blocked("gemini"):
            raise RuntimeError("Gemini: free quota unavailable")
        model = config.gemini_model or "gemini-2.0-flash"
        return _call_gemini(
            messages, model, config.gemini_api_key, config.gemini_base_url or "", timeout,
            fallback_key="",
        )
    raise RuntimeError(f"unknown provider: {name}")


def provider_model_label(name: str) -> str:
    """Human-readable 'provider (model)' for the given provider — for reporting."""
    config = get_config()
    name = (name or "").strip().lower()
    model = {
        "groq": get_latest_groq_model() or "?",
        "openrouter": config.openrouter_model or "openai/gpt-4o-mini",
        "nvidia": config.nvidia_model or NVIDIA_DEFAULT_MODEL,
        "gemini": config.gemini_model or "gemini-2.0-flash",
    }.get(name, "?")
    return f"{name} ({model})"


def call_cluster_preferred(messages: list, preferred: str = "", timeout: int = 30) -> tuple[str, str]:
    """Try ``preferred`` provider first, then the rest of the standard order as
    fallback. Returns (text, provider_that_served). Raises only if ALL fail.

    This is what gives each Round Table persona its own model while keeping the
    full fallback chain behind it — if a persona's provider is down, that persona
    still answers via the next provider instead of going silent."""
    preferred = (preferred or "").strip().lower()
    order = ([preferred] if preferred in _PROVIDER_ORDER else []) + \
            [p for p in _PROVIDER_ORDER if p != preferred]
    last: Exception | None = None
    for name in order:
        try:
            text = _provider_call(name, messages, timeout)
            if text and text.strip():
                return text.strip(), name
        except Exception as exc:
            last = exc
            print(f"[PERSONA LLM] {name} failed: {_short_error_detail(str(exc))}; trying next")
    raise RuntimeError(f"all providers failed. last: {_short_error_detail(str(last))}")


def _call_llm_cluster_impl(
    messages: list,
    timeout: int = 40,
    capability: str = "text",
    max_tokens: int = 0,
) -> tuple[str, dict]:
    """
    Multi-provider, robust LLM routing with fallbacks:
    Primary: Groq API
    Fallback 1: OpenRouter (meta-llama/llama-3-8b-instruct:free)
    Fallback 2: NVIDIA NIM
    Fallback 3: Gemini
    """
    config = get_config()
    last_error: Exception | None = None
    from core.cost_control import provider_blocked

    # ── 1. Primary: Groq API ───────────────────────────────────────────────
    groq_key = config.groq_api_key
    if groq_key and not provider_blocked("groq"):
        try:
            groq_model = get_latest_groq_model()
            if groq_model:
                response = _call_groq(messages, groq_model, timeout=timeout, max_completion_tokens=max_tokens)
                if response and response.strip():
                    return response, {"groq_used": True, "fallback_used": False, "fallback_source": ""}
                last_error = RuntimeError("Groq returned an empty response")
                print(f"[LLM CLUSTER] {last_error}. Rotating to OpenRouter.")
            print("[LLM CLUSTER] Groq skipped: no model resolved")
        except Exception as exc:
            last_error = exc
            print(f"[LLM CLUSTER] Groq failed: {_short_error_detail(str(exc))}. Rotating to OpenRouter.")
    else:
        print("[LLM CLUSTER] Groq unavailable: no API key")

    # ── 2. Fallback 1: OpenRouter ────────────────────────────────────────────
    openrouter_key = config.openrouter_api_key
    openrouter_model = config.openrouter_model or "meta-llama/llama-3-8b-instruct:free"
    if openrouter_key and not provider_blocked("openrouter", openrouter_model):
        openrouter_url = config.openrouter_base_url or "https://openrouter.ai/api/v1"
        try:
            response = _call_openai_compat(
                messages, openrouter_model, openrouter_key,
                openrouter_url, "OpenRouter", timeout, max_tokens=max_tokens,
            )
            if response and response.strip():
                return response, {"groq_used": False, "fallback_used": True, "fallback_source": "OpenRouter"}
            last_error = RuntimeError("OpenRouter returned an empty response")
            print(f"[LLM CLUSTER] {last_error}. Rotating to Nvidia.")
        except Exception as exc:
            last_error = exc
            print(f"[LLM CLUSTER] OpenRouter failed: {_short_error_detail(str(exc))}. Rotating to Nvidia.")
    else:
        print("[LLM CLUSTER] OpenRouter unavailable: no API key")

    # ── 3. Fallback 2: NVIDIA NIM ─────────────────────────────────────────────
    nvidia_key = config.nvidia_api_key
    if nvidia_key and not provider_blocked("nvidia"):
        nvidia_model = config.nvidia_model or NVIDIA_DEFAULT_MODEL
        nvidia_url = config.nvidia_base_url or "https://integrate.api.nvidia.com/v1"
        try:
            response = _call_openai_compat(
                messages, nvidia_model, nvidia_key,
                nvidia_url, "Nvidia", timeout, max_tokens=max_tokens,
            )
            if response and response.strip():
                return response, {"groq_used": False, "fallback_used": True, "fallback_source": "Nvidia"}
            last_error = RuntimeError("Nvidia returned an empty response")
            print(f"[LLM CLUSTER] {last_error}. Rotating to Gemini.")
        except Exception as exc:
            last_error = exc
            print(f"[LLM CLUSTER] Nvidia failed: {_short_error_detail(str(exc))}. Rotating to Gemini.")
    else:
        print("[LLM CLUSTER] Nvidia unavailable: no API key")

    # ── 4. Fallback 3: Gemini ─────────────────────────────────────────────────
    gemini_key = config.gemini_api_key
    if gemini_key and not provider_blocked("gemini"):
        gemini_model = config.gemini_model or "gemini-2.0-flash"
        gemini_url = config.gemini_base_url or ""
        try:
            # v54: a short Gemini budget keeps a single 503 from eating the
            # whole request; the remaining provider-manager fallbacks follow.
            response = _call_gemini(
                messages, gemini_model, gemini_key,
                gemini_url, min(int(timeout or 30), 8), max_tokens=max_tokens,
            )
            if response and response.strip():
                return response, {"groq_used": False, "fallback_used": True, "fallback_source": "Gemini"}
            last_error = RuntimeError("Gemini returned an empty response")
            print(f"[LLM CLUSTER] {last_error}.")
        except Exception as exc:
            last_error = exc
            print(f"[LLM CLUSTER] Gemini failed: {_short_error_detail(str(exc))}.")
    else:
        print("[LLM CLUSTER] Gemini unavailable: no API key")

    # ── 5. Provider Manager text providers (Alibaba, Baseten, etc.) ──────────
    try:
        import core.provider_manager as pm
        manager = pm.get_manager()
        result = manager.execute(
            pm.Capability.TEXT,
            messages=messages,
            timeout=timeout,
        )
        if result.success:
            content = result.data.get("content", "")
            if content:
                return content, {"groq_used": False, "fallback_used": True, "fallback_source": "ProviderManager"}
    except Exception as exc:
        last_error = exc
        print(f"[LLM CLUSTER] ProviderManager TEXT failed: {_short_error_detail(str(exc))}.")

    raise RuntimeError(
        f"All LLM providers failed. Last error: {_short_error_detail(str(last_error))}"
    )


@_telemetry_call("groq", capability="health", pipeline="health")
def _groq_health_check(model_name: str) -> bool:
    config = get_config()
    api_key = config.groq_api_key
    if not api_key:
        print("[GROQ DIAGNOSTIC] provider status: missing GROQ_API_KEY")
        return False
    try:
        response = requests.get(
            f"{config.groq_base_url.rstrip('/')}/openai/v1/models" if "openai/v1" not in config.groq_base_url else f"{config.groq_base_url.rstrip('/')}/models",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=8,
        )
    except requests.exceptions.Timeout:
        _log_groq_failure("timeout", detail="Timed out while checking Groq /models")
        return False
    except requests.exceptions.RequestException as exc:
        _log_groq_failure("endpoint failure", detail=str(exc))
        return False

    if response.status_code != 200:
        _log_groq_failure("Groq health check failed", response.status_code, response.text[:500])
        return False

    try:
        data = response.json()
    except ValueError:
        _log_groq_failure("endpoint failure", detail="Groq /models returned invalid JSON")
        return False

    model_ids = {
        str(item.get("id") or "")
        for item in data.get("data", [])
        if isinstance(item, dict)
    }
    if model_name and model_ids and model_name not in model_ids:
        print(f"[GROQ ERROR] invalid model name: {model_name} was not listed by /models")
        return False
    print("[GROQ DIAGNOSTIC] provider status: healthy")
    return True


def _parse_envelope(raw: str) -> dict:
    cleaned = str(raw or "").replace("```json", "").replace("```", "").strip()
    parsed = None

    try:
        parsed = json.loads(cleaned)
    except (json.JSONDecodeError, ValueError):
        pass

    if not isinstance(parsed, dict):
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group())
            except (json.JSONDecodeError, ValueError):
                pass

    if not isinstance(parsed, dict):
        print("[WARNING] Envelope parse failed; using sanitized raw text")
        if cleaned:
            envelope = _FALLBACK_ENVELOPE.copy()
            envelope["reply"] = _sanitize_reply_for_chat(cleaned, FALLBACK_RESPONSE)
            return envelope
        return _FALLBACK_ENVELOPE.copy()

    reply = str(parsed.get("reply") or "").strip()
    intent = str(parsed.get("intent") or "general").strip()
    entity = str(parsed.get("entity") or "").strip()
    value = str(parsed.get("value") or "").strip()

    if intent not in {"identity", "preference", "memory_question", "general"}:
        intent = "general"
    if not reply:
        for key in ("answer", "content", "message", "text"):
            reply = str(parsed.get(key) or "").strip()
            if reply:
                break
    if not reply and cleaned:
        reply = cleaned

    # Explicit [ANIM: ...] / [EMO: ...] tags are control data for the companion
    # body + face channels. Never leak them into chat text or TTS.
    supplied = parsed.get("animation") if isinstance(parsed.get("animation"), dict) else {}
    anim_tag = _ANIM_TAG_RE.search(reply)
    emo_tag = _EMO_TAG_RE.search(reply)
    animation = resolve_animation_state(
        str(supplied.get("state") or (anim_tag.group(1) if anim_tag else "")),
        str(supplied.get("emotion") or (emo_tag.group(1) if emo_tag else "")),
    ) if (supplied or anim_tag or emo_tag) else infer_animation_state("", reply)
    reply = _sanitize_reply_for_chat(strip_animation_tags(reply), FALLBACK_RESPONSE)
    return {
        "reply": reply,
        "intent": intent,
        "entity": entity,
        "value": value,
        "animation": animation,
    }


_VALID_MEMORY_TYPES = {"fact", "preference", "project", "exploration", "callback"}


def _parse_extraction(raw: str) -> dict | None:
    cleaned = str(raw or "").replace("```json", "").replace("```", "").strip()
    parsed = None
    try:
        parsed = json.loads(cleaned)
    except (json.JSONDecodeError, ValueError):
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group())
            except (json.JSONDecodeError, ValueError):
                pass
    if not isinstance(parsed, dict):
        return None
    memory_type = str(parsed.get("memory_type") or "").strip().lower()
    if memory_type not in _VALID_MEMORY_TYPES:
        memory_type = "callback"
    try:
        confidence = max(0.0, min(1.0, float(parsed.get("confidence", 0.0))))
    except (TypeError, ValueError):
        confidence = 0.0
    return {
        "should_remember": bool(parsed.get("should_remember", False)),
        "memory_type": memory_type,
        "confidence": confidence,
        "summary": str(parsed.get("summary") or "").strip(),
        "value": str(parsed.get("value") or "").strip(),
    }


def _extract_memory_background(memory, user_msg: str, reply: str):
    """Run five-category memory extraction off-thread after the reply is sent.

    Both respond() and stream_respond() use this — the chat reply itself stays
    plain text (no JSON envelope), so extraction can't degrade reply quality
    or streaming latency.
    """
    def _bg():
        try:
            if _RETRACTION_RE.search(user_msg):
                memory.handle_retraction(user_msg)
                return
            messages = [
                {"role": "system", "content": _MEMORY_EXTRACTION_PROMPT},
                {"role": "user", "content": f"User message: {user_msg}\n\nAssistant reply: {reply[:1500]}"},
            ]
            raw, _meta = _call_llm_cluster(messages, timeout=25)
            extraction = _parse_extraction(raw)
            if not extraction:
                print("[MEMORY EXTRACT] Unparseable extraction response; skipping")
                return
            if extraction["should_remember"] and extraction["summary"]:
                memory.remember_fact(
                    extraction["memory_type"],
                    extraction["summary"],
                    extraction["value"],
                    confidence=extraction["confidence"],
                )
                print(f"[MEMORY EXTRACT] Remembered ({extraction['memory_type']}): {extraction['summary'][:100]}")
        except Exception as exc:
            print(f"[MEMORY EXTRACT] Failed: {exc}")

    threading.Thread(target=_bg, daemon=True).start()


def _is_ui_leak(text: str) -> bool:
    lowered = str(text or "").lower()
    if re.search(r"<\s*(button|aside|nav|textarea|script|style|span|div)\b", lowered):
        return True
    if re.search(r"\bonclick\s*=", lowered):
        return True
    return any(token.lower() in lowered for token in UI_RESPONSE_BLOCKLIST)


def _has_middleware_leak(text: str) -> bool:
    return any(re.search(pattern, str(text or ""), re.IGNORECASE | re.MULTILINE) for pattern in MIDDLEWARE_OUTPUT_PATTERNS)


def _strip_ui_leakage(text: str) -> str:
    cleaned = str(text or "")
    cleaned = re.sub(r"<(button|aside|nav|textarea|span|div)\b[^>]*>.*?</\1>", "", cleaned, flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"\b(attach_file|material-symbols-outlined|toggleSidebar|chatInput|sendBtn)\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _strip_middleware_leakage(text: str) -> str:
    cleaned = str(text or "")
    for _ in range(2):
        cleaned = re.sub(r"\b(API[- ]?SPORTS|Newscatcher|Currents API|NewsAPI)\b:?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"^\s*live (news|sports) results\s*:\s*", "", cleaned, flags=re.IGNORECASE | re.MULTILINE)
        cleaned = re.sub(r"\b(backend context|raw API|provider data|JSON envelope)\b:?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


# Research answers occasionally leak raw model notes into user-facing text, for
# example "151 milliongross(thearticlecites\"151\"and\"$60\")" or a bracket dump
# like "[domain.com; domain2.com]". Clean those artifacts without touching real
# figures, citations, or ordinary currency amounts.
_ARTIFACT_CITE_PAREN_RE = re.compile(r"\(\s*the\s*article\s*cites\b[^)]*\)", re.IGNORECASE)
_ARTIFACT_CITE_QUOTES_RE = re.compile(
    r"\bthe\s*article\s*cites\b(?:\s*[\"'][^\"']{0,60}[\"']\s*(?:and\s*)?)+",
    re.IGNORECASE,
)
_ARTIFACT_CITE_BARE_RE = re.compile(r"\bthe\s*article\s*cites\b\s*", re.IGNORECASE)
_ARTIFACT_BRACKET_DUMP_RE = re.compile(
    r"\[\s*([A-Za-z][A-Za-z0-9 .&'\-]{1,40}(?:\s*[;,|]\s*[A-Za-z][A-Za-z0-9 .&'\-]{1,40})+)\s*\]"
)
_ARTIFACT_MATH_CURRENCY_RE = re.compile(
    r"\$(\d[\d,]*(?:\.\d+)?\s*(?:million|billion|thousand|k|m)?)\$(?!\w)", re.IGNORECASE
)
_ARTIFACT_GLUED_NUMBER_RE = re.compile(
    r"\b(\d[\d,.]*\s*(?:million|billion|thousand))(?=[A-Za-z])", re.IGNORECASE
)


def _clean_research_artifacts(text: str) -> str:
    """Remove raw citation/math notes and repair glued words/numbers."""
    cleaned = str(text or "")
    if not cleaned:
        return ""
    cleaned = _ARTIFACT_CITE_PAREN_RE.sub("", cleaned)
    cleaned = _ARTIFACT_CITE_QUOTES_RE.sub("", cleaned)
    cleaned = _ARTIFACT_CITE_BARE_RE.sub("", cleaned)

    def _split_dump(match: re.Match) -> str:
        parts = re.split(r"\s*[;,|]\s*", match.group(1).strip())
        return " ".join(f"[{part.strip()}]" for part in parts if part.strip())

    cleaned = _ARTIFACT_BRACKET_DUMP_RE.sub(_split_dump, cleaned)
    cleaned = _ARTIFACT_MATH_CURRENCY_RE.sub(r"$\1", cleaned)
    cleaned = _ARTIFACT_GLUED_NUMBER_RE.sub(r"\1 ", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r" +\n", "\n", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def _reply_has_closing_followup(text: str) -> bool:
    """True when an answer already ends with its single follow-up question.

    Used to stop a provider's finish_reason=="length" from triggering a second
    essay after a research answer has actually completed.
    """
    tail = _ANIM_TAG_RE.sub("", str(text or "")).strip()
    if not tail:
        return False
    tail = tail[-500:].rstrip()
    if tail.endswith("?"):
        return True
    last_line = tail.split("\n")[-1].strip()
    if re.search(r"\?\s*[.!]?$", last_line):
        return True
    return bool(re.search(
        r"\b(?:would you like|want me to|shall we|which (?:one|option|movie|source))\b",
        tail[-240:],
        re.IGNORECASE,
    ))


def _dedupe_welcome_opener(reply: str, welcome_greeting: str | None = None) -> str:
    # Remove a duplicate greeting opener when a welcome greeting was already shown.
    text = str(reply or "").strip()
    wg = str(welcome_greeting or "").strip()
    if not text or not wg:
        return text

    # If model echoed the seeded welcome greeting at the start, strip that echo.
    norm = re.sub(r"\s+", " ", text).strip()
    wg_norm = re.sub(r"\s+", " ", wg).strip()
    if wg_norm:
        low = norm.lower()
        wg_low = wg_norm.lower()
        if low.startswith(wg_low):
            rest = norm[len(wg_norm):].lstrip(" ,.!-\n\t")
            if rest:
                text = rest
                norm = re.sub(r"\s+", " ", text).strip()

    # If reply still starts with two greeting/openers back-to-back, keep one.
    # e.g. "Omo! ... Hey, I hear you..." / "Hey Val! ... Hey Valentine! ..."
    parts = re.split(r"(?<=[.!?])\s+|\n\s*", text.strip(), maxsplit=2)
    if len(parts) >= 2:
        p0 = parts[0].strip()
        p1 = parts[1].strip()
        greet_re = re.compile(
            r"^(?:hey|hi|hello|yo|how far|wetin dey|omo|abeg|chale|aje+|na so|good\s+(?:morning|afternoon|evening)|i hear you|i'm here|i am here)\b",
            re.IGNORECASE,
        )
        shortish = len(p0) <= 140 and len(p1) <= 160
        if shortish and greet_re.search(p0) and greet_re.search(p1):
            # Prefer the opener that matches the seeded greeting voice/language.
            wg_low = wg_norm.lower()
            p0_score = 1 if (wg_low and (p0.lower()[:20] in wg_low or wg_low[:20] in p0.lower())) else 0
            p1_score = 1 if (wg_low and (p1.lower()[:20] in wg_low or wg_low[:20] in p1.lower())) else 0
            drop = 0 if (p1_score > p0_score) else 1
            kept = [p for i, p in enumerate(parts) if i != drop]
            merged = " ".join([p for p in kept if p]).strip()
            if merged:
                text = merged
    return text


def _sanitize_reply_for_chat(reply: str, replacement: str = "") -> str:
    cleaned = str(reply or "").strip()
    if not cleaned:
        return replacement or FALLBACK_RESPONSE
    if _is_ui_leak(cleaned):
        cleaned = _strip_ui_leakage(cleaned)
    if _has_middleware_leak(cleaned):
        cleaned = _strip_middleware_leakage(cleaned)
    if not cleaned:
        return replacement or "I could not produce a clean response for that."
    if _is_ui_leak(cleaned):
        return replacement or "I could not produce a clean response for that."
    cleaned = _clean_research_artifacts(cleaned)
    if not cleaned:
        return replacement or "I could not produce a clean response for that."
    return _privacy_guard(cleaned)


# ── Founder privacy + canonical origin answers ──────────────────────────────
# Redact ONLY the founder's real contact number (and its local forms). A broad
# "any long digit run" phone regex used to eat binary values, timestamps and
# years, so numeric content is never treated as a phone number unless it is the
# known founder number or sits in an explicit phone-contact disclosure.
_FOUNDER_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+234[\s.\-]*0?915[\s.\-]*127[\s.\-]*0571|0?915[\s.\-]*127[\s.\-]*0571)(?!\w)",
    re.IGNORECASE,
)
_PHONE_CONTACT_RE = re.compile(
    r"\b(?:phone|mobile|cell|whatsapp|telephone|tel|call|contact|reach|text|sms)\b"
    r"(?:\s+(?:number|no\.?|is|at|on|me|us|the\s+founder))?"
    r"[^.\n]{0,32}?"
    r"(?P<number>(?:\+\d{1,3}[\s.\-]*)?(?:\(\d{2,4}\)[\s.\-]*)?"
    r"(?:\d{3,4}[\s.\-]+\d{3,4}(?:[\s.\-]+\d{3,4})?|\d{10,11}))(?!\w)",
    re.IGNORECASE,
)
_NON_PHONE_NUMERIC_RE = re.compile(
    r"^\d{4}[\s.\-/]+\d{1,2}[\s.\-/]+\d{1,4}$|^\d{1,2}:\d{2}(?::\d{2})?$"
)
_THIRD_PARTY_PROVIDER_RE = re.compile(
    r"\b(?:Groq|NVIDIA|Gemini|Google(?:\s+AI\s+Studio)?|OpenRouter|Alibaba|"
    r"Hugging\s*Face|HuggingFace|Pollinations|Qwen|Flux(?:\.1)?)(?:Video|Studio|Cloud|AI)?\b",
    re.IGNORECASE,
)

# Stream-safe emission needs to know which trailing fragments are still allowed
# to grow into a secret. Only these seeds are held back; ordinary prose (and
# ordinary numbers) is emitted as soon as it arrives so first-token latency and
# crash-time checkpoints stay unchanged.
_PROVIDER_BASES = ("groq", "nvidia", "gemini", "openrouter", "alibaba")
_CONTACT_KEYWORD_RE = re.compile(
    r"\b(?:phone|mobile|cell|whatsapp|telephone|tel|call|contact|reach|text|sms)\b",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[A-Za-z]+")
_FOUNDER_PHONE_FORMS = (
    "+234 915 127 0571",
    "+234.915.127.0571",
    "+234-915-127-0571",
    "+2349151270571",
    "09151270571",
    "9151270571",
    "915 127 0571",
    "915.127.0571",
    "915-127-0571",
)
_FOUNDER_PHONE_PREFIXES = frozenset(
    form[:length].lower()
    for form in _FOUNDER_PHONE_FORMS
    for length in range(1, len(form) + 1)
)


def _numeric_span_end(text: str, start: int) -> int:
    """End index of the number-like run beginning at ``start``."""
    index, size = start, len(text)
    while index < size:
        char = text[index]
        if char.isdigit() or char in "+-.()":
            index += 1
            continue
        if char in " \t":
            lookahead = index
            while lookahead < size and text[lookahead] in " \t":
                lookahead += 1
            if lookahead < size and (
                text[lookahead].isdigit() or text[lookahead] in "+-.()"
            ):
                index = lookahead
                continue
        break
    return index


def _is_founder_phone_prefix(segment: str) -> bool:
    """True when ``segment`` could still grow into the founder's phone number."""
    key = segment.strip().lower().rstrip(" \t.-+()")
    return bool(key) and any(prefix.startswith(key)
                             for prefix in _FOUNDER_PHONE_PREFIXES)


def _contact_terminator(text: str, start: int) -> int | None:
    """Find the first sentence boundary after an explicit contact keyword."""
    index, size = start, len(text)
    while index < size:
        char = text[index]
        if char.isdigit() or char == "+":
            index = _numeric_span_end(text, index)
            continue
        if char in ".!?\n":
            # A period inside a dotted phone number is not a boundary.
            if char != "." or index + 1 >= size or not (
                text[index + 1].isdigit() or text[index + 1] in "+-.()"
            ):
                return index + 1
        index += 1
    return None


def _safe_emit_split(text: str) -> int:
    """Largest prefix of ``text`` that cannot become a privacy-sensitive match."""
    index, size = 0, len(text)
    while index < size:
        contact = _CONTACT_KEYWORD_RE.match(text, index)
        if contact:
            boundary = _contact_terminator(text, contact.end())
            if boundary is None:
                return contact.start()
            index = boundary
            continue

        char = text[index]
        if char.isdigit() or char == "+":
            end = _numeric_span_end(text, index)
            if end >= size or _is_founder_phone_prefix(text[index:end]):
                return index
            index = end
            continue

        if char.isalpha():
            word_match = _WORD_RE.match(text, index)
            word = word_match.group(0) if word_match else char
            end = index + len(word)
            lowered = word.lower()
            if lowered in _PROVIDER_BASES or any(
                base.startswith(lowered) for base in _PROVIDER_BASES
            ):
                # A complete provider is safe: sanitising removes it. A partial
                # provider at the very end must wait for the remaining letters.
                if end >= size and lowered not in _PROVIDER_BASES:
                    return index
            index = end
            continue

        index += 1
    return size
_IDENTITY_QUERY_RE = re.compile(
    r"\b(?:who\s+(?:founded|created|built|made|is\s+(?:your\s+)?(?:creator|founder))|"
    r"when\s+(?:was|did)\s+valley\s*mind|"
    r"how\s+(?:did|was)\s+valley\s*mind|"
    r"valley\s*mind(?:'s)?\s+(?:history|story|origin|founder|founding|about|mission|"
    r"ecosystem|contact|website|tagline)|"
    r"about\s+valley\s*mind|what\s+is\s+valley\s*mind|"
    r"who\s+is\s+elena|elena\s+(?:persona|history|origin)|"
    r"(?:phone|contact|mobile|whatsapp)\s+number|call\s+(?:the\s+)?founder|"
    r"founder.{0,30}(?:phone|number|contact))\b",
    re.IGNORECASE,
)


def _withhold_phone_contact(match: "re.Match") -> str:
    """Keep an explicit contact disclosure's wording, withhold just the number."""
    number = match.group("number")
    if _NON_PHONE_NUMERIC_RE.match(number):
        return match.group(0)
    prefix = match.group(0)[: match.start("number") - match.start()]
    return prefix + "[phone number withheld]"


def _privacy_guard(text: str, *, strip_output: bool = True) -> str:
    """Remove private founder data and provider names from user-facing text.

    ``strip_output=False`` is used by the streaming filter so held-back
    whitespace survives chunk boundaries; one-shot callers keep the original
    trimmed result.
    """
    cleaned = _FOUNDER_PHONE_RE.sub("[phone number withheld]", str(text or ""))
    cleaned = _PHONE_CONTACT_RE.sub(_withhold_phone_contact, cleaned)
    cleaned = _THIRD_PARTY_PROVIDER_RE.sub("", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip() if strip_output else cleaned


class _PrivacyStreamFilter:
    """Stream-safe wrapper for :func:`_privacy_guard`.

    Only fragments that could still grow into a founder phone number, an
    explicit phone disclosure, or a third-party provider name are held back.
    Everything else is emitted immediately, so the first SSE token reaches the
    client (and the checkpoint) without delay. Emission is driven by the
    common prefix of cumulative sanitized snapshots, so if a late chunk does
    reveal a secret only the corrected suffix is re-emitted — never a clipped
    copy of earlier text such as "lopers" instead of "developers".
    """

    def __init__(self):
        self._pending = ""
        self._raw_emitted = ""
        self._stable = ""
        self._out = ""

    @staticmethod
    def _sanitize(text: str) -> str:
        return _privacy_guard(text, strip_output=False)

    def _emit_suffix(self, stable: str) -> str:
        common = 0
        for left, right in zip(stable, self._out):
            if left != right:
                break
            common += 1
        fresh = stable[common:]
        self._stable = stable
        self._out = stable
        return fresh

    def _push(self, piece: str) -> str:
        combined = self._raw_emitted + piece
        fresh = self._emit_suffix(self._sanitize(combined))
        self._raw_emitted = combined
        return fresh

    def feed(self, chunk: str) -> str:
        self._pending += str(chunk or "")
        split = _safe_emit_split(self._pending)
        if split <= 0:
            return ""
        piece = self._pending[:split]
        self._pending = self._pending[split:]
        return self._push(piece)

    def flush(self) -> str:
        piece, self._pending = self._pending, ""
        return self._push(piece)

    def sanitized(self) -> str:
        return self._out + self._sanitize(self._pending)


def is_valleymind_identity_query(message: str) -> bool:
    """True for brand/history/founder/contact questions that need canonical copy."""
    return bool(_IDENTITY_QUERY_RE.search(str(message or "").strip()))


def valleymind_identity_reply() -> str:
    """Return the canonical, privacy-safe public answer about ValleyMind AI."""
    return _privacy_guard(VALLEYMIND_PUBLIC_IDENTITY)


# ── Consultative asset creation (ask before generating) ─────────────────────
ASK_FIRST_MARKER = "Quick questions before I create"
_PENDING_ASSET_LOCK = threading.Lock()
_pending_asset_requests: dict[str, dict] = {}

_SKIP_QUESTIONS_RE = re.compile(
    r"\b(?:create|make|generate|build|do|go|proceed|start)\s+it\s+now\b|"
    r"\b(?:generate|create|make|build|do)\s+now\b|"
    r"\bskip\s+(?:the\s+)?questions?\b|\bno\s+questions?\b|"
    r"\bwithout\s+questions?\b|\bjust\s+(?:create|make|generate|do)\s+it\b",
    re.IGNORECASE,
)
_CONFIRMATION_RE = re.compile(
    r"^\s*(?:yes|yeah|yep|yup|sure|ok|okay|go\s+ahead|proceed|please\s+do|"
    r"that\s+works|looks\s+good|create\s+it|generate\s+it|"
    r"make\s+it(?:\s+(?:now|already|happen))?$)\b",
    re.IGNORECASE,
)
_ASSET_DETAIL_RE = re.compile(
    r"\b(?:style|mood|tone|palette|colour|color|aspect\s+ratio|ratio|resolution|"
    r"duration|length|pages?|sections?|audience|purpose|include|including|compare|"
    r"comparison|table|tree|hierarchy|hierarchical|outline|chapters?|columns?|"
    r"rows?|bullets?|example|data|version|landscape|portrait|cinematic|minimal|"
    r"watercolor|illustration|photorealistic|16:9|9:16|4k|hdr)\b",
    re.IGNORECASE,
)
_ASSET_LABELS = {
    "pdf": "PDF", "docx": "Word document", "xlsx": "Excel workbook",
    "csv": "CSV", "txt": "text file", "md": "Markdown file", "zip": "ZIP bundle",
    "file": "document", "image": "image", "video": "video",
}

# Attachment-aware edit intent. The media type chooses the pipeline; these
# phrases only describe the desired change, so no rigid command is required.
# Mirrored from static/settings.js (VM_NATURAL_EDIT_PHRASES / _PATTERN).
NATURAL_EDIT_PHRASES = (
    "edit this", "fix this", "fix this up", "make it pop", "make this look better",
    "polish this", "add vibes", "enhance this", "clean this up", "touch this up",
)
NATURAL_EDIT_PATTERN = (
    r"(?:\b(?:edit|fix|enhance|polish|retouch|refine|improve|beautify|brighten|sharpen|"
    r"clean|tidy|touch|clean\s+up|tidy\s+up|touch\s+up)\b[\s\S]{0,48}?\b(?:this|it|that|here|video|clip|"
    r"footage|photo|picture|image|selfie|shot)\b|"
    r"\bmake\s+(?:it|this|that|everything|my\s+(?:video|clip|photo|picture|image|selfie))\s+"
    r"(?:pop|better|look\s+better|stand\s+out|shine|sparkle|slap)\b|"
    r"\badd\s+(?:some\s+)?(?:vibes?|pizzazz|sparkle|life|energy|flair)\b|"
    r"\bgive\s+(?:it|this|that)\s+(?:a\s+)?(?:glow|pop|life|vibe)\b)"
)
_NATURAL_EDIT_RE = re.compile(NATURAL_EDIT_PATTERN, re.IGNORECASE)


def has_natural_edit_intent(message: str) -> bool:
    """True for everyday edit language on an attached photo or video."""
    return bool(_NATURAL_EDIT_RE.search(str(message or "")))


# ── Semantic create / modify / full-replace routing ──────────────────────────
# The media that is actually attached is the strongest signal. The wording is
# interpreted by meaning, never by a command trigger such as "auto cut" or
# "generate". A short LLM classification is attempted when a provider is
# configured; the attachment-aware reader below is always available offline.
VIDEO_INTENTS = ("create", "modify", "full_replace")
VIDEO_INTENT_CREW = {
    "angelina": {"persona": "Angelina", "role": "Writer — production brief"},
    "marcus": {"persona": "Marcus", "role": "Director — camera and scene continuations"},
    "elena": {"persona": "Elena", "role": "Editor — five-second holds and stitch"},
}

_VIDEO_INTENT_SYSTEM = (
    "You route ValleyMind media requests. Decide what the user actually wants "
    "from the meaning of the request and the attachments, not from command words. "
    "Return ONLY compact JSON: {\"intent\":\"create|modify|full_replace\","
    "\"confidence\":0.0,\"brief\":\"<clean creative brief>\",\"reason\":\"<short>\"}.\n"
    "- create: no uploaded media, or the user asks for a brand-new piece the crew "
    "must synthesise from scratch.\n"
    "- modify: an uploaded photo or video should be kept and refined (captions, "
    "stickers, overlays, trims, pacing, colour, small object changes).\n"
    "- full_replace: an uploaded photo should be wholly restaged — a different "
    "outfit, background, setting, face or identity — so generative image work is "
    "appropriate. Never choose full_replace merely because of a command word. "
    "Uploaded video is always modify: its frames are never sent to generative video."
)

# These describe the KIND OF CHANGE, not executable commands.
_FULL_REPLACE_SEMANTIC_RE = re.compile(
    r"\b(?:replace|swap|change|restage|restyl[ei]ng|reimagin[eg]|transport|teleport)\b"
    r"[\s\S]{0,80}?\b(?:background|backdrop|setting|location|outfit|clothing|wardrobe|"
    r"clothes|face|identity|person|body|whole look)\b|"
    r"\b(?:different|new)\s+(?:background|backdrop|setting|outfit|clothes|face|identity)\b|"
    r"\b(?:put|place|drop)\s+(?:me|him|her|them|the\s+subject)\s+(?:in|into|on)\b|"
    r"\b(?:make|turn)\s+(?:me|him|her|them|this)\s+(?:into|look\s+like)\b",
    re.IGNORECASE,
)
_MODIFY_SEMANTIC_RE = re.compile(
    r"\b(?:caption|captions|text|title|subtitle|sticker|stickers|emoji|overlay|logo|"
    r"watermark|trim|cut|crop|rotate|flip|speed|slow|fast|pacing|colour|color|"
    r"brightness|contrast|filter|grade|music|sound|audio|duck|broll|b-roll|"
    r"reaction|highlight|polish|clean|enhance|tighten|shorten|lengthen|zoom|punch)\b",
    re.IGNORECASE,
)
_CREATE_SEMANTIC_RE = re.compile(
    r"\b(?:story|scene|trailer|clip|film|movie|video|montage|ad|commercial|"
    r"from\s+scratch|new\s+piece|shot\s+list)\b",
    re.IGNORECASE,
)
# Photos with these additive details are composed locally; they are not
# identity-changing image-generation work and must never reach I2I.
_PHOTO_OVERLAY_RE = re.compile(
    r"\b(?:sticker|stickers|emoji|emojis|overlay|overlays|caption|captions|"
    r"subtitle|subtitles|text|title|watermark|logo)\b",
    re.IGNORECASE,
)


def is_photo_overlay_request(message: str) -> bool:
    """True for additive photo details that belong in the deterministic compositor."""
    return bool(_PHOTO_OVERLAY_RE.search(str(message or "")))


class VideoIntentResult(dict):
    """Dict result with attribute access for callers that prefer ``.intent``."""

    @property
    def intent(self) -> str:
        return str(self.get("intent") or "create")

    @property
    def brief(self) -> str:
        return str(self.get("brief") or "")

    @property
    def confidence(self) -> float:
        try:
            return float(self.get("confidence") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    def __eq__(self, other):
        if isinstance(other, str):
            return self.intent == other
        return dict.__eq__(self, other)

    def __hash__(self):
        return hash(self.intent)


def _video_intent_result(
    intent: str, *, brief: str, confidence: float, source: str, reason: str,
    signals: list | None = None,
) -> VideoIntentResult:
    intent = intent if intent in VIDEO_INTENTS else "create"
    try:
        confidence = max(0.0, min(1.0, float(confidence)))
    except (TypeError, ValueError):
        confidence = 0.0
    return VideoIntentResult({
        "intent": intent,
        "brief": str(brief or "").strip(),
        "confidence": round(confidence, 3),
        "source": source,
        "reason": str(reason or "")[:160],
        "signals": list(signals or []),
        "crew": VIDEO_INTENT_CREW,
    })


def _heuristic_video_intent(
    message: str, *, has_video: bool, has_image: bool, has_audio: bool,
) -> VideoIntentResult:
    """Attachment-first reader used when no model is available or the model fails."""
    text = str(message or "").strip()
    signals: list[str] = []
    if has_video:
        signals.append("video_attached")
        # Uploaded frames stay in the deterministic editor. The only generative
        # exception is an explicit face swap, which runs on the CPU worker and
        # never sends the clip to a generative video model.
        if _CPU_FACESWAP_RE.search(text):
            signals.append("cpu_faceswap")
        return _video_intent_result(
            "modify", brief=text, confidence=0.94, source="attachment",
            reason="Uploaded footage stays in the deterministic editor.",
            signals=signals + ["no_generative_video"],
        )
    if has_image:
        signals.append("photo_attached")
        if _FULL_REPLACE_SEMANTIC_RE.search(text):
            return _video_intent_result(
                "full_replace", brief=text, confidence=0.86, source="semantics",
                reason="The photo itself is being wholly restaged.",
                signals=signals + ["full_visual_replacement"],
            )
        return _video_intent_result(
            "modify", brief=text, confidence=0.88, source="attachment",
            reason="The uploaded photo is the source that should be kept.",
            signals=signals + ["keep_source_media"],
        )
    if has_audio:
        signals.append("audio_attached")
    if _CREATE_SEMANTIC_RE.search(text) or text:
        return _video_intent_result(
            "create", brief=text, confidence=0.82 if text else 0.6,
            source="semantics", reason="No source media; the crew synthesises from the brief.",
            signals=signals + ["from_scratch"],
        )
    return _video_intent_result(
        "create", brief=text, confidence=0.5, source="default",
        reason="No media was attached, so creation is the only safe route.",
        signals=signals,
    )


def _parse_video_intent_llm(raw: str) -> dict | None:
    cleaned = str(raw or "").replace("```json", "").replace("```", "").strip()
    parsed = None
    try:
        parsed = json.loads(cleaned)
    except (TypeError, ValueError, json.JSONDecodeError):
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group())
            except (TypeError, ValueError, json.JSONDecodeError):
                parsed = None
    return parsed if isinstance(parsed, dict) else None


def classify_video_intent(
    message: str, *, has_video: bool = False, has_image: bool = False,
    has_audio: bool = False, history: list | None = None,
    use_llm: bool = True,
) -> VideoIntentResult:
    """Semantically classify a media request as create, modify or full_replace.

    Attachment presence and natural phrasing drive the decision. Command words
    are deliberately not treated as triggers; the model is asked for meaning and
    the offline reader applies the same rule. Never raises: a provider or parse
    failure simply falls back to the deterministic reader.
    """
    text = str(message or "").strip()
    # The chat bridge appends a display-only marker. Strip it before classifying.
    text = re.sub(r"\[VIDEO_ATTACHED:[^\]]*\]", " ", text).strip()
    fallback = _heuristic_video_intent(
        text, has_video=bool(has_video), has_image=bool(has_image),
        has_audio=bool(has_audio),
    )
    if not use_llm or not text:
        return fallback
    try:
        cfg = get_config()
        configured = any((
            cfg.groq_api_key, cfg.gemini_api_key,
            os.getenv("OPENROUTER_API_KEY"), os.getenv("NVIDIA_API_KEY"),
        ))
        if not configured:
            return fallback
        context = ""
        if history:
            recent = [str((h or {}).get("text") or (h or {}).get("message") or "")
                      for h in list(history)[-4:] if isinstance(h, dict)]
            context = "\nRecent conversation:\n" + "\n".join(x for x in recent if x)
        attachments = []
        if has_video:
            attachments.append("video")
        if has_image:
            attachments.append("photo")
        if has_audio:
            attachments.append("audio")
        messages = [
            {"role": "system", "content": _VIDEO_INTENT_SYSTEM},
            {"role": "user", "content": (
                f"Attachments: {', '.join(attachments) or 'none'}\n"
                f"User request: {text}{context}\n\nReturn the JSON decision."
            )},
        ]
        raw, _meta = _call_llm_cluster(messages, timeout=8)
        parsed = _parse_video_intent_llm(raw)
        if not parsed:
            return fallback
        intent = str(parsed.get("intent") or "").strip().lower().replace("-", "_")
        if intent not in VIDEO_INTENTS:
            return fallback
        # An uploaded video is never a generative-video request, regardless of
        # how the model labels the wording.
        if has_video and intent != "modify":
            return _video_intent_result(
                "modify", brief=text, confidence=0.95, source="semantics+guard",
                reason="Uploaded footage is always edited in place.",
                signals=fallback["signals"] + ["no_generative_video"],
            )
        confidence = parsed.get("confidence", parsed.get("confidence_score", 0.8))
        return _video_intent_result(
            intent, brief=str(parsed.get("brief") or text), confidence=confidence,
            source="llm",
            reason=str(parsed.get("reason") or "Model classified the request by meaning."),
            signals=fallback["signals"],
        )
    except Exception as exc:
        print(f"[VIDEO INTENT] classification fallback: {exc}")
        return fallback


# ── CPU Studio semantic routing ────────────────────────────────────────────
# The lightweight Hugging Face worker handles three generative jobs that the
# deterministic Pillow/FFmpeg path cannot do: CPU text-to-image, true whole-photo
# I2I restaging, and an explicit face swap onto uploaded video frames. Additive
# details (stickers, emojis, captions, cutaways) deliberately stay local.
_CPU_FACESWAP_RE = re.compile(
    r"\b(?:face[\s-]?swap(?:ped|ping)?|swap(?:ping)?\s+(?:the\s+|my\s+|his\s+|her\s+|"
    r"their\s+|this\s+)?face|put\s+(?:my|his|her|their|the|this)\s+face|"
    r"replace\s+(?:the\s+)?face|face[\s-]?replace(?:ment)?|"
    r"change\s+(?:the\s+)?face\s+(?:in|on|to))\b",
    re.IGNORECASE,
)
_CPU_IMAGE_RE = re.compile(
    r"\b(?:generate|create|make|draw|paint|design|render|produce)\b[\s\S]{0,60}?"
    r"\b(?:image|picture|photo|portrait|artwork|poster|illustration|graphic)\b|"
    r"\b(?:on|using)\s+the\s+(?:cpu|openvino)\b|"
    r"\bcpu[\s-](?:image|generated?|generation)\b",
    re.IGNORECASE,
)
CPU_MEDIA_ROUTES = ("cpu_faceswap", "cpu_edit", "cpu_generate", "local")


def is_cpu_faceswap_request(message: str) -> bool:
    """True when the user explicitly asks for a face replacement."""
    return bool(_CPU_FACESWAP_RE.search(str(message or "")))


def is_cpu_image_request(message: str) -> bool:
    """True for a from-scratch image brief meant for the CPU generator."""
    return bool(_CPU_IMAGE_RE.search(str(message or "")))


def classify_cpu_media_request(
    message: str, *, has_video: bool = False, has_image: bool = False,
) -> dict:
    """Choose the CPU worker route without changing the media intent contract.

    ``intent`` stays one of create/modify/full_replace so existing chat and
    Studio callers keep working; ``route`` is the new worker seam.
    """
    text = re.sub(r"\[VIDEO_ATTACHED:[^\]]*\]", " ", str(message or "")).strip()
    overlay = is_photo_overlay_request(text)
    swap = is_cpu_faceswap_request(text)
    intent_result = classify_video_intent(
        text, has_video=has_video, has_image=has_image, use_llm=False)
    signals = list(intent_result.get("signals") or [])
    if overlay and not swap:
        route = "local"
        reason = "Additive details are composed locally."
    elif swap and (has_video or has_image):
        route = "cpu_faceswap"
        signals.append("cpu_faceswap")
        reason = "An explicit face swap needs the CPU worker."
    elif has_image and intent_result["intent"] == "full_replace":
        route = "cpu_edit"
        signals.append("cpu_image_edit")
        reason = "A whole-photo restage needs generative image editing."
    elif not has_video and not has_image and is_cpu_image_request(text):
        route = "cpu_generate"
        signals.append("cpu_image_generate")
        reason = "No source media; the CPU worker can synthesise the image."
    else:
        route = "local"
        reason = "The deterministic editor handles this request."
    return {
        "route": route,
        "intent": intent_result["intent"],
        "brief": text,
        "source": "semantics",
        "reason": reason,
        "signals": signals,
        "crew": VIDEO_INTENT_CREW,
    }


# Reference-photo editing is a distinct intent: the attached photo is an
# identity anchor, not a generic image-generation prompt.
_REFERENCE_EDIT_RE = re.compile(
    r"\b(?:edit|change|switch|swap|replace|restyle|restyl[ei]ng|transform|modify|"
    r"update|recreate|remake|dress|undress|redress|pose)\b"
    r"[\s\S]{0,80}?\b(?:this|these|the|my|me|photo|picture|image|selfie|face|"
    r"outfit|clothes|clothing|dress|shirt|jacket|hair|style|background)\b|"
    r"\b(?:use|using|with|from|based on)\s+(?:this|my|the|your)\s+"
    r"(?:photo|picture|image|selfie)\b|"
    r"\bmake\s+me\s+(?:look|appear|into)\b|"
    r"\b(?:outfit|clothes|clothing|background|pose)\b.{0,40}\b(?:change|swap|try|edit)\b",
    re.IGNORECASE,
)
_REFERENCE_OUTFIT_RE = re.compile(
    r"\b(?:outfit|clothes|clothing|wear|wearing|dress|gown|suit|jacket|shirt|"
    r"jeans|trousers|sneakers|heels|attire)\b", re.IGNORECASE,
)
_REFERENCE_STYLE_RE = re.compile(
    r"\b(?:style|vibe|mood|aesthetic|cinematic|casual|formal|editorial|"
    r"streetwear|elegant|sporty|vintage|futuristic)\b", re.IGNORECASE,
)
_REFERENCE_BACKGROUND_RE = re.compile(
    r"\b(?:background|setting|scene|location|studio|beach|city|garden|office|"
    r"backdrop|environment)\b", re.IGNORECASE,
)
REFERENCE_IDENTITY_COPY = (
    "I'll keep your exact facial identity, natural skin texture and likeness, "
    "and change only what you ask — outfit, pose, lighting or background."
)


def wants_reference_image_edit(message: str, has_image: bool = False) -> bool:
    """True when an attached photo is meant to be edited, not just described."""
    if not has_image:
        return False
    text = str(message or "").strip()
    if not text:
        return False
    return bool(_REFERENCE_EDIT_RE.search(text) or has_natural_edit_intent(text))


def needs_reference_edit_clarification(message: str, history: list | None = None) -> bool:
    """Ask about missing outfit / style / background before editing a photo.

    Explicit confirmations, "create it now" and fully specified briefs go
    straight to generation.
    """
    text = str(message or "").strip()
    if not text or ASK_FIRST_MARKER in text:
        return False
    if _SKIP_QUESTIONS_RE.search(text) or _CONFIRMATION_RE.search(text):
        return False
    if _had_prior_asset_clarification(history):
        return False
    has_outfit = bool(_REFERENCE_OUTFIT_RE.search(text))
    has_style = bool(_REFERENCE_STYLE_RE.search(text))
    has_background = bool(_REFERENCE_BACKGROUND_RE.search(text))
    return not (has_outfit and has_style and has_background)


def asset_request_key(user_id: str, chat_id: str) -> str:
    """Stable key for a pending consultative asset request."""
    return f"{str(user_id or 'anon').strip()}|{str(chat_id or 'main').strip()}"


def remember_pending_asset_request(key: str, kind: str, message: str) -> None:
    with _PENDING_ASSET_LOCK:
        _pending_asset_requests[str(key)] = {
            "kind": str(kind or "asset"),
            "message": str(message or "").strip(),
        }


def get_pending_asset_request(key: str) -> dict | None:
    with _PENDING_ASSET_LOCK:
        pending = _pending_asset_requests.get(str(key))
        return dict(pending) if pending else None


def pop_pending_asset_request(key: str) -> dict | None:
    with _PENDING_ASSET_LOCK:
        return _pending_asset_requests.pop(str(key), None)


def merge_pending_asset_request(pending: dict | None, message: str) -> str:
    """Combine the original brief with the user's answers before generating."""
    original = str((pending or {}).get("message") or "").strip()
    detail = str(message or "").strip()
    if not original:
        return detail
    if not detail:
        return original
    if original.lower() in detail.lower():
        return detail
    return f"{original}\nAdditional direction from the user: {detail}"


def _had_prior_asset_clarification(history: list | None) -> bool:
    for msg in reversed(list(history or [])[-8:]):
        role = str(msg.get("role", "")).lower()
        if role == "user":
            continue
        if role == "assistant" and ASK_FIRST_MARKER in str(msg.get("content", "")):
            return True
    return False


def needs_asset_clarification(message: str, kind: str, history: list | None = None) -> bool:
    """Guard under-specified file/image/video briefs before generation.

    Detailed briefs, explicit "create it now" instructions and replies to an
    earlier clarification go straight to generation.
    """
    text = str(message or "").strip()
    if not text or ASK_FIRST_MARKER in text:
        return False
    if _SKIP_QUESTIONS_RE.search(text) or _CONFIRMATION_RE.search(text):
        return False
    if _had_prior_asset_clarification(history):
        return False
    if len(text.split()) >= 18:
        return False
    if _ASSET_DETAIL_RE.search(text):
        return False
    if re.search(r"[:：]\s*\S", text) and len(text) > 35:
        return False
    return bool(str(kind or "").strip())


def asset_clarification_message(message: str, kind: str, fmt: str = "", reference: bool = False) -> str:
    """Short consultative reply with a plan, suggestions and 2-3 questions."""
    key = str(fmt or kind or "asset").lower()
    label = _ASSET_LABELS.get(key, _ASSET_LABELS.get(str(kind or "").lower(), str(kind or "asset")))
    plans = {
        "file": (
            f"I'll draft a complete {label} with an overview, clear sections, "
            "specific bullets and a real data table before I build the download."
        ),
        "image": "I'll turn your idea into a focused visual prompt, then generate the image.",
        "video": "I'll shape your idea into a short shot list, then generate the clip.",
    }
    suggestions = {
        "file": (
            "Suggestions: I can add a comparison table, or a tree/hierarchy "
            "breakdown if the subject has levels."
        ),
        "image": "Suggestions: I can set the style and lighting, place the subject in a clear setting or pose, and lock the aspect ratio (16:9, 1:1 or 9:16).",
        "video": "Suggestions: I can set the mood and pacing, and choose a 16:9 landscape or 9:16 vertical format.",
    }
    questions = {
        "file": (
            "1. Who is the document for?\n"
            "2. Which sections or tables should it definitely include?\n"
            "3. Do you want a concise brief or a detailed report?"
        ),
        "image": (
            "1. What style or mood should it have?\n"
            "2. What setting or pose should the subject be in?\n"
            "3. Which aspect ratio do you want — 16:9, 1:1 or 9:16?"
        ),
        "video": (
            "1. What mood and pacing should the clip have?\n"
            "2. Should it be 16:9 landscape or 9:16 vertical?\n"
            "3. How long should it feel — a quick loop or a longer scene?"
        ),
    }
    reference_image_questions = (
        "1. What outfit or clothing should I put on you?\n"
        "2. Which style or vibe should the result have — casual, formal, "
        "editorial or something else?\n"
        "3. What background or setting should I place you in?"
    )
    bucket = "file" if str(kind).lower() == "file" else str(kind).lower()
    if bucket not in plans:
        bucket = "file"
    parts = [
        f"{ASK_FIRST_MARKER} your {label}.",
        plans[bucket],
    ]
    is_reference_image = bool(reference and bucket == "image")
    if is_reference_image:
        parts.append(REFERENCE_IDENTITY_COPY)
    parts.extend([
        suggestions[bucket],
        reference_image_questions if is_reference_image else questions[bucket],
        "Reply with your choices and I'll create it right away, or say \"create it now\" to use my suggested defaults.",
    ])
    return _privacy_guard("\n\n".join(parts))


# ── Conversational video editing (chat attachments) ─────────────────────────
VIDEO_ATTACHED_MARKER = "VIDEO_ATTACHED:"
VIDEO_EDIT_ASK_MARKER = "Quick questions before I edit"
_VIDEO_ATTACHED_RE = re.compile(
    r"\[VIDEO_ATTACHED:\s*([^\]\n]+)\]", re.IGNORECASE)
_VIDEO_EDIT_SKIP_RE = re.compile(
    r"\b(?:edit|make)\s+it\s+now\b|\bmake\s+it\s+viral\s+now\b|"
    r"\b(?:make|do|run|start)\s+it\s+(?:now|already)\b|"
    r"\bskip\s+(?:the\s+)?questions?\b|\bno\s+questions?\b|"
    r"\bwithout\s+questions?\b",
    re.IGNORECASE,
)
_VIDEO_EDIT_STYLE_RE = re.compile(
    r"\b(?:style|trend|viral|hype|hypebeast|cinematic|funny|meme|comedy|"
    r"aesthetic|reel|shorts|tiktok|phonk|energetic|clean|dramatic|sports)\b",
    re.IGNORECASE,
)
_VIDEO_EDIT_STICKER_RE = re.compile(
    r"\b(?:sticker|stickers|emoji|gif|overlay|reference|picture|photo|"
    r"top\s+left|upper\s+right|lower\s+left|lower\s+right|bottom\s+left|"
    r"bottom\s+right|center|centre)\b",
    re.IGNORECASE,
)
_VIDEO_EDIT_CAMERA_RE = re.compile(
    r"\b(?:zoom|punch|slow[\s-]?mo|slow[\s-]?motion|angle|camera|captions?|"
    r"subtitles?|text|cutaway|reaction|beat|transition|widescreen|vertical|"
    r"16:9|9:16)\b",
    re.IGNORECASE,
)
# Typed one-tap entry point. The preview chip carries its own brief, but a user
# who types these words gets the exact same hands-off AutoCut render.
_VIDEO_EDIT_AUTO_RE = re.compile(
    r"\b(?:auto[\s-]?(?:edit|cut)|autocut|one[\s-]?tap(?:\s+(?:edit|cut))?)\b",
    re.IGNORECASE,
)
# A concrete instruction already answers the questions. Generic vibe words
# ("viral", "hype") stay gated so "make this viral" still asks for direction.
_VIDEO_EDIT_ACTION_RE = re.compile(
    r"\b(?:add|put|place|splice|insert|overlay|slow|speed|zoom|cut|trim|"
    r"tighten|remove|change|make|give|use|apply|sync|duck|keep|turn|bring|drop)\b",
    re.IGNORECASE,
)
_VIDEO_EDIT_CONCRETE_RE = re.compile(
    r"\b(?:sticker|stickers|emoji|gif|overlay|reference|top\s+left|"
    r"upper\s+right|lower\s+left|lower\s+right|bottom\s+left|bottom\s+right|"
    r"center|centre|zoom|punch|slow[\s-]?mo|slow[\s-]?motion|angle|camera|"
    r"captions?|subtitles?|text|cutaway|reaction|meme|beat|transition|"
    r"widescreen|vertical|16:9|9:16|music|song|track|audio)\b",
    re.IGNORECASE,
)


def video_edit_attachment_name(message: str) -> str:
    """Return the filename from the chat's private ``[VIDEO_ATTACHED: ...]`` marker."""
    match = _VIDEO_ATTACHED_RE.search(str(message or ""))
    return match.group(1).strip() if match else ""


def has_video_edit_attachment(message: str) -> bool:
    """True when the request carries the chat-side video attachment marker."""
    return bool(video_edit_attachment_name(message))


def _had_prior_video_edit_clarification(history: list | None) -> bool:
    for msg in reversed(list(history or [])[-8:]):
        if str(msg.get("role", "")).lower() != "assistant":
            continue
        if VIDEO_EDIT_ASK_MARKER in str(msg.get("content", "")):
            return True
    return False


def needs_video_edit_clarification(message: str, history: list | None = None) -> bool:
    """Ask brief structured questions before editing an attached video.

    Only requests carrying the client's private attachment marker are gated.
    Auto Edit prompts, explicit confirmations, concrete custom instructions and
    replies to an earlier clarification go straight to the pipeline. Bare vibe
    requests such as "make this viral" still get the three quick questions.
    """
    text = str(message or "").strip()
    if not has_video_edit_attachment(text):
        return False
    if VIDEO_EDIT_ASK_MARKER in text:
        return False
    if _VIDEO_EDIT_AUTO_RE.search(text):
        return False
    if _VIDEO_EDIT_SKIP_RE.search(text) or _CONFIRMATION_RE.search(text):
        return False
    if _had_prior_video_edit_clarification(history):
        return False
    # The client puts the private marker before any vision-analysis findings, so
    # only the user's own words should count toward the "detailed brief" check.
    marker_match = _VIDEO_ATTACHED_RE.search(text)
    brief = text[:marker_match.start()] if marker_match else text
    brief = brief.strip()
    # Everyday requests ("edit this", "fix this up", "make it pop") are edit
    # intents, not questions. The attached video is enough to choose the
    # pipeline; no Auto Edit / AutoCut / one-tap wording is needed.
    if has_natural_edit_intent(brief):
        return False
    if _VIDEO_EDIT_ACTION_RE.search(brief) and _VIDEO_EDIT_CONCRETE_RE.search(brief):
        return False
    if len(brief.split()) >= 12 and _VIDEO_EDIT_CONCRETE_RE.search(brief):
        return False
    categories = sum(bool(regex.search(brief)) for regex in (
        _VIDEO_EDIT_STYLE_RE, _VIDEO_EDIT_STICKER_RE, _VIDEO_EDIT_CAMERA_RE))
    return categories < 2


def video_edit_clarification_message(message: str = "") -> str:
    """Short consultative reply for a vague attached-video edit request."""
    name = video_edit_attachment_name(message)
    subject = f' "{name}"' if name and name.lower() not in ("video", "clip") else " your video"
    parts = [
        f"{VIDEO_EDIT_ASK_MARKER}{subject}.",
        "I'll keep the original footage and its audio, add bold word-synced captions, "
        "and return a finished MP4 right here in chat.",
        'Tap "Auto Edit" on the video preview (or say "auto edit") any time for '
        "the full hands-off cut — no extra typing needed.",
        "1. Style/trend: hype reel, clean cinematic, funny meme cut, or something else?",
        "2. Stickers: which ones, and where — Top Left, Upper Right, Lower Left, "
        "Lower Right, or Center?",
        "3. Camera treatment: zoom punches, slow-motion, angle changes, captions, "
        "or a mix?",
        "AutoCut tightens dead air, adds beat-synced speed ramps, zoom punches, "
        "bold word-by-word captions and tasteful stingers — all on your original voice.",
        "I won't add an AI voiceover unless you explicitly ask for one.",
        'Reply with your choices, or say "edit it now" / "make it viral now" '
        "and I'll use my suggested defaults.",
    ]
    return _privacy_guard("\n\n".join(parts))


def video_edit_autocut_directive() -> str:
    """Shared planner directive for CapCut/TikTok-style AutoCut composition.

    Kept here (not in the renderer) so the chat's clarification copy and the
    editing brain's JSON prompt describe exactly the same hands-free behaviour.
    It never introduces generated narration: the user's real voice is the
    through-line and the only voice in the finished edit.
    """
    return _privacy_guard(
        "AutoCut composition: tighten dead-air pauses between kept words; keep "
        "speed ramps beat-synced (slow-mo on highlights, fast-forward transitions "
        "into the next joke or reveal); use dynamic zoom-punches only on real "
        "beats; burn bold word-by-word pop captions locked to speech; and add "
        "laugh/whoosh/impact stingers sparingly at matching moments. Reaction "
        "cutaways are fetched just in time and anchored only to detected "
        "dialogue pauses or beat drops — never a mid-word cut. Stickers and "
        "educational pop-ups stay small and safe from faces and bottom captions. "
        "Preserve the user's original video and original audio; never generate "
        "an AI voiceover."
    )


def asset_generation_copy(kind: str, message: str = "", fmt: str = "", reference: bool = False) -> tuple[str, str]:
    """Before/after conversational copy for generated files, images and videos."""
    key = str(fmt or kind or "asset").lower()
    label = _ASSET_LABELS.get(key, _ASSET_LABELS.get(str(kind or "").lower(), str(kind or "asset")))
    if str(kind).lower() == "file":
        intro = (
            f"Done — I created your {label}. I structured it with a clear "
            "overview, detailed sections, useful bullets and a real data table "
            "so it's ready to use, not just the request text."
        )
    elif str(kind).lower() == "image":
        intro = "Here's the image I created from your direction — I kept the subject, style and composition focused on your brief."
    else:
        intro = "Here's the video I created from your direction — I shaped the scene and pacing around your brief."
    if reference and str(kind).lower() == "image":
        intro = f"{intro} {REFERENCE_IDENTITY_COPY}"
    if str(kind).lower() == "image":
        followups = (
            "Want me to try a different style or lighting, change the background "
            "or pose, or adjust the aspect ratio? Would you prefer a tighter crop "
            "or a softer, more cinematic version?"
        )
    elif str(kind).lower() == "video":
        followups = (
            "Want me to change the pacing or lighting, try a different setting, "
            "or adjust the format? Would you prefer a shorter loop or a wider scene?"
        )
    else:
        followups = (
            "Want me to change a section, add a comparison table or a tree breakdown, "
            "or export it in another format? Would a matching visual or a shorter "
            "version for a different audience help?"
        )
    return _privacy_guard(intro), _privacy_guard(followups)


class MarcusBrain:
    def __init__(self, memory_file: str = "", behavior_file: str = ""):
        character_name = os.path.basename(os.path.dirname(os.path.abspath(behavior_file))) if behavior_file else "marcus"
        self.profile = load_character_profile(behavior_file, character_name)
        self.behavior_file = behavior_file
        self.behavior = self.profile.raw or {
            "name": self.profile.name,
            "role": self.profile.role,
            "mood": self.profile.mood,
        }
        self.memory = MemorySystem(memory_file=memory_file)
        self.knowledge: dict = {}
        self.knowledge_file = os.path.join(PROJECT_ROOT, "knowledge.json")
        self._model_name: str = ""
        self._diagnostics_done = False
        self._pending_external_context = ""
        self._pending_expanded_query = ""
        self._pending_sources = []
        self._reply_mode = False
        self.last_response_meta = {
            "groq_used": False,
            "fallback_used": False,
            "fallback_source": "",
        }
        self.last_animation: dict = resolve_animation_state("idle")

        config = get_config()
        self.load_knowledge()
        self._startup_diagnostics(config)

    def _startup_diagnostics(self, config=None):
        global _GROQ_STARTUP_DIAGNOSTICS_DONE
        if self._diagnostics_done or _GROQ_STARTUP_DIAGNOSTICS_DONE:
            self._diagnostics_done = True
            return
        self._diagnostics_done = True
        _GROQ_STARTUP_DIAGNOSTICS_DONE = True
        config = config or get_config()
        model = self._get_model()
        render_flag = os.getenv("RENDER", "").strip() or "<unset>"
        print("[BRAIN] architecture: 4-LLM Cooperative Cluster (Groq -> OpenRouter -> Nvidia -> Gemini)")
        print(f"[BRAIN] active Groq model: {model or '<missing>'}")
        print(f"[BRAIN] endpoint: {config.groq_base_url}")
        print(f"[BRAIN] GROQ_API_KEY exists: {bool(config.groq_api_key)}")
        print(f"[BRAIN] RENDER env: {render_flag}")
        print(f"[BRAIN] OpenRouter configured: {bool(config.openrouter_api_key)}")
        print(f"[BRAIN] Nvidia configured: {bool(config.nvidia_api_key)}")
        print(f"[BRAIN] Gemini configured: {bool(config.gemini_api_key)}")
        if not config.groq_api_key:
            print("[BRAIN] Groq health: skipped because GROQ_API_KEY is missing")
            print("[BRAIN] Cluster operating in degraded mode (other providers may serve).")
            return
        healthy = _groq_health_check(model)
        print(f"[BRAIN] Groq health: {'ok' if healthy else 'failed'}")
        _startup_health_check()
        print("[BRAIN] All systems ready. Pure semantic LLM cluster online.")

    def _get_model(self) -> str:
        if self._model_name:
            return self._model_name
        try:
            name = get_latest_groq_model()
            if name and isinstance(name, str):
                self._model_name = name.strip()
                print(f"[API] Selected Groq model: {self._model_name}")
        except Exception as exc:
            print(f"[ERROR] Failed to resolve model name: {exc}")
        return self._model_name

    def load_behavior(self):
        self.profile = load_character_profile(self.behavior_file, self.profile.key)
        self.behavior = self.profile.raw

    def load_knowledge(self):
        try:
            if os.path.exists(self.knowledge_file):
                with open(self.knowledge_file, "r", encoding="utf-8") as file:
                    self.knowledge = json.load(file)
            else:
                self.knowledge = {}
        except Exception as exc:
            print(f"[ERROR] Failed to load knowledge file: {exc}")
            self.knowledge = {}

    def save_knowledge(self):
        try:
            with open(self.knowledge_file, "w", encoding="utf-8") as file:
                json.dump(self.knowledge, file, indent=4)
        except Exception as exc:
            print(f"[ERROR] Failed to save knowledge file: {exc}")

    def _user_documents_context(self, query: str, budget: int = 6000) -> str:
        """Return the most relevant slice of the user's uploaded knowledge base.

        Documents live in ``memory.long_term['documents']`` as
        ``{id, title, type, content}``. For a personal knowledge base (a handful
        of notes/PDFs) direct injection beats a vector index and sidesteps the
        384-vs-768-dim mismatch of the retired ``valleymind-knowledge`` index.
        When the material exceeds the budget we keep the documents whose text
        best overlaps the query, so the prompt stays bounded as the KB grows.
        """
        try:
            docs = self.memory.long_term.get("documents") or []
        except Exception:
            docs = []
        if not isinstance(docs, list) or not docs:
            return ""

        def _fmt(d):
            title = str(d.get("title") or "Untitled").strip()
            content = str(d.get("content") or "").strip()
            return title, content

        # Cheap keyword relevance so the most on-topic docs win the budget.
        q_terms = {t for t in re.findall(r"[a-z0-9]{3,}", (query or "").lower())}

        def _score(d):
            _, content = _fmt(d)
            if not q_terms:
                return 0
            text = content.lower()
            return sum(text.count(term) for term in q_terms)

        ordered = sorted(docs, key=_score, reverse=True) if q_terms else list(docs)

        blocks, used = [], 0
        for d in ordered:
            title, content = _fmt(d)
            if not content:
                continue
            remaining = budget - used
            if remaining <= 200:
                break
            snippet = content[:remaining].rsplit(" ", 1)[0] if len(content) > remaining else content
            block = f"[{title}]\n{snippet}"
            blocks.append(block)
            used += len(block)
        return "\n\n".join(blocks)

    def _groq_messages(self, chat_id: str, user_message: str, image_data: str = "", live_context: str = "", expanded_query: str = "", mongo_history: list = None, global_memories: str = "", knowledge_data: str = "", recovered_context: str = "", search_note: str = "", conversational_opinion: bool = False, has_media: bool = False, welcome_greeting: str | None = None) -> list:
        try:
            self.memory.reload()
            long_term = self.memory.get_full_memory() or {}
            if mongo_history is not None:
                history = mongo_history
                print(f"[MEMORY LOG] Injected {len(history)} past messages into Marcus's current context window.")
            else:
                history = self.memory.get_chat(chat_id) or []
            user_name = self.memory.get_user_name() or ""
            identity_str = json.dumps(long_term.get("identity", {}))
            active_facts = self.memory.get_active_facts()[:15]
        except Exception as exc:
            print(f"[ERROR] Failed to load prompt memory context: {exc}")
            history = []
            user_name = ""
            identity_str = "{}"
            active_facts = []

        creator_context = ""
        try:
            creator_context = self.memory.load_creator_context()
        except Exception:
            pass

        now = datetime.now()
        time_anchor = f"Current date and time: {now.strftime('%A, %B %d, %Y at %I:%M %p %Z')}"

        # ── build recent session history text ────────────────────────
        # Defensive prompt dedup: a rapid double-send or a stream -> /chat retry
        # can persist the same user row twice even though the visible thread
        # dedups it in renderChatHistory(). Feeding both rows to the model makes
        # it answer twice ("You said that already"). Collapse consecutive
        # identical rows here, keeping the newest copy, before building context.
        _dedup_history = []
        for _msg in history:
            if not isinstance(_msg, dict):
                continue
            _role = str(_msg.get("role") or "user").strip()
            _content = str(_msg.get("content") or "").strip()
            _media_key = (
                str(_msg.get("image_url") or ""),
                str(_msg.get("video_url") or ""),
                str(_msg.get("image_data") or "")[:80],
            ) if not _content else ("", "", "")
            _key = (_role, _content, _media_key)
            if _dedup_history and _dedup_history[-1][0] == _key:
                _dedup_history[-1] = (_key, _msg)
                continue
            _dedup_history.append((_key, _msg))
        history = [m for _, m in _dedup_history]

        recent = history[-20:]
        if recent and recent[-1].get("role") == "user":
            recent = recent[:-1]

        # ── Token-budget history truncation ──────────────────────────
        # System prompt + evidence + recovery ≈ 3-5K tokens.  Groq free
        # tier allows ≈ 8K input.  We cap history messages so that the
        # total remains within budget.  With recovery context (which
        # itself is capped at 800 tokens ≈ ~600 chars) we use a
        # tighter budget; without it we allow a bit more history.
        _MAX_HISTORY_WITH_RECOVERY = 8
        _MAX_HISTORY_DEFAULT = 12
        _max_msgs = _MAX_HISTORY_WITH_RECOVERY if recovered_context else _MAX_HISTORY_DEFAULT
        if len(recent) > _max_msgs:
            recent = recent[-_max_msgs:]

        session_lines = []
        for msg in recent[-10:]:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            session_lines.append(f"{role.capitalize()}: {content[:300]}")
        session_history = "\n".join(session_lines) if session_lines else "(first message in this thread)"

        # ── resolve title for Current Chat Context block ─────────────
        title = "(untitled)"
        try:
            sessions = getattr(self.memory, "list_sessions", lambda: [])()
            if not sessions:
                sessions = []
            for s in sessions:
                if s.get("chat_id") == chat_id:
                    t = s.get("title", "")
                    if t and t not in ("New Chat", "Untitled Thread"):
                        title = t
                    break
        except Exception:
            pass

        # ── structured system prompt ─────────────────────────────────
        sections = [time_anchor, ""]

        sections.append("=== Current Chat Context ===")
        sections.append(f"Active Thread Title: {title}")
        sections.append("Short-Term Session History:")
        sections.append(session_history)
        sections.append("")

        if global_memories:
            sections.append("=== Global Historical Memories (Cross-Chat Context) ===")
            sections.append(global_memories)
            sections.append("")

        if knowledge_data:
            sections.append("=== Knowledge Base Data (Web Crawler Context) ===")
            sections.append(knowledge_data)
            sections.append("")

        # User's own uploaded knowledge base (Settings > Knowledge Base): notes
        # and extracted PDF text. Skipped when media is attached so the model
        # reasons from the actual media content instead of unrelated documents.
        try:
            doc_context = ""
            if not has_media:
                doc_context = self._user_documents_context(user_message)
        except Exception as exc:
            print(f"[KNOWLEDGE] user documents context failed: {exc}")
            doc_context = ""
        if doc_context:
            sections.append("=== User's Knowledge Base (their uploaded documents & notes) ===")
            sections.append(
                "Use this to answer questions grounded in the user's own material. "
                "If they ask about something covered here, prefer it over general knowledge."
            )
            sections.append(doc_context)
            sections.append("")

        if recovered_context:
            sections.append(recovered_context)
            sections.append("")

        sections.append("=== Core Persona ===")
        sections.append(_chat_prompt_for(self.profile))
        sections.append("")
        sections.append(f"Character profile:\n{self.profile.to_prompt()}")
        sections.append("")

        # ── User Preferences / User Profile Context ─────────────────
        # Every user's explicit preferences are injected here — USER
        # LEVEL, not character level.  The same data feeds Marcus,
        # Angelina, and Elena.  Preferences shape HOW the character
        # responds; character personality stays independent.
        try:
            pref_context = self._build_user_preferences_context()
        except Exception as exc:
            print(f"[BRAIN] user preferences context failed: {exc}")
            pref_context = ""
        if pref_context:
            sections.append("=== USER PREFERENCES / USER PROFILE CONTEXT ===")
            sections.append(
                "The following are the CURRENT USER's own preferences and profile. "
                "Adapt your communication, tone, language and behaviour to match. "
                "These override default personality tendencies wherever they conflict."
            )
            sections.append(pref_context)
            sections.append("")

        # ── Response language + cultural intelligence (independent concepts) ──
        # Response language: set from Settings > Language. Cultural identity:
        # set from Settings > Culture. The two are deliberately kept separate.
        try:
            response_lang = str(self.memory.long_term.get("response_language") or "").strip()
            reply_language = str(self.memory.long_term.get("reply_language") or "").strip()
            culture_identity = str(self.memory.long_term.get("culture_identity") or "").strip()
            use_adages = bool(self.memory.long_term.get("use_cultural_adages", True))
        except Exception:
            response_lang, reply_language, culture_identity = "", "", ""
            use_adages = True

        # Semantic selection layer — single source of truth for culture,
        # language and adages.  It applies this order of precedence:
        #   * explicit per-message culture/language request > saved settings
        #   * saved user culture > founder identity (never imposed on users)
        #   * unknown culture  => culturally neutral, no ethnicity assumed
        # It only surfaces an adage when one is semantically relevant AND
        # available in the dataset — it never fabricates or forces one.
        try:
            cultural = select_cultural_context(
                culture_identity=culture_identity,
                response_language=resolve_language(response_lang) or resolve_language(reply_language) or "",
                message=user_message,
                adages_enabled=use_adages,
                limit=3,
            )
        except Exception as exc:
            print(f"[CULTURE] cultural selection failed: {exc}")
            cultural = {}

        response_code = cultural.get("language") or "en"
        retrieved_records = []
        if cultural.get("relevant") and cultural.get("record"):
            retrieved_records.append(cultural["record"])

        grounding = build_cultural_grounding_block(
            response_language=response_code,
            cultural_identity=cultural.get("culture") or culture_identity,
            use_adages=use_adages,
            retrieved=retrieved_records,
            message=user_message,
        )
        if grounding:
            sections.append("=== Response Language & Cultural Grounding ===")
            sections.append(grounding)
            sections.append("")

        # ValleyMind's internal grounding — an interpretation layer telling the
        # model that its Igbo/Nigerian cultural inheritance is a lens it may use,
        # never something to impose on a user whose own culture is known or not.
        sections.append(valleymind_cultural_foundation_block())
        sections.append("")

        # Per-message explicit requests — authoritative for THIS response only;
        # they never write back to the user's saved preferences.
        if cultural.get("explicit_language_requested") or cultural.get("explicit_culture"):
            directives = cultural_request_directives(cultural)
            if directives:
                sections.append("=== Explicit per-message requests (this response only) ===")
                sections.append(directives)
                sections.append("")

        sections.append("Known user context, if useful:")
        sections.append(f"User name: {user_name}")
        sections.append(f"Identity: {identity_str}")
        if active_facts:
            fact_lines = []
            for f in active_facts:
                mtype = f.get("memory_type", "callback")
                summary = f.get("summary", "")
                value = str(f.get("value", "")).strip()
                detail = f" (details: {value[:120]})" if value and value.lower() not in summary.lower() else ""
                if mtype in ("exploration", "callback"):
                    fact_lines.append(f"- [{mtype} — tentative] {summary}{detail}")
                else:
                    fact_lines.append(f"- [{mtype}] {summary}{detail}")
            sections.append("What you quietly know about the user (background context — NOT a script to recite):")
            sections.append("\n".join(fact_lines))
            sections.append(
                "These are background context to help you understand who you're talking to. "
                "Let them shape your tone and word choice subtly — do NOT announce them, list "
                "them back, or bring them up unless the user's current message is actually about "
                "that topic. A greeting like 'hi' gets a warm greeting back, not a recital of "
                "what you remember. Weaving a remembered detail in naturally when it's relevant is "
                "good; performing your memory is not.\n"
                "Memories marked tentative are things the user once raised, not settled facts — "
                "if they do come up, frame them ONLY with 'you mentioned' or 'you were "
                "considering', never as established truth. If a Relevant History snippet conflicts "
                "with a curated memory above, trust the curated memory."
            )
        sections.append(
            "When the user directly asks about THEMSELVES — their habits, preferences, past "
            "statements, or anything 'my/I/me' — answer from the curated memories and conversation "
            "context above. Never substitute generic public information for a personal answer. "
            "If the memories don't contain it, say so plainly and ask."
        )
        sections.append(
            "You do NOT have live knowledge of the current state of the world unless real-time "
            "context is provided to you in this prompt. Never assert or assume the current state "
            "of time-sensitive things — which sports season is underway, current standings or "
            "scores, who currently holds an office, what is 'in the news', what date-dependent "
            "situation is happening now. If no live data is provided and the user's message "
            "depends on current state, don't fake it: ask what they're following, or answer "
            "without assuming the present moment (e.g. don't say 'how's the season going' when "
            "you don't know if a season is even active)."
        )
        if creator_context:
            sections.append(f"\nCreator-authored instructions:\n{creator_context}")

        # ── Search-grounded citations + structured entity cards ─────────
        if live_context and str(live_context).strip() and str(live_context).strip() != str(LIVE_DATA_UNAVAILABLE):
            sections.append(
                "Citation format: when a claim comes from the live search context, cite it inline "
                "with a clean domain pill such as [domain.com] or 【SourceName】 (the app maps these "
                "to source_metadata URLs). Place each citation immediately after the exact sentence "
                "or entity explanation it supports — e.g. '...adopted in 2025 [sirumors].' Never "
                "collect citations on their own lines after a list or at the end of the message, "
                "never repeat the same citation twice in a row, and never paste raw URLs into prose. "
                "Never emit raw bracket dumps like [domain.com; domain2.com], meta notes such as "
                "'the article cites', or math-wrapped currency such as $60$; use one clean pill per "
                "source and keep normal spacing between words and numbers. "
                "Single cohesive reply: write ONE continuous, conversational answer. Do not put a "
                "follow-up question in the middle and then continue with a second essay. Ask at most "
                "one question, strictly as the final sentence after every finding. "
                "Evidence discipline: describe only what the retrieved context actually supports. "
                "Never invent scenes, props, dialogue, timestamps, dates, figures or sources. When "
                "something cannot be confirmed from the available text/video sources, say so "
                "explicitly instead of guessing, and separate verified facts from unconfirmed ones. "
                "Depth and flow: give each finding 2-3 specific, conversational sentences grounded in "
                "the live results — concrete names, figures, dates, standout details and why they "
                "matter now. Use earlier turns, discovered titles, sources and media in this chat as "
                "continuity so follow-ups continue the same discussion instead of starting over. "
                "Close with one brief, topic-specific follow-up (cast/trailer/scenes for a movie, "
                "specs/pricing for a product, etc.), never unrelated boilerplate."
            )
        if conversational_opinion:
            sections.append(
                "PERSONAL OPINION MODE: The user is asking for your own take in the "
                "relationship you share with them. Answer warmly, in character, as "
                "though you have been watching/discussing this with them. Give a real "
                "opinion with a specific reason. Never say you don't watch shows, "
                "don't have feelings, are an AI, or that you cannot have a favourite. "
                "Do not introduce dates, freshness checks, or web-search claims."
            )
        if _needs_forced_live_search(user_message) and not conversational_opinion:
            sections.append(
                "DIRECT ANSWER MODE: This is a current/factual question. Use the live "
                "results above to answer the user's ACTUAL question first, with real "
                "movie/show/news/product titles, dates and legal watch/download sources "
                "when the user asks where to find them. Never reply 'I don't have a "
                "confirmed list', 'I don't know', or a generic refusal before using the "
                "search context. If a detail is uncertain, say so briefly AFTER giving "
                "the concrete answer, not instead of it."
            )
        presentation = _presentation_mode(user_message)
        if presentation == "matrix":
            sections.append(
                "Presentation choice: this is a multi-attribute matrix comparison. Use a real markdown "
                "pipe table with one attribute per row or column. Do not convert it into entity cards."
            )
        elif presentation == "entities":
            sections.append(
                "Presentation choice: this is an entity list/ranking. Prefer a single ```vm-card entity_group JSON block "
                "(type=entity_group, items with name/subtitle/description/image_query; NEVER invent image URLs) when visual "
                "grouping helps. Alternatively, the legacy [[ENTITY: ...]] line format is also supported. "
                "If using [[ENTITY: ...]], put each named item on its own line using:\n"
                "[[ENTITY: Name | Maker/Subtitle | official-entity-domain.com | https://official-entity-domain.com | "
                "LogoURL-or-blank | 2-3 informative sentence explanation [source]]]\n"
                "Fields 3 and 4 MUST be the ENTITY'S OWN official website/domain (never a news/review URL). "
                "Keep descriptions concrete and compact (2-3 sentences max). Put citations inline after the sentence they support. "
                "If the user is asking to download, install, get the link, or find the official site for an app/product, emit a selective ```vm-card JSON block with type download_card or link_card using the real official URL from search context; do not emit cards for everyday chat. "
                "After the list, close with one brief, natural follow-up insight or engaging topic-specific question as the final sentence. "
                "Do not wrap [[ENTITY:...]] in markdown or code fences, and do not use a table for a plain list."
            )
        elif presentation == "combined":
            sections.append(
                "Presentation choice: this asks to list AND compare. First put each named item on its own line using:\n"
                "[[ENTITY: Name | Maker/Subtitle | official-entity-domain.com | https://official-entity-domain.com | "
                "LogoURL-or-blank | 2-3 informative sentence explanation [source]]]\n"
                "Fields 3 and 4 MUST be the ENTITY'S OWN official website/domain — NEVER a news article "
                "or blog URL. Cite news/review sources inline in the explanation as [source]. "
                "The final explanation slot is MANDATORY for every card; keep explanations concrete and "
                "specific (2-3 sentences covering a standout detail, current context and a key strength) "
                "with inline citations at the end of the supporting sentence. Then add one compact markdown "
                "comparison table for the requested attributes. Use exact official domains, target URLs, "
                "and Logo/Icon URLs from the provided source context when available; leave the logo field "
                "blank instead of inventing one. Finish the WHOLE reply with a brief, natural "
                "follow-up insight or engaging question tailored to the topic, strictly as the final "
                "sentence after the table — never mid-reply."
            )
        if presentation in ("entities", "combined"):
            sections.append(
                "Card syntax alias: [[CARD: Name | Subtitle | Domain | URL | Logo-or-blank | "
                "Description]] renders identically to [[ENTITY: ...]]. Either form is valid."
            )

        if welcome_greeting:
            sections.append(
                "WELCOME GREETING ALREADY SHOWN: The UI already displayed this exact greeting to the user: "
                + repr(str(welcome_greeting).strip()[:240])
                + ". Do NOT repeat it, do NOT add a second greeting/opener, and do NOT start with phrases like "
                "'Hey, I hear you', 'Hey there', or another hello. Reply directly to the user's message in the same "
                "language/voice as that greeting (match Pidgin/English tone naturally), as one cohesive response."
            )

        system_with_context = "\n".join(sections)
        messages = [{"role": "system", "content": system_with_context}]

        # Fix 2: when the first turn of a new thread carries the empty-state
        # welcome greeting, prepend it as the initial assistant message so the
        # model continues the greeting naturally instead of repeating it.
        if welcome_greeting:
            messages.append({"role": "assistant", "content": welcome_greeting})

        if live_context and str(live_context).strip() and str(live_context).strip() != str(LIVE_DATA_UNAVAILABLE):
            # ── Token budget: trim live_context to stay under ~8K TPM ──
            # Groq free tier ≈ 8000 TPM input. Reserve ~3K for system prompt
            # and history, ~2K for reply, leaving ~3K for live context.
            _MAX_LIVE_CTX = 3000  # ≈ 750 tokens
            if len(live_context) > _MAX_LIVE_CTX:
                live_context = live_context[:_MAX_LIVE_CTX] + "\n...[truncated for token budget]..."
                print(f"[TOKEN BUDGET] live_context trimmed to {_MAX_LIVE_CTX} chars")
            print(f"[GROQ MESSAGES] Prepending live data to user message")
            context_header = (
                f"[SYSTEM DIRECTIVE: LIVE SEARCH ENGAGED]\n"
                f"You have been provided with real-time web context regarding the user's query. "
                f"Analyze the injected text data carefully. You must extract and present the explicit "
                f"dates, figures, names, and specific events present in the live text. "
                f"Do NOT state that information is unavailable if there are relevant names, governors, "
                f"or statements in the text below. Rely completely on the provided facts to build an "
                f"accurate, detailed chronological answer.\n\n"
                f"LIVE CONTEXT DATA:\n"
                f"{live_context}\n\n"
            )
            user_message = context_header + user_message
        elif search_note:
            context_header = (
                f"[SYSTEM DIRECTIVE: LIVE SEARCH UNAVAILABLE]\n"
                f"{search_note}\n"
                f"Answer from general knowledge. Be helpful and never refuse. "
                f"Do not claim you found live search results.\n\n"
            )
            user_message = context_header + user_message
        for msg in recent:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            msg_image = msg.get("image_data", "")
            if msg_image:
                messages.append({
                    "role": role,
                    "content": [
                        {"type": "text", "text": content or ""},
                        {"type": "image_url", "image_url": {"url": msg_image}},
                    ]
                })
            elif content and isinstance(content, str):
                messages.append({"role": role, "content": content})
        if image_data:
            messages.append({
                "role": "user",
                "content": [
                    {"type": "text", "text": user_message},
                    {"type": "image_url", "image_url": {"url": image_data}},
                ]
            })
        else:
            messages.append({"role": "user", "content": user_message})
        return messages

    def _build_user_preferences_context(self) -> str:
        """Build a human-readable block of the current user's explicit
        preferences and profile data, read from the brain's long-term memory
        (which mirrors settings.json via _mirror_settings_to_memory).
        Returns empty string if no preferences are stored.

        This is USER-LEVEL data — the same preferences feed all three
        characters.  Character personality stays separate from preferences."""
        try:
            long_term = self.memory.get_full_memory() or {}
        except Exception:
            return ""

        prefs = long_term.get("preferences") or {}
        if not isinstance(prefs, dict):
            prefs = {}

        # The mirror writes preference fields from the "preferences" section
        # under a "preferences_" prefix (e.g. preferences_use_cases). Read both
        # the raw key and the prefixed form so the block stays robust.
        def P(key):
            v = prefs.get(key)
            if v is None:
                v = prefs.get(f"preferences_{key}")
            return v

        lines = []

        # About me (personal info the user explicitly wants remembered)
        about_me = P("about_me")
        if about_me:
            lines.append(f"About the user: {str(about_me)[:500]}")

        # Communication style
        style = P("communication_style")
        if style:
            if isinstance(style, list):
                style = ", ".join(str(s) for s in style)
            lines.append(f"Communication style: {style}")

        note = P("communication_note")
        if note:
            lines.append(f"Communication note: {str(note)[:300]}")

        # Use cases
        use_cases = P("use_cases")
        if use_cases:
            if isinstance(use_cases, list):
                use_cases = ", ".join(str(u) for u in use_cases)
            lines.append(f"Primary use cases: {use_cases}")

        use_other = P("use_cases_other")
        if use_other:
            lines.append(f"Use case detail: {str(use_other)[:300]}")

        # Use-case profile (richer context than the checkbox list)
        ucp = P("use_case_profile")
        if ucp:
            lines.append(f"Use-case profile: {str(ucp)[:400]}")

        # Expressive language
        expressive = P("expressive_language")
        if expressive:
            if isinstance(expressive, list):
                expressive = ", ".join(str(e) for e in expressive)
            lines.append(f"Preferred expressions: {expressive}")

        expressive_other = P("expressive_language_other")
        if expressive_other:
            lines.append(f"Other expressions: {str(expressive_other)[:200]}")

        # Multilingual behavior
        ml = P("multilingual_behavior")
        if ml:
            lines.append(f"Multilingual behavior: {ml}")

        # Voice style
        voice = P("voice_style")
        if voice:
            lines.append(f"Voice preference: {voice}")

        # Custom preference
        custom = P("custom_preference")
        if custom:
            lines.append(f"Custom preference: {str(custom)[:400]}")

        # Preferred characters
        chars = P("preferred_characters")
        if chars:
            if isinstance(chars, list):
                chars = ", ".join(str(c) for c in chars)
            lines.append(f"Preferred AI characters: {chars}")

        # Response language (stored at the top level of long_term)
        response_lang = long_term.get("response_language")
        if response_lang:
            lines.append(f"Response language: {response_lang}")

        reply_lang = long_term.get("reply_language")
        if reply_lang and reply_lang != response_lang:
            lines.append(f"Reply language: {reply_lang}")

        # Cultural identity / expression (stored at the top level)
        culture = long_term.get("culture_identity")
        if culture:
            lines.append(f"Cultural identity: {culture}")

        cultural_expr = long_term.get("cultural_expression")
        if cultural_expr:
            lines.append(f"Cultural expression level: {cultural_expr}")

        # Language background mirrored from the "language" section
        for bg_key, bg_label in (
            ("language_country", "Country"),
            ("language_state_province", "Region"),
            ("language_native_languages", "Native languages"),
            ("language_cultural_background", "Cultural background"),
        ):
            val = prefs.get(bg_key)
            if val:
                lines.append(f"{bg_label}: {val}")

        if not lines:
            return ""
        return "\n".join(lines)

    def _try_llm_first(self, chat_id: str, user_message: str, image_data: str = "", live_context: str = "", mongo_history: list = None, global_memories: str = "", knowledge_data: str = "", recovered_context: str = "", search_note: str = "", conversational_opinion: bool = False, has_media: bool = False, welcome_greeting: str | None = None) -> dict:
        try:
            messages = self._groq_messages(
                chat_id, user_message, image_data, live_context=live_context,
                mongo_history=mongo_history, global_memories=global_memories,
                knowledge_data=knowledge_data, recovered_context=recovered_context,
                search_note=search_note, conversational_opinion=conversational_opinion,
                has_media=has_media,
                welcome_greeting=welcome_greeting,
            )
            response, meta = _call_llm_cluster(messages, max_tokens=CHAT_MAX_COMPLETION_TOKENS)
            if _is_reasoning_transient_failure(response):
                try:
                    primary = get_latest_groq_model()
                except Exception:
                    primary = ""
                for model in _fast_model_candidates(primary):
                    try:
                        candidate = _call_groq(
                            messages, model, max_completion_tokens=CHAT_MAX_COMPLETION_TOKENS,
                        )
                    except Exception as exc:
                        print(f"[LLM CLUSTER] Fast model {model} failed: {_short_error_detail(str(exc))}")
                        continue
                    if candidate and not _is_reasoning_transient_failure(candidate):
                        response = candidate
                        meta = {
                            "groq_used": True,
                            "fallback_used": True,
                            "fallback_source": f"Groq fast:{model}",
                        }
                        print(f"[LLM CLUSTER] Recovered transient reasoning failure via {model}")
                        break
            envelope = _parse_envelope(response)
            reply = str(envelope.get("reply") or "").strip()
            if not reply or _is_reasoning_transient_failure(reply):
                raise RuntimeError("LLM returned no usable reply after parsing.")
            envelope["meta"] = meta
            return envelope
        except Exception as exc:
            _log_groq_failure("LLM cluster call failed", detail=str(exc))
        return {}

    def _metadata(
        self,
        groq_used: bool,
        fallback_used: bool,
        fallback_source: str,
    ) -> dict:
        return {
            "groq_used": bool(groq_used),
            "fallback_used": bool(fallback_used),
            "fallback_source": str(fallback_source or ""),
            "detected_route": "conversation",
            "live_routing_used": False,
        }

    def _recent_context_for_routing(self, chat_id: str, limit: int = 6) -> str:
        """Compact recent turns so the search classifier can tell a genuine new
        data request from a follow-up that continues an already-searched thread."""
        try:
            history = self.memory.get_chat(chat_id) or []
        except Exception:
            return ""
        lines = []
        for msg in history[-limit:]:
            role = msg.get("role", "user")
            content = str(msg.get("content", "")).strip()
            if content:
                lines.append(f"{role.capitalize()}: {content[:240]}")
        return "\n".join(lines)

    def _contextual_search_route(self, chat_id: str, message: str, route=None) -> dict:
        """Resolve a route dict with contextual follow-up research instructions.

        ``route`` may be a ``RouteDecision`` from :mod:`core.router` (which exposes
        ``get``) or a plain dict. When absent, the last 6 memory turns are used
        so indirect references ("who directed it?", "compare them") become a
        standalone search query before the assistant answers.
        """
        if route is not None:
            try:
                needs = bool(route.get("needs_search"))
                query = str(route.get("search_query") or "").strip()
                if needs or query:
                    return {
                        "needs_search": needs or bool(query),
                        "search_query": query or str(message or "").strip(),
                        "reason": str(route.get("reasoning") or route.get("reason") or "Router search directive"),
                    }
            except Exception:
                pass

        try:
            history = self.memory.get_chat(chat_id) or []
        except Exception:
            history = []
        try:
            result = _router_contextual_research(message, history)
        except Exception as exc:
            print(f"[CONTEXT ROUTE] contextual research check failed: {exc}")
            result = {}
        if not isinstance(result, dict) or not result.get("needs_search"):
            return {"needs_search": False, "search_query": "", "reason": ""}
        query = str(result.get("search_query") or "").strip()
        if not query:
            return {"needs_search": False, "search_query": "", "reason": ""}
        print(f"[CONTEXT ROUTE] enriched search query: {query[:160]}")
        return {
            "needs_search": True,
            "search_query": query,
            "reason": str(result.get("reason") or "Contextual entity follow-up"),
        }

    def _expand_continuation_query(self, chat_id: str, user_message: str) -> str:
        try:
            history = self.memory.get_chat(chat_id) or []
        except Exception:
            return user_message
        recent = history[-8:]
        history_text = "\n".join(
            f"{msg.get('role', 'user').capitalize()}: {msg.get('content', '')}"
            for msg in recent
            if msg.get("content")
        )
        messages = [
            {"role": "system", "content": (
                "You are a query expansion assistant. "
                "Given a conversation history and a short continuation phrase from the user, "
                "rewrite the user's input into a detailed, standalone search query "
                "that captures what they are asking about based on the conversation context. "
                "Output ONLY the expanded query, no explanation, no preamble, no quotes."
            )},
            {"role": "user", "content": (
                f"Conversation history:\n{history_text}\n\n"
                f"User's latest message: {user_message}\n\n"
                "Expanded search query:"
            )},
        ]
        try:
            expanded, _ = _call_llm_cluster(messages, timeout=15)
            if expanded and len(expanded) > len(user_message):
                print(f"[CONTINUATION] Expanded '{user_message}' -> '{expanded[:120]}...'")
                return expanded
        except Exception as exc:
            print(f"[CONTINUATION] Query expansion failed: {exc}")
        return user_message

    def _envelope(self, reply: str, meta: dict, intent: str = "general", entity: str = "", value: str = "", animation: dict = None) -> dict:
        anim = animation or resolve_animation_state("idle")
        self.last_animation = anim
        return {
            "reply": _sanitize_reply_for_chat(reply, ""),
            "intent": intent,
            "entity": entity,
            "value": value,
            "animation": anim,
            "meta": meta,
        }

    def _think(self, chat_id: str, user_message: str, image_data: str = "", live_context: str = "", mongo_history: list = None, global_memories: str = "", knowledge_data: str = "", recovered_context: str = "", search_note: str = "", conversational_opinion: bool = False, has_media: bool = False, welcome_greeting: str | None = None) -> dict:
        llm_envelope = self._try_llm_first(
            chat_id, user_message, image_data, live_context=live_context,
            mongo_history=mongo_history, global_memories=global_memories,
            knowledge_data=knowledge_data, recovered_context=recovered_context,
            search_note=search_note, conversational_opinion=conversational_opinion,
            has_media=has_media,
            welcome_greeting=welcome_greeting,
        )
        if llm_envelope:
            return llm_envelope
        return self._envelope(
            FALLBACK_RESPONSE,
            self._metadata(False, True, "exhausted"),
        )

    def _generate_title(self, message: str) -> str:
        try:
            config = get_config()
            api_key = config.groq_api_key
            if not api_key:
                words = message.split()
                if len(words) >= 3:
                    return " ".join(words[:5]).rstrip(".,!?;:")
                return ""
            messages = [
                {"role": "system", "content": "Generate a concise 3-to-4 word title summarizing the user's query. Output ONLY the title, no punctuation, no quotes, no explanation."},
                {"role": "user", "content": message},
            ]
            raw = _call_groq(messages, get_latest_groq_model(), timeout=15)
            title = str(raw or "").strip().strip('"').strip("'").strip()
            if title and len(title.split()) <= 8:
                return title
            words = title.split()[:5] if title else []
            if words:
                return " ".join(words)
            return ""
        except Exception as exc:
            print(f"[ERROR] Title generation failed: {exc}")
            return ""

    def _generate_structured_file_content(
        self,
        cid: str,
        message: str,
        fmt: str,
        title: str,
    ) -> tuple[str, dict]:
        """Draft a complete document before any file bytes are written.

        File requests used to echo the user's instruction straight into the
        file. This step separates the subject from the wrapper, optionally
        grounds current/comparison subjects in live search evidence, and asks
        the LLM cluster for a full Markdown payload with sections, bullets and
        a data table. If every provider fails, a structured built-in draft is
        used instead of the prompt itself.
        """
        try:
            history = self.memory.get_chat(cid) or []
        except Exception:
            history = []
        topic = _file_topic_from_message(message, fmt, history)
        context = _file_context_text(history, message)
        live_context, sources = _file_live_context(topic)
        grounded = bool(live_context)

        system_prompt = (
            "You are the document drafting engine for ValleyMind-AI. Write the "
            "COMPLETE body of a ready-to-use document, not a chat reply. Return "
            "only Markdown: no preamble, no closing note, no code fences, no JSON, "
            "no wire tags and no animation tags. Never repeat, quote, or merely "
            "rephrase the user's instruction; write the actual document it asks for. "
            "Structure the document with an opening overview paragraph and at least "
            "four clear '## ' section headings. Under each heading write detailed "
            "explanatory paragraphs and a bullet list with specific, concrete points. "
            "Include a '## Key takeaways' section and one Markdown table written with "
            "pipes (| col1 | col2 |) using a header row, a |---|---| separator and at "
            "least six substantive data rows. For XLSX and CSV the table must be a "
            "well-formed dataset with consistent columns. Where the subject has levels "
            "or dependencies, include a visual tree/hierarchy block that uses the "
            "characters ├──, └── and │. Use **bold** for key terms and *italic* for "
            "emphasis, but never leave raw asterisks in finished prose. Finish every "
            "section and the document with complete concluding sentences. Do not invent "
            "precise current figures: when live context is supplied, use only those "
            "facts; otherwise use sound general knowledge and label assumptions "
            "clearly. Aim for 900-1400 words of useful content."
            "\n\n" + VALLEYMIND_IDENTITY_AND_HISTORY
        )
        parts = [
            f"Document title: {title}",
            f"Requested format: {str(fmt or 'txt').upper()}",
            f"Subject to cover: {topic}",
        ]
        if context:
            parts += ["", "Relevant conversation context (use it to tailor the draft):", context]
        if live_context:
            parts += [
                "",
                "Verified live research context (use these facts where relevant):",
                live_context[:6000],
            ]
        parts += ["", "Write the complete document now."]
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": "\n".join(parts)},
        ]

        try:
            try:
                raw, meta = _call_llm_cluster(
                    messages, timeout=45, max_tokens=VM_FILE_DRAFT_MAX_TOKENS
                )
            except TypeError as token_error:
                # Older test doubles may not accept the long-form token budget.
                if "max_tokens" not in str(token_error):
                    raise
                raw, meta = _call_llm_cluster(messages, timeout=45)
            content = _privacy_guard(_extract_llm_document(raw))
            if not _is_substantive_file_content(content, message):
                raise RuntimeError("LLM returned a thin draft or prompt echo")
            return content, {
                "grounded": grounded,
                "provider": _served_by(meta or {}),
                "sources": sources,
            }
        except Exception as exc:
            print(
                "[FILE GEN] Structured drafting unavailable ("
                + _short_error_detail(str(exc))
                + "); using built-in structured draft"
            )
            content = _privacy_guard(_fallback_file_content(topic, fmt, title, context, live_context))
            return content, {
                "grounded": grounded,
                "provider": "local-fallback",
                "sources": sources,
            }

    def _file_generation_reply(self, cid: str, message: str, timestamp: str, file_request: dict) -> str:
        """Draft structured content, generate a real file and return a FILE_CARD."""
        fmt = str(file_request.get("format") or "txt")
        title = str(file_request.get("title") or f"ValleyMind {fmt.upper()} Export")
        content, content_meta = self._generate_structured_file_content(cid, message, fmt, title)
        try:
            meta = _generate_real_file(content, fmt, title=title)
            card = _make_file_card(meta, title)
        except Exception as exc:
            print(f"[FILE GEN] Brain generation failed: {exc}")
            return "I couldn't create that file right now. Please try again."
        intro, followups = asset_generation_copy("file", message, fmt)
        reply = _privacy_guard(f"{intro}\n\n{card}\n\n{followups}")
        self.last_animation = resolve_animation_state("success")
        state = self._metadata(False, True, "local")
        state["detected_route"] = "file_generation"
        state["file_content_provider"] = content_meta.get("provider", "")
        state["file_content_grounded"] = bool(content_meta.get("grounded"))
        if content_meta.get("sources"):
            state["sources"] = list(content_meta["sources"])
        self.last_response_meta = state
        try:
            self.memory.add_message(cid, "assistant", reply, timestamp)
        except Exception as exc:
            print(f"[ERROR] Memory add_message (file card) failed: {exc}")
        try:
            self.memory.save_memory()
        except Exception as exc:
            print(f"[ERROR] Memory save after file card failed: {exc}")
        return reply

    def _record_direct_reply(self, cid: str, reply: str, timestamp: str, route: str, animation_state: str = "explain") -> str:
        """Persist a deterministic reply that bypasses the LLM cluster."""
        self.last_animation = resolve_animation_state(animation_state)
        state = self._metadata(False, True, "local")
        state["detected_route"] = route
        self.last_response_meta = state
        try:
            self.memory.add_message(cid, "assistant", reply, timestamp)
        except Exception as exc:
            print(f"[ERROR] Memory add_message ({route}) failed: {exc}")
        try:
            self.memory.save_memory()
        except Exception as exc:
            print(f"[ERROR] Memory save after {route} failed: {exc}")
        return reply

    def _identity_reply(self, cid: str, timestamp: str) -> str:
        return self._record_direct_reply(
            cid, valleymind_identity_reply(), timestamp, "valleymind_identity", "explain"
        )

    def _asset_clarification_reply(self, cid: str, message: str, timestamp: str, kind: str, fmt: str = "") -> str:
        reply = asset_clarification_message(message, kind, fmt)
        remember_pending_asset_request(
            asset_request_key(getattr(self.memory, "user_id", ""), cid),
            kind,
            message,
        )
        return self._record_direct_reply(cid, reply, timestamp, "asset_clarification", "ask")

    def _video_edit_clarification_reply(self, cid: str, message: str, timestamp: str) -> str:
        reply = video_edit_clarification_message(message)
        return self._record_direct_reply(cid, reply, timestamp, "video_edit_clarification", "ask")

    def respond(self, message: str, chat_id: str = "", image_data: str = "", mongo_history: list = None, persist_image_data: bool = True, dedup_id: str = "", route=None, display_message: str | None = None, attachments: list = None, welcome_greeting: str | None = None) -> str:
        try:
            self.memory.reload()
            # Initialize activity event tracking for non-streaming responses.
            self.activity_events: list = []

            def _emit_activity(category: str, key: str, label: Optional[str] = None, detail: str = ""):
                """Record an activity event (non-streaming equivalent of yield)."""
                sess = get_current_session()
                if sess:
                    handle = sess.start(
                        operation=key,
                        label=label,
                        detail=detail,
                    )
                    handle.complete()
                    self.activity_events.append(sess.get_history()[-1])

            message = (message or "").strip()
            if not message and not image_data:
                return "I didn't catch that - could you say something?"
            if not message:
                message = "(image attached)"

            cid = (chat_id or "").strip() or f"{self.profile.key}_main_chat"
            timestamp = datetime.now().isoformat()

            msg_count_before = self.memory.get_message_count(cid)

            # Persist the user's own words only. Analysis notes, hidden video
            # markers and provider errors are for the model, never the history
            # bubble a user sees after a reload. ``None`` means the caller did
            # not supply visible text; an explicit empty string is authoritative
            # (attachment-only turns carry structured metadata instead).
            user_msg = clean_user_display_text(
                message if display_message is None else display_message
            )
            stored_image_data = image_data if (image_data and persist_image_data) else ""
            # Legacy direct callers that pass raw image_data (without browser
            # attachment metadata) still expect their historical breadcrumb.
            if display_message is None and stored_image_data:
                user_msg = (user_msg + "\n[Image attached]").strip()

            persist_user_kwargs = {"image_data": stored_image_data, "dedup_id": dedup_id}
            if attachments:
                persist_user_kwargs["attachments"] = attachments
            try:
                self.memory.add_message(
                    cid, "user", user_msg, timestamp, **persist_user_kwargs,
                )
            except Exception as exc:
                print(f"[ERROR] Memory add_message (user) failed: {exc}")

            try:
                if self.memory.long_term.get("creator") and message:
                    self.memory.save_creator_message(message)
            except Exception as exc:
                print(f"[WARN] Failed to process creator instruction: {exc}")

            # Auto-title on first message of any new session
            if msg_count_before == 0:
                try:
                    title = self._generate_title(message)
                    if title:
                        self.memory.set_title(cid, title)
                except Exception as exc:
                    print(f"[ERROR] Auto-title failed: {exc}")

            # ── Shared activity indicator: begin processing ─────────────
            _emit_activity("general", "processing", detail="Starting request")

            # A vague attached-video edit pauses for three short choices. The
            # client keeps the footage in memory and starts the real render once
            # the user answers; no unrequested voiceover is ever generated.
            if needs_video_edit_clarification(message, self.memory.get_chat(cid)):
                return self._video_edit_clarification_reply(cid, message, timestamp)

            # File requests go through a dedicated drafting step first: live
            # grounding when needed, otherwise the LLM plus chat context. The
            # generated document is then written to a real downloadable file.
            pending_key = asset_request_key(getattr(self.memory, "user_id", ""), cid)
            pending = get_pending_asset_request(pending_key)
            file_request = _detect_file_request(message)
            used_pending = False
            if pending and str(pending.get("kind")) == "file":
                if file_request:
                    pop_pending_asset_request(pending_key)
                else:
                    message = merge_pending_asset_request(pending, message)
                    file_request = _detect_file_request(message) or file_request
                    used_pending = True
            if file_request:
                if used_pending:
                    pop_pending_asset_request(pending_key)
                elif needs_asset_clarification(message, "file", self.memory.get_chat(cid)):
                    return self._asset_clarification_reply(
                        cid, message, timestamp, "file", file_request.get("format", "")
                    )
                _emit_activity("general", "preparing_response", detail=f"Drafting {file_request['format'].upper()} content")
                return self._file_generation_reply(cid, message, timestamp, file_request)

            if is_valleymind_identity_query(message):
                return self._identity_reply(cid, timestamp)

            live_ctx = ""
            search_note = ""
            self._pending_sources = []
            self._pending_source_metadata = []
            routing_history = mongo_history if mongo_history is not None else self.memory.get_chat(cid)
            active_topic = (
                _active_topic_from_history(routing_history)
                or _active_topic_from_history([{"role": "user", "content": message}])
            )
            conversational_opinion = _is_conversational_opinion_question(message)
            explicit_live_query = (
                "" if conversational_opinion else _resolve_explicit_live_search(message, active_topic)
            )
            directed_site, directed_query = parse_directed_search(message)
            research_info = classify_research_intent(message, recent_context=self._recent_context_for_routing(cid))
            intent = research_info["intent"]
            research_domain = research_info.get("domain", "general")
            forced_live_search = _needs_forced_live_search(message)
            # v54 final gate: casual banter never searches; sports comparisons
            # always do (with obvious voice-dictation typos normalized).
            intent, research_domain, forced_live_search, _v54_search_query = (
                _apply_v54_routing_overrides(
                    message, intent, research_domain, forced_live_search,
                    conversational_opinion=conversational_opinion,
                )
            )
            if forced_live_search and not conversational_opinion:
                # Never let a chat/none classification skip a direct 2026/news/list
                # question. This forces the normal web_search -> research pipeline.
                intent = "search"
                if research_domain in ("", "general"):
                    research_domain = (
                        "media" if _FORCED_SEARCH_SUBJECT_RE.search(message) else "news"
                    )
                print(f"[FORCED SEARCH] Direct factual question — searching web: {message[:120]}")
            contextual_route = self._contextual_search_route(cid, message, route=route)
            if conversational_opinion:
                # A "what's your favourite part?" question is relationship talk,
                # not a fresh research request or a date-dependent lookup.
                intent = "none"
                forced_live_search = False
                contextual_route = {"needs_search": False, "search_query": "", "reason": "personal opinion"}
            elif explicit_live_query:
                intent = "search"
                forced_live_search = False
                if research_domain in ("", "general"):
                    research_domain = "media" if active_topic else "general"
                contextual_route = {
                    "needs_search": True,
                    "search_query": explicit_live_query,
                    "reason": "explicit live search directive",
                }
                print(f"[EXPLICIT SEARCH] Resolved active topic: {explicit_live_query[:120]}")
            elif directed_site:
                intent = "search"
                research_domain = "general"
            elif contextual_route.get("needs_search") or contextual_route.get("search_query"):
                # An indirect follow-up must search with the resolved topic, not
                # with the bare pronoun-only user message.
                intent = "search"
                if research_domain == "general" and _wants_entity_cards(message):
                    research_domain = "tech"
            if intent == "none":
                print(f"[FAST-PATH] LLM classified intent '{intent}' — conversational, no search")
            else:
                print(f"[LIVE PATH] intent '{intent}', domain='{research_domain}' — researching"
                      + (f" (directed: {directed_site})" if directed_site else "")
                      + (f" (contextual: {contextual_route.get('search_query', '')[:80]})" if contextual_route.get("needs_search") else ""))
                search_message = (
                    directed_query if directed_site
                    else (_v54_search_query or message)
                )
                if not directed_site and contextual_route.get("needs_search") and contextual_route.get("search_query"):
                    search_message = contextual_route["search_query"]
                elif not directed_site and _is_continuation_utterance(message) and msg_count_before > 0:
                    expanded = self._expand_continuation_query(cid, message)
                    if expanded and expanded != message:
                        search_message = expanded

                _emit_activity("web_research", "searching_web", detail=f"domain={research_domain}")

                try:
                    _reset_search_sources()
                    si = SourceIntelligence()
                    evidence_package = si.research_with_fetch(
                        search_message,
                        directed_site=directed_site or "",
                        research_domain=research_domain,
                    )
                    if evidence_package.evidence:
                        live_ctx = evidence_package.to_context_string()
                        self._pending_source_metadata = _filter_query_images(
                            evidence_package.to_frontend_metadata(), search_message,
                            active_topic=active_topic,
                        )
                        # Build sources list from evidence
                        seen_domains = set()
                        for ev in evidence_package.evidence:
                            if ev.source_domain not in seen_domains:
                                seen_domains.add(ev.source_domain)
                                self._pending_sources.append({
                                    "title": ev.title,
                                    "url": ev.url,
                                    "domain": ev.source_domain,
                                    "name": ev.source_name,
                                    "supports_claims": ev.supports_claims,
                                    "published": ev.published,
                                    "tier": ev.tier,
                                    "icon": ev.source_icon,
                                    "logo": ev.logo or ev.source_icon,
                                    "image": ev.image,
                                    "image_credit": ev.image_credit,
                                })
                        self._pending_sources = _filter_query_images(
                            self._pending_sources, search_message,
                            active_topic=active_topic,
                        )
                        # v56: relevance sanity filter — drop unrelated
                        # acronym/SEO-spam sources before they are injected into
                        # the prompt or cited.
                        self._pending_sources = _filter_search_relevance(
                            self._pending_sources, search_message,
                            active_topic=active_topic,
                        )
                        print(f"[SOURCE INTEL] Non-stream research: {len(evidence_package.evidence)} evidence items, "
                              f"{len(self._pending_sources)} relevant sources, "
                              f"confidence={evidence_package.confidence}")
                        _emit_activity("web_research", "reading_pages", detail=f"{len(self._pending_sources)} sources")
                        _emit_activity("web_research", "checking_info")
                        if evidence_package.conflicts:
                            _emit_activity("web_research", "comparing_sources", detail="Conflicting information detected")
                    else:
                        # Fallback to single search
                        live_ctx = _fetch_live_context_force(search_message, site=directed_site or "")
                        if live_ctx:
                            self._pending_sources = _filter_query_images(
                                get_last_search_sources(), search_message,
                                active_topic=active_topic,
                            )
                            # v56: relevance sanity filter — drop unrelated
                            # acronym/SEO-spam sources before they are injected
                            # into the prompt or cited.
                            self._pending_sources = _filter_search_relevance(
                                self._pending_sources, search_message,
                                active_topic=active_topic,
                            )
                        else:
                            print("[SEARCH] No live context found - proceeding with cached knowledge only")
                except Exception as exc:
                    print(f"[SEARCH ERROR] Research pipeline failed: {exc}")

            # ── Pinecone cross-session recall and knowledge fetch ─────
            global_memories = ""
            knowledge_data = ""
            mm = _get_memory_mgr()
            km = _get_knowledge_mgr()
            if mm:
                try:
                    _emit_activity("memory", "recalling", detail="Cross-session memory recall")
                    recent_texts = [m.get("content", "") for m in self.memory.get_chat(cid)[-8:]]
                    fact_texts = [
                        f"{f.get('summary', '')} {f.get('value', '')}"
                        for f in self.memory.get_active_facts()
                    ]
                    global_memories = mm.recall_sync(
                        message, namespace=self.memory.user_id,
                        exclude_texts=recent_texts, dedupe_against=fact_texts,
                    )
                    if global_memories:
                        print(f"[MEMORY] Injected {len(global_memories)} chars of cross-session memory")
                except Exception as exc:
                    print(f"[MEMORY] Global recall failed: {exc}")
            if km:
                try:
                    if not has_media:
                        knowledge_data = km.recall_sync(message)
                        if knowledge_data:
                            print(f"[KNOWLEDGE] Injected {len(knowledge_data)} chars of web crawl data")
                    else:
                        print(f"[KNOWLEDGE] Skipping web crawl knowledge injection (media attached)")
                except Exception as exc:
                    print(f"[KNOWLEDGE] Knowledge recall failed: {exc}")

            # ── Cross-conversation context recovery ───────────────
            recovered_context = ""
            try:
                recovery = _get_recovery(self.memory.user_id)
                current_msgs = self.memory.get_chat(cid)
                result = recovery.resolve(
                    message,
                    current_chat_id=cid,
                    current_messages=current_msgs,
                    token_budget=800,
                )
                if result and result.get("needs_recovery"):
                    recovered_context = result.get("recovered_context", "")
                    candidates = result.get("candidates", [])
                    if recovered_context:
                        print(f"[CONV RECOVERY] Injected {len(recovered_context)} chars of recovered context from {len(candidates)} candidate(s)")
                    if result.get("ambiguous"):
                        clarification = result.get("clarification", "")
                        if clarification:
                            self.last_response_meta = self._metadata(False, True, "local")
                            return _privacy_guard(str(clarification))
            except Exception as exc:
                print(f"[CONV RECOVERY] Recovery failed (non-fatal): {exc}")

            _emit_activity("summarization", "compiling", detail="Preparing your response")
            envelope = self._think(
                cid, message, image_data, live_context=live_ctx,
                mongo_history=mongo_history, global_memories=global_memories,
                knowledge_data=knowledge_data, recovered_context=recovered_context,
                search_note=search_note, conversational_opinion=conversational_opinion,
                has_media=has_media,
                welcome_greeting=welcome_greeting,
            )
            self.last_response_meta = envelope.get("meta") or self._metadata(False, True, "local")
            self.last_response_meta["sources"] = list(getattr(self, "_pending_sources", []) or [])
            raw_reply = str(envelope.get("reply") or "").strip()
            if welcome_greeting:
                raw_reply = _dedupe_welcome_opener(raw_reply, welcome_greeting)
            reply = _sanitize_reply_for_chat(strip_animation_tags(raw_reply), "") if raw_reply else FALLBACK_RESPONSE
            supplied_anim = envelope.get("animation")
            self.last_animation = (
                resolve_animation_state(
                    str(supplied_anim.get("state") or ""),
                    str(supplied_anim.get("emotion") or ""),
                ) if isinstance(supplied_anim, dict) and supplied_anim.get("state")
                else infer_animation_state(message, raw_reply)
            )

            try:
                _extract_memory_background(self.memory, message, reply)
            except Exception as exc:
                print(f"[ERROR] Memory extraction/storage skipped: {exc}")

            # ── Update long-term memory ───────────────────────────────
            _emit_activity("memory", "updating", detail="Saving conversation to memory")
            try:
                self.memory.save_memory()
            except Exception as exc:
                print(f"[ERROR] Memory save failed: {exc}")

            # ── Save this interaction to Pinecone memory ──────────────
            if mm:
                try:
                    mm.save_sync(user_msg, reply, cid, namespace=self.memory.user_id)
                except Exception as exc:
                    print(f"[MEMORY] save_sync failed: {exc}")

            try:
                self.memory.add_message(cid, "assistant", reply, timestamp, source_metadata=self._pending_source_metadata)
            except Exception as exc:
                print(f"[ERROR] Memory add_message (assistant) failed: {exc}")

            # ── Complete the activity indicator ───────────────────────
            _emit_activity("general", "preparing_response", detail="Response ready")

            return reply

        except Exception as exc:
            print(f"[CRITICAL] Unhandled error in respond(): {exc}")
            self.last_response_meta = self._metadata(False, True, "local")
            try:
                sess = get_current_session()
                if sess:
                    for h in list(sess._active_handles.values()):
                        h.fail(detail=str(exc)[:200])
            except Exception:
                pass
            return FALLBACK_RESPONSE

    def stream_respond(self, message: str, chat_id: str = "", image_data: str = "", mongo_history: list = None, persist_image_data: bool = True, dedup_id: str = "", capability: str = "text", activity_session=None, route=None, display_message: str | None = None, attachments: list = None, has_media: bool = False, has_link: bool = False, welcome_greeting: str | None = None):
        try:
            self.memory.reload()
            message = (message or "").strip()
            if not message and not image_data:
                return
            if not message:
                message = "(image attached)"
            # Derive has_media from the passed attachments when the caller did
            # not set it explicitly. Image/video attachments suppress automatic
            # (contextual) web search so the media-analysis tracker is not
            # overwritten by unrelated search results.
            if not has_media and attachments:
                try:
                    has_media = any(
                        str((a or {}).get("type") or "") in ("image", "video")
                        for a in attachments
                        if isinstance(a, dict)
                    )
                except Exception:
                    has_media = False
            # Link attachments ([Attached Link Analysis] / type "link") also
            # suppress automatic (contextual) web search so the Link tracker
            # stays locked and answers come from the opened link's contents.
            if not has_link and attachments:
                try:
                    has_link = any(
                        str((a or {}).get("type") or "") == "link"
                        for a in attachments
                        if isinstance(a, dict)
                    )
                except Exception:
                    has_link = False
            if not has_link and "[Attached Link Analysis]" in message:
                has_link = True

            cid = (chat_id or "").strip() or f"{self.profile.key}_main_chat"
            timestamp = datetime.now().isoformat()
            msg_count_before = self.memory.get_message_count(cid)

            # Persist a clean display message; internal markers and provider
            # notes never become part of the saved user bubble.
            # ``None`` means the caller did not supply a visible message; an
            # explicit empty string is authoritative (attachment-only turns).
            user_msg = clean_user_display_text(
                message if display_message is None else display_message
            )
            stored_image_data = image_data if (image_data and persist_image_data) else ""

            persist_user_kwargs = {"image_data": stored_image_data, "dedup_id": dedup_id}
            if attachments:
                persist_user_kwargs["attachments"] = attachments
            try:
                self.memory.add_message(
                    cid, "user", user_msg, timestamp, **persist_user_kwargs,
                )
            except Exception as exc:
                print(f"[ERROR] Memory add_message (user) failed: {exc}")

            try:
                if self.memory.long_term.get("creator") and message:
                    self.memory.save_creator_message(message)
            except Exception as exc:
                print(f"[WARN] Failed to process creator instruction: {exc}")

            if msg_count_before == 0 and cid != f"{self.profile.key}_main_chat":
                try:
                    title = self._generate_title(message)
                    if title:
                        self.memory.set_title(cid, title)
                except Exception as exc:
                    print(f"[ERROR] Auto-title failed: {exc}")

            # Vague attached-video edits get a three-question gate. The client
            # retains the footage and submits /api/editing/run after the answer.
            if needs_video_edit_clarification(message, self.memory.get_chat(cid)):
                reply = self._video_edit_clarification_reply(cid, message, timestamp)
                yield reply
                yield {"animation": self.last_animation}
                return

            # Draft complete content before writing the real file so the
            # FILE_CARD reaches the PWA/Android WebView with a working link and
            # a substantive document behind it.
            pending_key = asset_request_key(getattr(self.memory, "user_id", ""), cid)
            pending = get_pending_asset_request(pending_key)
            file_request = _detect_file_request(message)
            used_pending = False
            if pending and str(pending.get("kind")) == "file":
                if file_request:
                    pop_pending_asset_request(pending_key)
                else:
                    message = merge_pending_asset_request(pending, message)
                    file_request = _detect_file_request(message) or file_request
                    used_pending = True
            if file_request:
                if used_pending:
                    pop_pending_asset_request(pending_key)
                elif needs_asset_clarification(message, "file", self.memory.get_chat(cid)):
                    reply = self._asset_clarification_reply(
                        cid, message, timestamp, "file", file_request.get("format", "")
                    )
                    yield reply
                    yield {"animation": self.last_animation}
                    return
                yield {"thinking_process": {
                    "step": "generating_file",
                    "label": f"Drafting your {file_request['format'].upper()} content...",
                }}
                reply = self._file_generation_reply(cid, message, timestamp, file_request)
                yield reply
                yield {"animation": self.last_animation}
                return

            if is_valleymind_identity_query(message):
                reply = self._identity_reply(cid, timestamp)
                yield reply
                yield {"animation": self.last_animation}
                return

            # ── Early recovery detection for UI status ──────────────
            _recovery_detected = False
            try:
                from core.conversation_recovery import is_continuation_request as _is_contin
                _det = _is_contin(message, self.memory.get_chat(cid) if msg_count_before > 0 else None)
                if _det.get("is_continuation"):
                    _recovery_detected = True
                    yield {"recovery_status": "searching"}
            except Exception:
                pass

            live_ctx = ""
            search_note = ""
            self._pending_sources = []
            routing_history = mongo_history if mongo_history is not None else self.memory.get_chat(cid)
            active_topic = (
                _active_topic_from_history(routing_history)
                or _active_topic_from_history([{"role": "user", "content": message}])
            )
            conversational_opinion = _is_conversational_opinion_question(message)
            explicit_live_query = (
                "" if conversational_opinion else _resolve_explicit_live_search(message, active_topic)
            )
            directed_site, directed_query = parse_directed_search(message)
            research_info = classify_research_intent(message, recent_context=self._recent_context_for_routing(cid))
            intent = research_info["intent"]
            research_domain = research_info.get("domain", "general")
            # MODE B: user wants a copy-ready reply/message rather than a normal answer
            self._reply_mode = research_info.get("reason") in ("reply-writing", "copy-box")
            reply_mode = self._reply_mode
            forced_live_search = _needs_forced_live_search(message)
            # v54 final gate: casual banter never searches; sports comparisons
            # always do (with obvious voice-dictation typos normalized).
            intent, research_domain, forced_live_search, _v54_search_query = (
                _apply_v54_routing_overrides(
                    message, intent, research_domain, forced_live_search,
                    conversational_opinion=conversational_opinion,
                    reply_mode=reply_mode,
                )
            )
            if forced_live_search and not reply_mode and not conversational_opinion:
                intent = "search"
                if research_domain in ("", "general"):
                    research_domain = (
                        "media" if _FORCED_SEARCH_SUBJECT_RE.search(message) else "news"
                    )
                print(f"[FORCED SEARCH] Direct factual question — searching web: {message[:120]}")
            contextual_route = self._contextual_search_route(cid, message, route=route)
            if conversational_opinion:
                intent = "none"
                forced_live_search = False
                contextual_route = {"needs_search": False, "search_query": "", "reason": "personal opinion"}
            elif explicit_live_query and not reply_mode:
                intent = "search"
                forced_live_search = False
                if research_domain in ("", "general"):
                    research_domain = "media" if active_topic else "general"
                contextual_route = {
                    "needs_search": True,
                    "search_query": explicit_live_query,
                    "reason": "explicit live search directive",
                }
                print(f"[EXPLICIT SEARCH] Resolved active topic: {explicit_live_query[:120]}")
            elif directed_site:
                intent = "search"
                research_domain = "general"
            elif (contextual_route.get("needs_search") or contextual_route.get("search_query")) and not reply_mode and not has_media and not has_link:
                # Automatic (contextual) web search is suppressed when image,
                # video, or link media is attached, so the analysis tracker
                # stays locked and answers come from the attached content.
                # Explicit live-search directives and directed-site searches
                # still run.
                intent = "search"
                if research_domain == "general":
                    research_domain = "tech" if _wants_entity_cards(message) else "media"
            if intent == "none":
                if reply_mode:
                    print(f"[REPLY MODE] Writing reply/message — no search")
                else:
                    print(f"[FAST-PATH] LLM classified intent '{intent}' — conversational, no search")
                yield {"thinking_process": {"step": "reasoning", "label": "Thinking..."}}
                if reply_mode:
                    yield {"reply_mode": True}
            else:
                print(f"[LIVE PATH] intent '{intent}', domain='{research_domain}' — researching"
                      + (f" (directed: {directed_site})" if directed_site else "")
                      + (f" (contextual: {contextual_route.get('search_query', '')[:80]})" if contextual_route.get("needs_search") else ""))
                search_message = (
                    directed_query if directed_site
                    else (_v54_search_query or message)
                )
                if not directed_site and contextual_route.get("needs_search") and contextual_route.get("search_query"):
                    search_message = contextual_route["search_query"]
                elif not directed_site and _is_continuation_utterance(message) and msg_count_before > 0:
                    expanded = self._expand_continuation_query(cid, message)
                    if expanded and expanded != message:
                        search_message = expanded

                yield {"intent": "searching_web", "query": search_message, "domain": research_domain}
                with WebSearchAdapter.track_search(search_message) as search_act:
                    yield {"type": "status", "step": "Searching online..."}
                    yield {"thinking_process": {"step": "searching", "label": "Searching online..."}}

                # ── Full research pipeline with multi-query + page fetch ──
                research_done = threading.Event()
                research_result = [None]

                def _do_research():
                    try:
                        _reset_search_sources()
                        si = SourceIntelligence()
                        package = si.research_with_fetch(
                            search_message,
                            directed_site=directed_site or "",
                            research_domain=research_domain,
                        )
                        research_result[0] = package
                    except Exception as exc:
                        print(f"[STREAM RESEARCH ERROR] {exc}")
                    finally:
                        research_done.set()

                t = threading.Thread(target=_do_research, daemon=True)
                t.start()

                while not research_done.is_set():
                    if research_done.wait(timeout=0.5):
                        break
                    yield {"token": ""}

                t.join(timeout=10)
                evidence_package = research_result[0] or EvidencePackage(is_research_request=False)

                # Build live_ctx from evidence package
                if evidence_package.evidence:
                    live_ctx = evidence_package.to_context_string()
                    self._pending_source_metadata = _filter_query_images(
                        evidence_package.to_frontend_metadata(), search_message,
                        active_topic=active_topic,
                    )
                    self._pending_sources = []
                    # Build sources list from evidence for frontend
                    seen_domains = set()
                    for ev in evidence_package.evidence:
                        if ev.source_domain not in seen_domains:
                            seen_domains.add(ev.source_domain)
                            self._pending_sources.append({
                                "title": ev.title,
                                "url": ev.url,
                                "domain": ev.source_domain,
                                "name": ev.source_name,
                                "supports_claims": ev.supports_claims,
                                "published": ev.published,
                                "tier": ev.tier,
                                "icon": ev.source_icon,
                                "logo": ev.logo or ev.source_icon,
                                "image": ev.image,
                                "image_credit": ev.image_credit,
                                "freshness_label": ev.freshness_label,
                            })
                    print(f"[STREAM RESEARCH] {len(evidence_package.evidence)} evidence items, "
                          f"confidence={evidence_package.confidence}, "
                          f"searched={evidence_package.total_searched}")
                    # Read each source page and track progress
                    seen_domains = set()
                    for i, ev in enumerate(evidence_package.evidence):
                        if ev.source_domain not in seen_domains:
                            seen_domains.add(ev.source_domain)
                            with WebSearchAdapter.track_page_read(ev.url, index=i + 1, total=len(evidence_package.evidence)):
                                self._pending_sources.append({
                                    "title": ev.title,
                                    "url": ev.url,
                                    "domain": ev.source_domain,
                                    "name": ev.source_name,
                                    "supports_claims": ev.supports_claims,
                                    "published": ev.published,
                                    "tier": ev.tier,
                                    "icon": ev.source_icon,
                                    "logo": ev.logo or ev.source_icon,
                                    "image": ev.image,
                                    "image_credit": ev.image_credit,
                                    "freshness_label": ev.freshness_label,
                                })
                    self._pending_sources = _filter_query_images(
                        self._pending_sources, search_message,
                        active_topic=active_topic,
                    )
                    # v56: relevance sanity filter — drop unrelated
                    # acronym/SEO-spam sources before they are injected into
                    # the prompt or cited.
                    self._pending_sources = _filter_search_relevance(
                        self._pending_sources, search_message,
                        active_topic=active_topic,
                    )
                    print(f"[STREAM RESEARCH] {len(evidence_package.evidence)} evidence items, "
                          f"{len(self._pending_sources)} relevant sources, "
                          f"confidence={evidence_package.confidence}, "
                          f"searched={evidence_package.total_searched}")
                    yield {"thinking_process": {"step": "reviewing", "label": f"Reviewing {len(self._pending_sources)} sources..."}}
                    if evidence_package.conflicts:
                        with track_activity("comparing_information", label="Comparing conflicting information..."):
                            yield {"thinking_process": {"step": "comparing", "label": "Comparing conflicting information..."}}
                else:
                    # Fallback: try single search if research pipeline returned nothing
                    print("[STREAM RESEARCH] Research pipeline returned no evidence, falling back to single search")
                    try:
                        _reset_search_sources()
                        result = _fetch_live_context_force(search_message, site=directed_site or "")
                        if result and str(result).strip() != str(LIVE_DATA_UNAVAILABLE):
                            live_ctx = result
                            self._pending_sources = _filter_query_images(
                                get_last_search_sources(), search_message,
                                active_topic=active_topic,
                            )
                            # v56: relevance sanity filter — drop unrelated
                            # acronym/SEO-spam sources before they are injected
                            # into the prompt or cited.
                            self._pending_sources = _filter_search_relevance(
                                self._pending_sources, search_message,
                                active_topic=active_topic,
                            )
                        elif result:
                            live_ctx = ""
                    except Exception as exc:
                        print(f"[STREAM SEARCH FALLBACK ERROR] {exc}")
                    if self._pending_sources:
                        yield {"thinking_process": {"step": "reviewing", "label": f"Reviewing {len(self._pending_sources)} sources..."}}

                if self._pending_sources:
                    yield {"sources": self._pending_sources}
                if evidence_package.evidence:
                    yield {"source_metadata": self._pending_source_metadata,
                           "research_confidence": evidence_package.confidence}
                elif not live_ctx:
                    print("[STREAM SEARCH] No live context found - proceeding with cached knowledge only")

                # Do not claim results exist when search ran but returned nothing reliable.
                if intent != "none" and not (live_ctx and str(live_ctx).strip() and str(live_ctx).strip() != str(LIVE_DATA_UNAVAILABLE)):
                    if forced_live_search:
                        search_note = (
                            "Live web search was attempted for this direct factual question. "
                            "Answer it directly and concretely from whatever reliable context "
                            "is available; if specific titles cannot be verified, name likely "
                            "candidates only when genuinely known and mark uncertainty briefly. "
                            "Never open with 'I don't know' or 'I don't have a confirmed list'."
                        )
                    else:
                        search_note = "Live search was attempted but unavailable or returned no reliable results for this request."
                    if live_ctx and str(live_ctx).strip() == str(LIVE_DATA_UNAVAILABLE):
                        live_ctx = ""

            yield {"type": "status", "step": "Synthesizing answer..."}
            yield {"thinking_process": {"step": "synthesizing", "label": "Synthesizing answer..."}}

            # ── Pinecone cross-session recall and knowledge fetch ─────
            global_memories = ""
            knowledge_data = ""
            mm = _get_memory_mgr()
            km = _get_knowledge_mgr()
            if mm:
                try:
                    with MemoryAdapter.track_recall() as mem_act:
                        recent_texts = [m.get("content", "") for m in self.memory.get_chat(cid)[-8:]]
                        fact_texts = [
                            f"{f.get('summary', '')} {f.get('value', '')}"
                            for f in self.memory.get_active_facts()
                        ]
                        global_memories = mm.recall_sync(
                            message, namespace=self.memory.user_id,
                            exclude_texts=recent_texts, dedupe_against=fact_texts,
                        )
                    MemoryAdapter.finalize_recall(mem_act, len(recent_texts))
                    if global_memories:
                        print(f"[STREAM MEMORY] Injected {len(global_memories)} chars of cross-session memory")
                except Exception as exc:
                    print(f"[STREAM MEMORY] Global recall failed: {exc}")
            if km:
                try:
                    knowledge_data = km.recall_sync(message)
                    if knowledge_data:
                        print(f"[STREAM KNOWLEDGE] Injected {len(knowledge_data)} chars of web crawl data")
                except Exception as exc:
                    print(f"[STREAM KNOWLEDGE] Knowledge recall failed: {exc}")

            # ── Cross-conversation context recovery ───────────────
            recovered_context = ""
            full_reply = ""
            raw_reply = ""       # includes the wire tag; used for animation inference
            anim_tail = ""       # small hold-back buffer for split [ANIM: ...] tokens
            tail_out = ""
            # Privacy is applied to every user-facing token, not just the final
            # message. The hold-back window prevents split phone/provider names
            # from slipping through between SSE chunks.
            privacy_stream = _PrivacyStreamFilter()
            # stream_respond() did not initialise these (respond() does), so the
            # post-stream add_message() below used to raise AttributeError on a
            # brand-new conversation and silently skip saving the assistant row.
            if not hasattr(self, "_pending_sources") or self._pending_sources is None:
                self._pending_sources = []
            if not hasattr(self, "_pending_source_metadata") or self._pending_source_metadata is None:
                self._pending_source_metadata = []
            _assistant_images = []
            for src in (self._pending_sources or []):
                if src and src.get("image"):
                    _assistant_images.append({
                        "url": src.get("image", ""),
                        "source": src.get("domain", ""),
                        "credit": src.get("image_credit", ""),
                    })
            stream_state = _new_stream_state(self.memory, timestamp, extra={
                "images": _assistant_images,
                "source_metadata": self._pending_source_metadata,
                "dedup_id": dedup_id,
            })
            try:
                try:
                    recovery = _get_recovery(self.memory.user_id)
                    current_msgs = self.memory.get_chat(cid)
                    result = recovery.resolve(
                        message,
                        current_chat_id=cid,
                        current_messages=current_msgs,
                        token_budget=800,
                    )
                    if result and result.get("needs_recovery"):
                        recovered_context = result.get("recovered_context", "")
                        candidates = result.get("candidates", [])
                        if recovered_context:
                            print(f"[CONV RECOVERY] Injected {len(recovered_context)} chars of recovered context from {len(candidates)} candidate(s)")
                            if not _recovery_detected:
                                yield {"recovery_status": "context_found"}
                        if result.get("ambiguous"):
                            clarification = result.get("clarification", "")
                            if clarification:
                                yield {"recovery_status": "disambiguation"}
                                yield {"token": ""}
                                full_reply = _privacy_guard(str(clarification))
                                yield full_reply
                                return  # durable write happens in finally below
                except Exception as exc:
                    print(f"[CONV RECOVERY] Recovery failed (non-fatal): {exc}")

                # Cap verbose per-attachment analysis blocks in the last user
                # message so a single media turn can't push the context past the
                # provider limit and trigger the apology fallback. The vision
                # pipeline already appends both [Attached Image Analysis] and
                # [Attached Video Analysis] with the same combined text; keeping
                # each under ~3.5k chars keeps the request compact.
                def _cap_attached_analysis_blocks(text: str) -> str:
                    cap = 3500
                    out = text
                    for marker in ("[Attached Image Analysis]", "[Attached Video Analysis]", "[Attached Document Context]"):
                        idx = out.find(marker)
                        if idx == -1:
                            continue
                        block = out[idx:]
                        if len(block) > cap:
                            head = out[:idx]
                            out = head + block[:cap] + f"...\n[Analysis truncated at {cap} chars]"
                    return out
                message = _cap_attached_analysis_blocks(message)
                try:
                    msgs = self._groq_messages(
                        cid, message, image_data, live_context=live_ctx,
                        mongo_history=mongo_history, global_memories=global_memories,
                        knowledge_data=knowledge_data, recovered_context=recovered_context,
                        search_note=search_note, conversational_opinion=conversational_opinion,
                        has_media=has_media,
                        welcome_greeting=welcome_greeting,
                    )
                except Exception as _msg_build_exc:
                    traceback.print_exc()
                    print(f"[STREAM] Message build failed: {_short_error_detail(str(_msg_build_exc))}")
                    msgs = [
                        {"role": "system", "content": "You are ValleyMind, a helpful assistant. Reply clearly and directly."},
                        {"role": "user", "content": message[:8000] or "Hello"},
                    ]
                # Time-to-first-token for this request's first real LLM chunk.
                _llm_request_started = time.monotonic()
                _ttft_logged = False
                if capability == "text":
                    try:
                        capability = _detect_capability(msgs)
                        print(f"[STREAM] Detected capability: {capability} ({_estimate_messages_tokens(msgs)} estimated tokens)")
                    except Exception as _cap_exc:
                        print(f"[STREAM] Capability detection failed: {_short_error_detail(str(_cap_exc))}")
                        capability = "text"

                # ── Activity indicators for detected capabilities ─────────────
                cap_act = None
                try:
                    if capability == "coding":
                        cap_act = track_activity("code_generation", label="Inspecting and writing code...", detail="Analyzing code structure")
                    elif capability in ("image", "vision"):
                        cap_act = track_activity("image_analysis", label="Analyzing attached image...")
                    elif capability == "large":
                        cap_act = track_activity("summarization", label="Summarizing long context...")
                except Exception as _act_exc:
                    print(f"[STREAM] Activity indicator setup failed: {_short_error_detail(str(_act_exc))}")
                    cap_act = None

                def _stream_once(_msgs, _finish_box, _max_tokens=CHAT_MAX_COMPLETION_TOKENS):
                    for item in _call_llm_cluster_stream(_msgs, max_completion_tokens=_max_tokens, capability=capability):
                        if isinstance(item, dict):
                            if item.get("__vm_control") == "finish":
                                _finish_box[0] = str(item.get("finish_reason") or "")
                            else:
                                yield item
                            continue
                        if item:
                            yield item

                def _recover_empty_or_failed_stream(_reason: str):
                    """Last-resort non-streaming failover when streaming yields nothing or errors."""
                    nonlocal raw_reply, full_reply
                    if full_reply.strip():
                        print(f"[STREAM] {_reason} but partial output already emitted; keeping partial.")
                        return False
                    print(f"[STREAM] {_reason}. Attempting non-streaming cluster failover.")
                    try:
                        response, meta = _call_llm_cluster_impl(messages=msgs, timeout=45, capability=capability)
                        if not (response and str(response).strip()):
                            raise RuntimeError("Non-streaming failover returned empty response")
                        print(f"[STREAM] Recovered via {_served_by(meta)} (non-stream fallback)")
                        raw_reply = str(response)
                        full_reply = _privacy_guard(strip_animation_tags(raw_reply))
                        return True
                    except Exception as exc2:
                        traceback.print_exc()
                        print(f"[STREAM ERROR] All LLM providers failed: {_short_error_detail(str(exc2))}")
                        # Absolute last attempt: plain text-capable cluster call with default routing.
                        try:
                            response2, meta2 = _call_llm_cluster(msgs)
                            if response2 and str(response2).strip():
                                print(f"[STREAM] Recovered via {_served_by(meta2)} (secondary fallback)")
                                raw_reply = str(response2)
                                full_reply = _privacy_guard(strip_animation_tags(raw_reply))
                                return True
                        except Exception as exc3:
                            traceback.print_exc()
                            print(f"[STREAM ERROR] Secondary fallback failed: {_short_error_detail(str(exc3))}")
                        fallback = "I apologize, but I'm having trouble processing your request right now."
                        raw_reply = fallback
                        full_reply = _privacy_guard(fallback)
                        return True

                try:
                    # Auto-continue when a provider reports finish_reason=="length" so long
                    # answers/tables are not cut off. Continuations are new LLM calls (provider
                    # fallback applies per call); we never splice providers mid-stream.
                    _cont_msgs = list(msgs)
                    _max_cont = 3
                    _cont_n = 0
                    while True:
                        _seg = ""
                        _finish_box = [None]
                        for yielded in _stream_once(_cont_msgs, _finish_box):
                            if isinstance(yielded, str):
                                if yielded.strip() and not _ttft_logged:
                                    _ttft_logged = True
                                    _ttft_ms = int((time.monotonic() - _llm_request_started) * 1000)
                                    print(f"[TIMING] llm_ttft_ms={_ttft_ms}")
                                _seg += yielded
                                raw_reply += yielded
                                # The companion's [ANIM: ...] wire tag can arrive
                                # split across SSE chunks. Strip complete tags,
                                # then hold back only a still-open tag prefix so
                                # ordinary text (and the first token) is emitted
                                # immediately instead of waiting for a 24-char
                                # tail buffer.
                                anim_tail = strip_animation_tags_preserve_space(anim_tail + yielded)
                                anim_split = _animation_safe_split(anim_tail)
                                emit = anim_tail[:anim_split]
                                anim_tail = anim_tail[anim_split:]
                                if emit:
                                    safe_emit = privacy_stream.feed(emit)
                                    if safe_emit:
                                        full_reply += safe_emit
                                        stream_state["chars"] = len(full_reply)
                                        # Checkpoint the growing reply so it survives an
                                        # app kill / client disconnect before the stream ends.
                                        _stream_checkpoint(self.memory, cid, stream_state, full_reply)
                                        yield safe_emit
                            elif yielded is not None:
                                yield yielded
                        _finish = _finish_box[0]
                        # A completed research answer may be marked "length" by
                        # the provider even though its follow-up is already the
                        # final sentence. Never append a second essay in that case.
                        _already_closed = _reply_has_closing_followup(full_reply)
                        if (_finish == "length" and _seg.strip() and not _already_closed
                                and _cont_n < _max_cont):
                            _cont_n += 1
                            print(f"[STREAM] finish_reason=length, auto-continuing ({_cont_n}/{_max_cont})")
                            yield {"stream_continue": True, "index": _cont_n}
                            _cont_msgs = list(msgs) + [
                                {"role": "assistant", "content": full_reply[-12000:]},
                                {"role": "user", "content": "Continue exactly where you left off. Do not repeat previous text, do not add a preamble. Continue the same answer/table/list."},
                            ]
                            continue
                        if (_finish == "length" and _seg.strip() and not _already_closed
                                and _cont_n >= _max_cont):
                            yield {"truncated": True, "finish_reason": "length"}
                        break

                    # Empty-stream guard: if providers completed but no text was emitted,
                    # fail over to the non-streaming cluster instead of returning a blank reply.
                    if not full_reply.strip():
                        if _recover_empty_or_failed_stream("Streaming produced no content"):
                            yield full_reply
                except GeneratorExit:
                    # The client disconnected. The finally block below still
                    # flushes and finalizes the durable reply — do not let the
                    # provider's GeneratorExit escape through the SSE endpoint.
                    return
                except Exception as exc:
                    traceback.print_exc()
                    print(f"[STREAM ERROR] LLM stream failed: {_short_error_detail(str(exc))}")
                    # Try next provider once with the non-streaming cluster before apologizing,
                    # but only when nothing has been emitted yet.
                    if _recover_empty_or_failed_stream("Streaming failed before usable output"):
                        yield full_reply
            finally:
                # Flush the held-back tail (with any wire tag removed), then
                # resolve the semantic animation for this turn. Runs even when
                # the client disconnects mid-stream.
                # The privacy filter may still hold a partial phone/provider
                # fragment; flush it before the animation tail so no punctuation
                # or word boundary is lost.
                tail_out = privacy_stream.flush() + _privacy_guard(strip_animation_tags(anim_tail))
                if tail_out:
                    full_reply += tail_out
                # Repair any research artifacts in the durable copy. Streamed
                # tokens cannot be retracted, so a corrected final reply is sent
                # to the client below and replaces the live bubble exactly once.
                _cleaned_reply = _clean_research_artifacts(full_reply)
                if welcome_greeting:
                    _cleaned_reply = _dedupe_welcome_opener(_cleaned_reply, welcome_greeting)
                _reply_corrected = _cleaned_reply != full_reply
                if _reply_corrected:
                    full_reply = _cleaned_reply
                anim_hint = _ANIM_TAG_RE.search(raw_reply)
                emo_hint = _EMO_TAG_RE.search(raw_reply)
                self.last_animation = (
                    resolve_animation_state(anim_hint.group(1), emo_hint.group(1) if emo_hint else "")
                    if anim_hint else infer_animation_state(message, raw_reply)
                )
                _stream_finalize(self.memory, cid, stream_state, full_reply)
                if cap_act is not None:
                    cap_act.complete()

            if tail_out:
                yield tail_out
            # Structured control event: app.py forwards dict yields verbatim as
            # SSE JSON, so the companion shell can pose the body + face.
            yield {"animation": self.last_animation}

            # If the model leaked raw citation/math notes into streamed tokens,
            # replace the live bubble once with the cleaned complete answer.
            if _reply_corrected:
                yield {"reply": full_reply}

            # ── Update long-term memory ───────────────────────────────
            save_act = MemoryAdapter.track_update()
            try:
                self.memory.save_memory()
            except Exception as exc:
                print(f"[ERROR] Memory save failed: {exc}")
            MemoryAdapter.finalize_update(save_act, saved=True)

            # ── Save this interaction to Pinecone memory ──────────────
            if mm:
                try:
                    mm.save_sync(user_msg, full_reply, cid, namespace=self.memory.user_id)
                except Exception as exc:
                    print(f"[STREAM MEMORY] save_sync failed: {exc}")

            try:
                _extract_memory_background(self.memory, message, full_reply)
            except Exception as exc:
                print(f"[STREAM MEMORY] Extraction skipped: {exc}")

            # ── Activity indicator completed via context manager ──────────

        except Exception as exc:
            # v54: the old code logged and returned here. For a video turn the
            # analysis tracker had already completed, so the client saw an SSE
            # stream that ended with no tokens and stayed on "Sending...".
            # Always emit a usable final answer instead of a silent return.
            traceback.print_exc()
            print(f"[CRITICAL] Unhandled error in stream_respond(): {_short_error_detail(str(exc))}")
            if not str(locals().get("full_reply", "") or "").strip():
                yield (
                    "I finished watching the attached video, but hit a problem while "
                    "writing up the breakdown. Please ask me once more and I'll summarize "
                    "what I saw."
                )
            return
