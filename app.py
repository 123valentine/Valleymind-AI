"""Enhanced Flask app with Pinecone-backed session handling.

This file combines the clean, modern structure from valleymind-backend/app.py
with the advanced session handling functions from the previous version,
adapted for Pinecone-backed architecture.
"""

import base64
import gzip
import hashlib
import io
import json
import math
import os
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock, Thread
from urllib.parse import quote
import requests
import urllib.request
import urllib.error

from dotenv import load_dotenv

# Local runs must match Render: load project-root .env before provider setup.
load_dotenv(Path(__file__).resolve().parent / ".env")

from flask import Flask, Response, jsonify, redirect, request, send_file, send_from_directory, session, stream_with_context
from werkzeug.security import check_password_hash, generate_password_hash

from core.activity_v2 import (
    create_activity_session,
    clear_current_session,
    track_activity,
)
from core.activity_adapters import drain_sse_activities
from core.brain import (
    MarcusBrain,
    _call_llm_cluster,
    _CHAT_SYSTEM_PROMPT,
    asset_clarification_message,
    asset_generation_copy,
    asset_request_key,
    clean_user_display_text,
    classify_cpu_media_request,
    classify_video_intent,
    get_pending_asset_request,
    has_video_edit_attachment,
    is_cpu_faceswap_request,
    is_photo_overlay_request,
    merge_pending_asset_request,
    needs_asset_clarification,
    needs_reference_edit_clarification,
    pop_pending_asset_request,
    wants_reference_image_edit,
    remember_pending_asset_request,
    _privacy_guard,
)
from core.config import PROJECT_ROOT, get_config
from core.db import auth_tokens_collection, app_config_collection, chats_collection, get_db, studio_runs_collection, usage_collection, users_collection
from core.image_gen import REFERENCE_EDIT_RETRY_MESSAGE
from core.media_manager import get_media_manager
from core import hf_connectors
from core import video_editor as massive_storage
from core.photo_enhance import (
    REMOVE_BG_MODES,
    enhance_photo_bytes,
    make_preview_data_uri,
    remove_background_bytes,
)
from core.router import RouteDecision, get_router
from core.seo import PUBLIC_PAGES as SEO_PAGE_REGISTRY
from core.seo import URL_ALIASES as SEO_URL_ALIASES
from core.seo import robots_txt as seo_robots_body
from core.seo import sitemap_xml as seo_sitemap_body
from core.seo import render_page as seo_render_page
from core.vision import get_vision_service
from core.tts import speak_marcus
from core.video_dispatcher import get_video_dispatcher, public_video_error
from core import ai_builder
from core import file_gen
from core import template_library as tpllib
import core.template_render as tr
import core.provider_manager as pm
from core.provider_manager import (
    normalize_provider_id, telemetry_snapshot, record_provider_ping,
    record_provider_call, get_provider_pings, get_provider_metrics,
    get_configured_providers, get_provider_statuses,
)

# ── Load .env for local dev ──────────────────────────────────────────────
_env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.isfile(_env_path):
    with open(_env_path, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if not _line or _line.startswith("#") or "=" not in _line:
                continue
            _key, _val = _line.split("=", 1)
            _key = _key.strip()
            _val = _val.strip().strip("\"'")
            if _key and not os.environ.get(_key):
                os.environ[_key] = _val


# ── Real MongoDB connection calls -> live telemetry ───────────────────────
_RAW_GET_DB = get_db


def get_db(*args, **kwargs):
    """Instrumented get_db: every real DB connection attempt updates MongoDB."""
    started = time.time()
    db = None
    error = None
    try:
        db = _RAW_GET_DB(*args, **kwargs)
        return db
    except Exception as exc:
        error = str(exc)[:500]
        raise
    finally:
        ok = db is not None and error is None
        try:
            record_provider_call(
                provider_id="mongodb", ok=ok, capability="database",
                pipeline="mongodb", latency_ms=(time.time() - started) * 1000.0,
                error=(None if ok else (error or "database unavailable")),
            )
        except Exception:
            pass


app = Flask(__name__, static_folder=str(PROJECT_ROOT / "static"), static_url_path='/static')
print(f"[TRACE BOOT] app.root_path = {app.root_path}")
print(f"[TRACE BOOT] app.static_folder = {app.static_folder}")
print(f"[TRACE BOOT] PROJECT_ROOT = {PROJECT_ROOT}")
app.permanent_session_lifetime = timedelta(days=30)
# Hard ceiling on request bodies. Video uploads are the only large payload and a
# phone can easily produce 200MB+, which a 512MB instance cannot absorb.
try:
    _max_upload_mb = float(os.getenv("VIDEO_UPLOAD_MAX_MB", "100"))
except (TypeError, ValueError):
    _max_upload_mb = 100.0
app.config["MAX_CONTENT_LENGTH"] = int(_max_upload_mb * 1024 * 1024) + (2 * 1024 * 1024)

# ── CORS (commented out — frontend is now served from the same origin) ──────
# from flask_cors import CORS
# allowed_origins = [
#     "http://127.0.0.1:3000",
#     "http://localhost:3000",
#     "https://valleymind-ai.vercel.app",
# ]
# CORS(app, supports_credentials=True, origins=allowed_origins)

# Cache Marcus per authenticated user so memory never leaks across accounts.
_cache_marcus_by_user = {}
_auth_tokens = {}
_suggestion_times = {}
_auth_attempt_times = {}   # {(ip, endpoint): [datetime]} — auth brute-force guard
_marcus_lock = Lock()
_users_lock = Lock()
_users_file = PROJECT_ROOT / "memory_data" / "auth_users.json"
_session_secret_file = PROJECT_ROOT / "memory_data" / "session_secret.key"
_tts_folder = PROJECT_ROOT / "memory_data" / "tts"
_suggestions_file = PROJECT_ROOT / "memory_data" / "suggestions.json"
_admin_whatsapp_number = "234915170571"


def _get_auth_token(token: str) -> dict:
    """Resolve a bearer token to its auth record. Mongo first, in-memory cache as fallback."""
    if not token:
        return {}
    coll = auth_tokens_collection()
    if coll is not None:
        try:
            doc = coll.find_one({"_id": token})
            if doc:
                auth = {
                    "user_id": doc.get("user_id", ""),
                    "email": doc.get("email", ""),
                    "is_creator": doc.get("is_creator", False),
                }
                _auth_tokens[token] = auth
                return auth
        except Exception as exc:
            print(f"[ERROR] Mongo _get_auth_token failed, using local cache: {exc}")
    return _auth_tokens.get(token, {})


def _set_auth_token(token: str, data: dict):
    """Persist a bearer token so it survives process restarts, not just in-memory."""
    _auth_tokens[token] = data
    coll = auth_tokens_collection()
    if coll is not None:
        try:
            doc = dict(data)
            doc["_id"] = token
            doc["created_at"] = datetime.now(timezone.utc)
            coll.replace_one({"_id": token}, doc, upsert=True)
        except Exception as exc:
            print(f"[ERROR] Mongo _set_auth_token failed, token cached locally only: {exc}")


def _delete_auth_token(token: str):
    _auth_tokens.pop(token, None)
    coll = auth_tokens_collection()
    if coll is not None:
        try:
            coll.delete_one({"_id": token})
        except Exception as exc:
            print(f"[ERROR] Mongo _delete_auth_token failed: {exc}")


def _load_session_secret() -> str:
    configured = os.getenv("SECRET_KEY", "").strip() or os.getenv("FLASK_SECRET_KEY", "").strip()
    if configured:
        return configured

    coll = app_config_collection()
    if coll is not None:
        try:
            doc = coll.find_one({"_id": "session_secret"})
            if not doc or not doc.get("value"):
                # $setOnInsert so concurrent workers racing here converge on
                # one winner's value instead of each generating their own.
                coll.update_one(
                    {"_id": "session_secret"},
                    {"$setOnInsert": {"value": secrets.token_hex(32)}},
                    upsert=True,
                )
                doc = coll.find_one({"_id": "session_secret"})
            if doc and doc.get("value"):
                return str(doc["value"])
        except Exception as exc:
            print(f"[WARNING] Mongo session secret unavailable, falling back to local file: {exc}")

    try:
        _session_secret_file.parent.mkdir(parents=True, exist_ok=True)
        if _session_secret_file.exists():
            return _session_secret_file.read_text(encoding="utf-8").strip()
        generated = secrets.token_hex(32)
        _session_secret_file.write_text(generated, encoding="utf-8")
        return generated
    except OSError as exc:
        print(f"[WARNING] Failed to persist Flask session secret: {exc}")
        return secrets.token_hex(32)


app.secret_key = _load_session_secret()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE=os.getenv("SESSION_COOKIE_SAMESITE", "None"),
    SESSION_COOKIE_SECURE=True,
)


# ── Auth migration on startup (dry-run first, then apply) ──────────────────
def _run_auth_migration():
    """Run the unified auth migration at startup.  First performs a dry-run
    to report what WOULD change, then applies the changes.  Records in
    DELETE_IDS are removed.  All output goes to stdout for operator
    visibility.  Failures are caught and logged -- the app must never
    refuse to start because of a migration issue."""
    from core.auth_migration import DELETE_IDS, normalize_user_records
    coll = users_collection()
    if coll is None:
        print("[AUTH_MIGRATE] MongoDB unavailable -- skipping startup migration")
        return
    try:
        # Phase 1: dry-run
        dry = normalize_user_records(coll, dry_run=True)
        print(f"[AUTH_MIGRATE] dry-run: scanned={dry['scanned']} would_modify={dry['would_modify']}"
              f" would_delete={dry['would_delete']}"
              f" verified_kept={dry['verified_kept']}"
              f" unverified_normalized={dry['unverified_normalized']}"
              f" legacy_fields_removed={dry['legacy_fields_removed']}"
              f" email_mirrored={dry['email_mirrored']}"
              f" errors={dry['errors']}")
        if dry.get("would_delete"):
            print(f"[AUTH_MIGRATE] delete_ids: {sorted(DELETE_IDS)}")
        # Per-record detail for operator review
        for rec in dry.get("records", []):
            if rec.get("changes"):
                tag = " [DELETE]" if rec.get("deleted") else ""
                print(f"[AUTH_MIGRATE]   {_id_summary(rec['_id'])} changes={len(rec['changes'])}{tag}")
                for ch in rec["changes"]:
                    print(f"[AUTH_MIGRATE]     {ch['field']}: {ch['old']} -> {ch['new']} ({ch['reason']})")

        # Phase 2: apply (only if there are changes or deletions)
        if dry["would_modify"] > 0 or dry["would_delete"] > 0:
            applied = normalize_user_records(coll, dry_run=False)
            print(f"[AUTH_MIGRATE] applied: modified={applied['actually_modified']}"
                  f" deleted={applied['actually_deleted']}"
                  f" verified_kept={applied['verified_kept']}"
                  f" unverified_normalized={applied['unverified_normalized']}"
                  f" legacy_fields_removed={applied['legacy_fields_removed']}"
                  f" email_mirrored={applied['email_mirrored']}"
                  f" errors={applied['errors']}")
        else:
            print("[AUTH_MIGRATE] all records already canonical -- no changes needed")
    except Exception as exc:
        print(f"[AUTH_MIGRATE] startup migration failed (non-fatal): {exc}")


def _id_summary(doc_id) -> str:
    """Compact repr of a user _id (email) for migration logs.  No secrets."""
    s = str(doc_id or "")
    at = s.find("@")
    if at > 0:
        return s[:at + 1] + "***"
    return s[:12] + "***" if len(s) > 12 else s


# The startup migration is intentionally NOT run here: it is scheduled off the
# boot path further down this module (see "Background workers") so a slow or
# offline MongoDB can never delay the port from binding.


# Jinja helper used by the marketing templates' footer copyright year.
@app.template_filter("utcnow_year")
def _utcnow_year_filter(_value=None):
    return datetime.now(timezone.utc).year


def _safe_user_id(email: str) -> str:
    normalized = (email or "").strip().lower()
    local = normalized.split("@", 1)[0]
    if local.startswith("test_user_"):
        suffix = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
        return f"test_user_{suffix}"
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]


def _load_users() -> dict:
    coll = users_collection()
    if coll is not None:
        try:
            users = {}
            for doc in coll.find({}):
                email = doc.pop("_id", None)
                if email:
                    users[email] = doc
            return users
        except Exception as exc:
            print(f"[ERROR] Mongo _load_users failed, falling back to local file: {exc}")

    try:
        if _users_file.exists():
            with open(_users_file, "r", encoding="utf-8") as file:
                data = json.load(file)
            if isinstance(data, dict):
                return data
    except (json.JSONDecodeError, OSError) as exc:
        print(f"[ERROR] Failed to load auth users: {exc}")
    return {}


def _save_users(users: dict):
    coll = users_collection()
    if coll is not None:
        try:
            for email, record in users.items():
                doc = dict(record)
                doc["_id"] = email
                coll.replace_one({"_id": email}, doc, upsert=True)
            return
        except Exception as exc:
            print(f"[ERROR] Mongo _save_users failed, falling back to local file: {exc}")

    try:
        _users_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = str(_users_file) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as file:
            json.dump(users, file, indent=2)
        os.replace(tmp, _users_file)
    except OSError as exc:
        print(f"[ERROR] Failed to save auth users: {exc}")


def _current_auth() -> dict:
    user_id = str(session.get("user_id") or "").strip()
    email = str(session.get("email") or "").strip()
    if user_id:
        return {"user_id": user_id, "email": email}

    # Fallback 1: headers (X-Session-Token / Authorization: Bearer)
    token = str(
        request.headers.get("X-Session-Token")
        or request.headers.get("Authorization", "").replace("Bearer ", "", 1)
        or ""
    ).strip()
    if token:
        auth = _get_auth_token(token)
        if auth and auth.get("user_id"):
            session.permanent = True
            session["user_id"] = auth.get("user_id", "")
            session["email"] = auth.get("email", "")
            session["user"] = {"id": auth.get("user_id", ""), "email": auth.get("email", "")}
            return auth

    # Fallback 2: POST JSON body (for clients that cannot send cookies on POST)
    if request.method == "POST" and request.content_type and "json" in request.content_type:
        try:
            body_token = str((request.get_json(silent=True) or {}).get("session_token") or "").strip()
            if body_token:
                auth = _get_auth_token(body_token)
                if auth and auth.get("user_id"):
                    session.permanent = True
                    session["user_id"] = auth.get("user_id", "")
                    session["email"] = auth.get("email", "")
                    session["user"] = {"id": auth.get("user_id", ""), "email": auth.get("email", "")}
                    return auth
        except Exception:
            pass

    return {}


def _current_user_id() -> str:
    return str(_current_auth().get("user_id") or "").strip()


def _sanitize_screen_frame(value, max_bytes=4 * 1024 * 1024):
    """Coerce/validate an optional screen-context frame payload.

    Only well-formed 'data:image/*;base64,' data URIs under a hard size cap
    are accepted. Anything else (empty, wrong scheme, oversize, malformed
    base64) is rejected by returning "" so the chat request proceeds WITHOUT
    any frame. The caller passes the result to the existing brain for the
    current turn only (persist_image_data=False) — frames are never written
    to long-term memory.
    """
    if not value:
        return ""
    text = str(value).strip()
    if not text.lower().startswith("data:image/"):
        return ""
    if ";base64," not in text:
        return ""
    if len(text) > max_bytes:
        return ""
    try:
        # Validate the base64 payload strictly (validate=True rejects padding,
        # non-alphabet characters and length violations in a fail-closed way).
        base64.b64decode(text.split(",", 1)[1], validate=True)
    except Exception:
        return ""
    return text


def _require_login_only():
    """Require an authenticated session but do NOT check email verification.
    Use this only for auth-related endpoints (verify, resend, OTP, etc.)
    where the user must be able to interact before their email is verified."""
    user_id = _current_user_id()
    if not user_id:
        return "", (jsonify({"status": "error", "message": "Login required"}), 401)
    return user_id, None


def _require_login():
    """THE single server-side gate for normal application access.

    Requires an authenticated session AND ValleyMind email verification.
    Verification must be literally True on the user record — missing, NULL,
    or malformed state is UNVERIFIED (see core/auth_migration.py). A session
    without an email address is also gated: credentials alone never grant
    access. Unverified users receive a 403 with needs_verification=true so
    the frontend routes them to the verification screen. Auth-related
    endpoints (verify / resend / OTP) use _require_login_only instead so
    an unverified user can complete verification.

    Hardened guards (fail-closed):
      1. user_id must be non-empty (session/token present).
      2. email must be non-empty after strip (sessions without email cannot
         pass — credentials alone never grant access).
      3. User record must exist AND be a dict (deleted/phantom records).
      4. is_verified_record must return literally True (not truthy, not
         string "true", not missing — see auth_migration.is_verified_record).
    Every guard defaults to DENIED. No bypass path exists."""
    from core.auth_migration import is_verified_record

    # ── Guard 1: session must identify a user ───────────────────
    user_id = _current_user_id()
    if not user_id:
        return "", (jsonify({"status": "error", "message": "Login required"}), 401)

    # ── Guard 2: session must carry a non-empty email ───────────
    #    A session with a user_id but no email is a stale/incomplete
    #    session.  Credentials alone must never grant application access.
    auth = _current_auth()
    email = str(auth.get("email") or "").strip().lower()
    if not email:
        return "", (jsonify({
            "status": "error",
            "message": "Email verification required",
            "needs_verification": True,
            "email": "",
        }), 403)

    # ── Guard 3: user record must exist and be a dict ───────────
    #    If the users collection is down or the record was deleted,
    #    _load_users() returns {} — .get() yields None — which is
    #    unverified.  A non-dict record (corrupt storage) is also
    #    unverified.
    user_rec = _load_users().get(email)

    # ── Guard 4: is_verified_record must be literally True ──────
    #    Missing field, None, False, int, string "true", empty dict,
    #    or any other non-True value → denied.  is_verified_record()
    #    is the single predicate; never substitute a truthiness check.
    #    Bypassed when EMAIL_VERIFICATION_ENABLED is False (temporarily
    #    disabled until a verified sending domain is configured).
    if EMAIL_VERIFICATION_ENABLED and not is_verified_record(user_rec):
        return "", (jsonify({
            "status": "error",
            "message": "Email verification required",
            "needs_verification": True,
            "email": email,
        }), 403)

    return user_id, None


def _append_suggestion(entry: dict):
    try:
        _suggestions_file.parent.mkdir(parents=True, exist_ok=True)
        suggestions = []
        if _suggestions_file.exists():
            with open(_suggestions_file, "r", encoding="utf-8") as file:
                data = json.load(file)
            if isinstance(data, list):
                suggestions = data
        suggestions.append(entry)
        tmp = str(_suggestions_file) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as file:
            json.dump(suggestions[-500:], file, indent=2)
        os.replace(tmp, _suggestions_file)
    except (json.JSONDecodeError, OSError) as exc:
        print(f"[ERROR] Failed to save suggestion: {exc}")


def _sanitize_suggestion(text: str) -> str:
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", str(text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:2000]


def _suggestion_rate_limited(user_id: str) -> bool:
    now = datetime.now()
    window_start = now - timedelta(minutes=1)
    recent = [
        item for item in _suggestion_times.get(user_id, [])
        if item > window_start
    ]
    _suggestion_times[user_id] = recent
    if len(recent) >= 5:
        return True
    recent.append(now)
    return False


def _whatsapp_url(email: str, text: str) -> str:
    message = (
        "Valleymind-AI suggestion\n"
        f"From: {email or 'unknown user'}\n"
        f"Message: {text}"
    )
    return f"https://wa.me/{_admin_whatsapp_number}?text={quote(message)}"


CREATOR_EMAIL = "egbujievalentine@gmail.com"
CREATOR_NAME = "Egbujie Valentine (K)"
CREATOR_TITLE = "Founder and Head of Valley Mind-AI"

# ── Password-reset tokens, email, and auth rate limiting ─────────────────────
# Reset is email-based and token-only: a fresh, single-use, time-limited token
# emailed to the account owner. There is deliberately NO security-question or
# any other reset path — the old shared-answer scheme was an account-takeover
# hole (every account had the same answer) and has been removed entirely.

MIN_PASSWORD_LEN = 8
RESET_TOKEN_TTL = timedelta(minutes=30)
# Transactional email challenges (verification + OTP). Only hashes are stored;
# see core/auth_codes.py and core/email_service.py.
VERIFY_TTL = timedelta(minutes=30)
OTP_TTL = timedelta(minutes=10)
EMAIL_RESEND_COOLDOWN = 50   # seconds between resends per account (anti-spam)
MAX_CODE_ATTEMPTS = 5

# ── Email verification gate ────────────────────────────────────────────────
# When False (the default) the OTP / email-verification requirement is
# bypassed: new sign-ups and Google log-ins are immediately usable, and
# existing unverified accounts are not blocked.  All OTP / Resend code is
# preserved and can be re-enabled by setting this to "true".
EMAIL_VERIFICATION_ENABLED = os.getenv(
    "EMAIL_VERIFICATION_ENABLED", "false"
).strip().lower() in ("true", "1", "yes")

# All transactional + promotional mail runs through core/email_service.py
# (Resend HTTP API). Config lives there: RESEND_API_KEY, EMAIL_FROM, etc.
APP_BASE_URL = (
    os.getenv("APP_BASE_URL", "").strip()
    or os.getenv("SITE_URL", "").strip()
    or "https://valleymind-ai-opms.onrender.com"
).rstrip("/")


def _hash_token(token: str) -> str:
    """sha256 hex of a reset token — only the hash is ever stored."""
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def _client_ip() -> str:
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.remote_addr or "unknown"


def _auth_rate_limited(endpoint: str) -> bool:
    """Max 5 requests per IP per 15 min for a given auth endpoint. In-memory
    (single worker); True means refuse the caller with HTTP 429."""
    now = datetime.now()
    window_start = now - timedelta(minutes=15)
    key = (_client_ip(), endpoint)
    recent = [t for t in _auth_attempt_times.get(key, []) if t > window_start]
    if len(recent) >= 5:
        _auth_attempt_times[key] = recent
        return True
    recent.append(now)
    _auth_attempt_times[key] = recent
    return False


def _is_creator(email: str) -> bool:
    return str(email or "").strip().lower() == CREATOR_EMAIL


def _derive_initial_user_name(email: str) -> str:
    if _is_creator(email):
        return CREATOR_NAME
    local = str(email or "").split("@", 1)[0].strip().lower()
    if not local:
        return ""
    if "valentine" in local:
        return "Valentine"
    cleaned = re.sub(r"[^a-z]+", " ", local).strip()
    if not cleaned:
        return ""
    return cleaned.split()[-1].capitalize()


# ── SESSION HANDLING FUNCTIONS (adapted for Pinecone-backed architecture) ───────────────────────────────────────────────

def _stringify_timestamp(value) -> str:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value or "")


def _normalize_session_doc(doc: dict) -> dict:
    """Normalize session records from chat_sessions or chats collections."""
    if not isinstance(doc, dict):
        return {}
    chat_id = str(doc.get("chat_id") or doc.get("session_id") or "").strip()
    if not chat_id:
        return {}
    title = str(doc.get("title") or "Untitled Thread").strip() or "Untitled Thread"
    last_updated = _stringify_timestamp(
        doc.get("last_updated") or doc.get("last_activity") or doc.get("created_at")
    )
    created_at = _stringify_timestamp(doc.get("created_at")) or last_updated
    try:
        message_count = int(doc.get("message_count") or 0)
    except (TypeError, ValueError):
        message_count = 0
    return {
        "chat_id": chat_id,
        "session_id": chat_id,
        "title": title,
        "message_count": message_count,
        "last_updated": last_updated,
        "created_at": created_at,
    }


def _session_sort_key(session: dict):
    raw = session.get("last_updated") or session.get("created_at") or ""
    if hasattr(raw, "isoformat"):
        return raw.isoformat()
    return str(raw)


def _merge_session_records(existing: dict, incoming: dict) -> dict:
    """Merge two normalized session records, preferring richer metadata."""
    merged = dict(existing)
    generic_titles = {"", "New Chat", "Untitled Thread"}
    if incoming.get("title") and incoming["title"] not in generic_titles:
        if merged.get("title") in generic_titles or not merged.get("title"):
            merged["title"] = incoming["title"]
    merged["message_count"] = max(
        int(merged.get("message_count") or 0),
        int(incoming.get("message_count") or 0),
    )
    if _session_sort_key(incoming) > _session_sort_key(merged):
        merged["last_updated"] = incoming.get("last_updated") or merged.get("last_updated")
    return merged


# ── SESSION INDEX HANDLING FOR PINECONE BACKED ARCHITECTURE ──────────────────────────────────────────────────────────────

_sessions_index_template = str(PROJECT_ROOT / "memory_data" / "users" / "{user_id}" / "sessions_index.json")


def _sessions_index_path(user_id: str):
    return Path(_sessions_index_template.replace("{user_id}", user_id))


def _load_sessions_index(user_id: str) -> list:
    fpath = _sessions_index_path(user_id)
    try:
        if fpath.exists():
            with open(fpath, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
    except (json.JSONDecodeError, OSError) as exc:
        print(f"[ERROR] Failed to load sessions index: {exc}")
    return []


def _save_sessions_index(user_id: str, sessions: list):
    try:
        fpath = _sessions_index_path(user_id)
        fpath.parent.mkdir(parents=True, exist_ok=True)
        tmp = str(fpath) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(sessions, f, indent=2, ensure_ascii=False)
        os.replace(tmp, fpath)
    except OSError as exc:
        print(f"[ERROR] Failed to save sessions index: {exc}")


def _list_user_sessions(user_id: str) -> list:
    """List all sessions for a user, sorted by last_updated descending."""
    if not user_id:
        return []

    coll = chats_collection()
    if coll is not None:
        try:
            cursor = coll.find({"user_id": user_id}, {"messages": 0}).sort("last_activity", -1)
            normalized = [_normalize_session_doc(doc) for doc in cursor]
            return [doc for doc in normalized if doc]
        except Exception as exc:
            print(f"[ERROR] Mongo _list_user_sessions failed, falling back to local index: {exc}")

    try:
        sessions = _load_sessions_index(user_id)
        normalized_sessions = []
        for doc in sessions:
            normalized = _normalize_session_doc(doc)
            if normalized:
                normalized_sessions.append(normalized)
        merged_sessions = []
        seen_ids = set()
        for session_doc in normalized_sessions:
            chat_id = session_doc.get("chat_id")
            if chat_id and chat_id not in seen_ids:
                seen_ids.add(chat_id)
                merged_sessions.append(session_doc)
            elif chat_id and chat_id in seen_ids:
                for existing in merged_sessions:
                    if existing.get("chat_id") == chat_id:
                        merged = _merge_session_records(existing, session_doc)
                        existing.clear()
                        existing.update(merged)
        merged_sessions.sort(key=_session_sort_key, reverse=True)
        return merged_sessions
    except Exception as exc:
        print(f"[ERROR] Failed to list user sessions: {exc}")
        return []


def _upsert_chat_session_meta(user_id: str, chat_id: str, title: str = "", message_count: int = 0):
    """Update or create session metadata in sessions index."""
    coll = chats_collection()
    if coll is not None:
        try:
            now = datetime.now(timezone.utc)
            set_fields = {"user_id": user_id, "last_activity": now}
            if title:
                set_fields["title"] = title
            update = {
                "$set": set_fields,
                "$max": {"message_count": message_count},
                "$setOnInsert": {"chat_id": chat_id, "created_at": now},
            }
            if not title:
                update["$setOnInsert"]["title"] = "New Chat"
            coll.update_one({"chat_id": chat_id}, update, upsert=True)
            return
        except Exception as exc:
            print(f"[ERROR] Mongo _upsert_chat_session_meta failed, falling back to local index: {exc}")

    try:
        now = datetime.now(timezone.utc).isoformat()
        sessions = _load_sessions_index(user_id)
        found = False
        for session_doc in sessions:
            if session_doc.get("chat_id") == chat_id:
                if title:
                    session_doc["title"] = title
                session_doc["last_activity"] = now
                session_doc["message_count"] = max(session_doc.get("message_count", 0), message_count)
                found = True
                break
        if not found:
            session_doc = {
                "chat_id": chat_id,
                "title": title or "New Chat",
                "user_id": user_id,
                "created_at": now,
                "last_activity": now,
                "message_count": message_count,
            }
            sessions.append(session_doc)
        sessions.sort(key=lambda x: x.get("last_activity", ""), reverse=True)
        _save_sessions_index(user_id, sessions)
    except Exception as exc:
        print(f"[ERROR] Failed to upsert session meta: {exc}")


def _delete_chat_session_meta(user_id: str, chat_id: str):
    """Delete session metadata from sessions index."""
    coll = chats_collection()
    if coll is not None:
        try:
            coll.delete_one({"chat_id": chat_id, "user_id": user_id})
            return
        except Exception as exc:
            print(f"[ERROR] Mongo _delete_chat_session_meta failed, falling back to local index: {exc}")

    try:
        sessions = _load_sessions_index(user_id)
        sessions = [s for s in sessions if s.get("chat_id") != chat_id]
        _save_sessions_index(user_id, sessions)
    except Exception as exc:
        print(f"[ERROR] Failed to delete session meta: {exc}")


# ── REST OF THE MODERN APP (adapted from valleymind-backend/app.py) ────────────────────────────────────────────────

def load_marcus(user_id: str):
    user_id = str(user_id or "").strip()
    if not user_id:
        return None

    return load_persona_brain(user_id, "marcus")


VALID_PERSONAS = ("marcus", "elena", "angelina")


def normalize_persona(value: str) -> str:
    """Only the three known crew members; anything else falls back to Marcus."""
    p = str(value or "").strip().lower()
    return p if p in VALID_PERSONAS else "marcus"


_VOICE_GENDER = {
    "joe_piper": "male", "guy": "male", "christopher": "male",
    "kristin_piper": "female", "ljspeech_piper": "female", "aria": "female", "jenny": "female",
}
_PERSONA_ALLOWED_GENDER = {
    "marcus": "male", "elena": "female", "angelina": "female", "companion": "female",
}
_PERSONA_DEFAULT_FREE_VOICE = {
    "marcus": "joe_piper", "elena": "ljspeech_piper", "angelina": "kristin_piper", "companion": "jenny",
}

def _voice_allowed_for_persona(persona: str, voice_id: str) -> bool:
    vid = str(voice_id or "").strip().lower()
    expected = _PERSONA_ALLOWED_GENDER.get(str(persona or "").strip().lower())
    return bool(vid) and expected is not None and _VOICE_GENDER.get(vid) == expected

def _persona_voice_selection(user_id: str, persona: str) -> str:
    """Saved FREE voice id for *persona*: Piper or Edge, else "".

    Read server-side from the authenticated user's cloud settings. The value is
    validated against the shared free-voice allowlist here, so the route never
    trusts a client-supplied path/URL/model name and never wipes a valid Edge
    assignment just because it isn't Piper. Legacy paid ids normalize to "" and
    the free persona default is used instead (Qwen is opt-in only).
    Wrong-gender assignments are ignored and reset to the persona default.
    """
    try:
        section = _get_section_settings(user_id, "cloud")
        chosen = (section or {}).get("persona_voices") or {}
        if not isinstance(chosen, dict):
            return ""
        voice_id = str(chosen.get(persona) or "").strip().lower()
    except Exception as exc:
        print(f"[TTS] could not read persona_voices: {exc}")
        return ""
    from core.tts import normalize_voice_id
    vid = normalize_voice_id(voice_id)
    if vid and not _voice_allowed_for_persona(persona, vid):
        print(f"[TTS] ignoring wrong-gender voice persona={persona} voice={vid}")
        return ""
    return vid


def load_persona_brain(user_id: str, persona: str = "marcus"):
    """Brain for a specific persona. Personality comes from that character's
    behavior.json, but long-term memory stays SHARED across all three — who is
    speaking changes the voice, not what the assistant knows about the user."""
    user_id = str(user_id or "").strip()
    if not user_id:
        return None
    persona = normalize_persona(persona)
    cache_key = f"{user_id}:{persona}"

    with _marcus_lock:
        cached = _cache_marcus_by_user.get(cache_key)
    if cached is not None:
        return cached

    behavior_path = PROJECT_ROOT / "character" / persona / "behavior.json"
    # Shared memory path for every persona (deliberately the marcus folder) so
    # user facts never fragment per-voice.
    memory_path = PROJECT_ROOT / "memory_data" / "users" / user_id / "marcus" / "long_term.json"

    if not behavior_path.exists():
        print(f"[ERROR] behavior.json not found for persona '{persona}' at {behavior_path}")
        return None

    try:
        brain = MarcusBrain(
            memory_file=str(memory_path),
            behavior_file=str(behavior_path),
        )
        with _marcus_lock:
            _cache_marcus_by_user[cache_key] = brain
        return brain
    except Exception as exc:
        print(f"[ERROR] Failed to instantiate '{persona}' brain: {exc}")
        return None


def _refresh_marcus_memory(marcus):
    try:
        marcus.memory.reload()
    except Exception as exc:
        print(f"[ERROR] Failed to refresh Marcus memory: {exc}")


def _initialize_user_memory(marcus, email: str):
    _refresh_marcus_memory(marcus)
    try:
        if not marcus.memory.get_user_name():
            marcus.memory.initialize_user_name(_derive_initial_user_name(email))
            marcus.memory.reload()
    except Exception as exc:
        print(f"[ERROR] Failed to initialize user memory: {exc}")


def _debug_user_memory(user_id: str, marcus):
    try:
        print("USER_ID:", user_id)
        print("USER_NAME:", marcus.memory.get_user_name())
    except Exception as exc:
        print(f"[ERROR] Failed to print memory debug logs: {exc}")


@app.route("/auth/status", methods=["GET"])
def auth_status():
    auth = _current_auth()
    user_id = str(auth.get("user_id") or "").strip()
    if not user_id:
        return jsonify({"authenticated": False})

    marcus = load_marcus(user_id)
    if marcus:
        _initialize_user_memory(marcus, auth.get("email", ""))
    email_auth = auth.get("email", "")
    _user_rec = _load_users().get(email_auth) if email_auth else None
    from core.auth_migration import is_verified_record
    return jsonify({
        "authenticated": True,
        "email": email_auth,
        "user_id": user_id,
        "character": "marcus",
        "memory_loaded": bool(marcus),
        "is_creator": _is_creator(email_auth),
        "email_verified": is_verified_record(_user_rec),
        "email_verification_enabled": EMAIL_VERIFICATION_ENABLED,
        "video_generation_enabled": _video_generation_enabled(),
    })


@app.route("/api/user/preferences", methods=["GET"])
def user_preferences():
    """Return the current user's stored preferences for frontend personalisation.
    Reads from the same long-term memory that feeds the LLM system prompt."""
    try:
        auth = _current_auth()
        user_id = str(auth.get("user_id") or "").strip()
        if not user_id:
            return jsonify({"preferences": {}}), 200

        marcus = load_marcus(user_id)
        if not marcus:
            return jsonify({"preferences": {}}), 200

        _initialize_user_memory(marcus, auth.get("email", ""))
        long_term = marcus.memory.get_full_memory() or {}
        prefs = long_term.get("preferences") or {}
        if not isinstance(prefs, dict):
            prefs = {}
        return jsonify({"preferences": prefs}), 200
    except Exception as exc:
        print(f"[USER_PREFS] Failed to load preferences: {exc}")
        return jsonify({"preferences": {}}), 200


def _new_chat_id() -> str:
    return f"marcus_{secrets.token_hex(8)}"


@app.route("/chat/history", methods=["GET"])
def chat_history():
    user_id, error = _require_login()
    print(f"[DEBUG] ChatHistory: user_id: {user_id}, error: {error}")
    if error:
        return error

    marcus = load_marcus(user_id)
    if not marcus:
        return jsonify({"status": "error", "message": "Marcus is not configured"}), 404
    _refresh_marcus_memory(marcus)

    chat_id = str(request.args.get("chat_id") or "").strip() or f"{marcus.profile.key}_main_chat"
    messages = marcus.memory.get_chat(chat_id)
    return jsonify({"status": "success", "messages": messages})


@app.route("/api/chat/messages", methods=["GET"])
def api_chat_messages_alias():
    user_id, error = _require_login()
    if error:
        return error

    marcus = load_marcus(user_id)
    if not marcus:
        return jsonify({"status": "error", "message": "Marcus is not configured"}), 404

    _refresh_marcus_memory(marcus)

    chat_id = str(
        request.args.get("session_id")
        or request.args.get("chat_id")
        or ""
    ).strip() or f"{marcus.profile.key}_main_chat"

    messages = marcus.memory.get_chat(chat_id)
    return jsonify({"status": "success", "messages": messages})


@app.route("/chat/sessions", methods=["GET"])
def chat_sessions():
    user_id, error = _require_login()
    if error:
        return error
    if not user_id:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401
    try:
        sessions = _list_user_sessions(user_id)
        return jsonify({"status": "success", "sessions": sessions})
    except Exception as exc:
        print(f"[ERROR] /chat/sessions failed: {exc}")
        return jsonify({
            "status": "error",
            "message": "Failed to load sessions",
            "sessions": [],
        }), 500


@app.route("/chat/sessions", methods=["POST"])
def chat_create_session():
    user_id, error = _require_login()
    if error:
        return error
    marcus = load_marcus(user_id)
    if not marcus:
        return jsonify({"status": "error", "message": "Marcus not configured"}), 404

    data = request.get_json(silent=True) or {}
    title = str(data.get("title") or "New Chat").strip()
    chat_id = str(data.get("chat_id") or "").strip() or _new_chat_id()

    try:
        session = marcus.memory.create_session(chat_id, title)
        _upsert_chat_session_meta(
            user_id,
            session["chat_id"],
            title=session["title"],
            message_count=0,
        )
        return jsonify({"status": "success", "session": {
            "chat_id": session["chat_id"],
            "session_id": session["chat_id"],
            "title": session["title"],
            "created_at": session["created_at"],
            "last_activity": session["last_activity"],
            "last_updated": session["last_activity"],
            "message_count": 0,
        }})
    except Exception as exc:
        print(f"[ERROR] Failed to create session: {exc}")
        return jsonify({"status": "error", "message": "Failed to create session"}), 500


@app.route("/chat/session/rename", methods=["POST"])
def rename_chat_session():
    user_id, error = _require_login()
    if error:
        return error
    marcus = load_marcus(user_id)
    if not marcus:
        return jsonify({"status": "error", "message": "Marcus not configured"}), 404

    data = request.get_json(silent=True) or {}
    chat_id = str(data.get("chat_id") or "").strip()
    new_title = str(data.get("title") or "").strip()

    if not chat_id or not new_title:
        return jsonify({"status": "error", "message": "chat_id and title are required"}), 400

    try:
        if hasattr(marcus.memory, "set_title"):
            marcus.memory.set_title(chat_id, new_title)
        elif hasattr(marcus.memory, "db_manager"):
            marcus.memory.db_manager.update_session_title(chat_id, new_title)
        _upsert_chat_session_meta(user_id, chat_id, title=new_title)
        return jsonify({"status": "success", "message": "Session renamed"})
    except Exception as exc:
        print(f"[ERROR] Failed to rename session '{chat_id}': {exc}")
        return jsonify({"status": "error", "message": "Failed to rename session"}), 500


@app.route("/chat/sessions/<chat_id>", methods=["DELETE"])
def chat_delete_session(chat_id):
    user_id, error = _require_login()
    if error:
        return error
    marcus = load_marcus(user_id)
    if not marcus:
        return jsonify({"status": "error", "message": "Marcus not configured"}), 404
    try:
        marcus.memory.delete_session(chat_id)
        _delete_chat_session_meta(user_id, chat_id)
        return jsonify({"status": "success"})
    except Exception as exc:
        print(f"[ERROR] Failed to delete session '{chat_id}': {exc}")
        return jsonify({"status": "error", "message": "Failed to delete session"}), 500


@app.route("/chat/sessions/<chat_id>/reaction", methods=["POST"])
def chat_session_reaction(chat_id):
    user_id, error = _require_login()
    if error:
        return error
    marcus = load_marcus(user_id)
    if not marcus:
        return jsonify({"status": "error", "message": "Marcus not configured"}), 404

    data = request.get_json(silent=True) or {}
    message_index = data.get("message_index")
    if message_index is None or not isinstance(message_index, int):
        return jsonify({"status": "error", "message": "message_index (int) is required"}), 400
    reaction = str(data.get("reaction") or "").strip() or ""
    if reaction not in ("up", "down", ""):
        return jsonify({"status": "error", "message": "reaction must be 'up', 'down', or empty"}), 400

    try:
        ok = marcus.memory.update_reaction(chat_id, message_index, reaction)
        if not ok:
            return jsonify({"status": "error", "message": "Invalid message_index"}), 404
        return jsonify({"status": "success"})
    except Exception as exc:
        print(f"[ERROR] Failed to update reaction: {exc}")
        return jsonify({"status": "error", "message": "Failed to update reaction"}), 500


@app.route("/suggestions", methods=["POST"])
def suggestions():
    user_id, error = _require_login()
    if error:
        return error

    data = request.get_json(silent=True) or {}
    text = _sanitize_suggestion(data.get("text") or "")
    if not text:
        return jsonify({"status": "error", "message": "Suggestion is required"}), 400
    if _suggestion_rate_limited(user_id):
        return jsonify({"status": "error", "message": "Please wait before sending another suggestion"}), 429

    auth = _current_auth()
    _append_suggestion({
        "user_id": user_id,
        "email": auth.get("email", ""),
        "text": text,
        "time": datetime.now().isoformat(),
    })
    return jsonify({
        "status": "success",
        "whatsapp_url": _whatsapp_url(auth.get("email", ""), text),
    })


@app.route("/tts/<path:filename>", methods=["GET"])
def tts_file(filename):
    # Clip names come from a hash (or the legacy local-speech prefix). Reject
    # separators/traversal before touching the filesystem.
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", filename) or ".." in filename:
        return ("not found", 404)
    local = _tts_folder / filename
    if local.is_file() and local.stat().st_size > 0:
        mimetype = "audio/mpeg" if filename.lower().endswith(".mp3") else "audio/wav"
        # conditional=True adds ETag/Last-Modified, honours If-None-Match and
        # sets Content-Length; send_file also streams Range requests.
        return send_file(local, mimetype=mimetype, conditional=True)
    # Persona TTS audio is cached in R2 under assets/tts/<filename>; hand back a
    # short-lived presigned link so the bytes stream straight from Cloudflare.
    try:
        from core import r2_storage
        key = f"assets/tts/{filename}"
        if r2_storage.available() and r2_storage.object_exists(key):
            return redirect(r2_storage.presigned_url(key, expires=3600), code=302)
    except Exception as exc:
        print(f"[TTS] R2 serve miss for {filename}: {exc}")
    return ("not found", 404)


@app.route("/api/files/generate", methods=["POST"])
def api_files_generate():
    """Generate a real downloadable file from a chat/client payload."""
    data = request.get_json(silent=True) or {}
    content = data.get("content", "")
    if content in (None, ""):
        content = data.get("text", "")
    fmt = str(data.get("format") or data.get("file_type") or "txt")
    title = str(data.get("title") or "ValleyMind Export")
    filename = str(data.get("filename") or "")
    try:
        meta = file_gen.generate_file(content, fmt, title=title, filename=filename)
    except Exception as exc:
        print(f"[FILE GEN] Generation failed: {exc}")
        return jsonify({"status": "error", "error": str(exc)}), 500
    return jsonify({
        "status": "success",
        **meta,
        "file_card": file_gen.file_card(meta),
    })


@app.route("/api/files/download/<file_id>", methods=["GET"])
def api_files_download(file_id):
    """Serve generated files as real attachments with a signed download token."""
    try:
        path, meta = file_gen.get_file(file_id, request.args.get("token", ""))
    except PermissionError:
        return jsonify({"status": "error", "error": "Invalid or missing download token."}), 403
    except FileNotFoundError:
        return jsonify({"status": "error", "error": "File not found."}), 404
    return send_file(
        path,
        as_attachment=True,
        download_name=meta["filename"],
        mimetype=meta["mimetype"],
        conditional=True,
        max_age=0,
    )


@app.route("/api/tts", methods=["POST"])
def api_tts():
    """Synthesise a persona's line server-side so it sounds identical on every
    device. Cached in R2; metered against the studio budget cap."""
    user_id, error = _require_login()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or "").strip()
    persona = normalize_persona(str(data.get("persona") or "marcus"))
    if not text:
        return jsonify({"status": "error", "message": "no text"}), 400
    # v58a: ONE free-first chain for preview and playback. The client may send a
    # catalog voice id (Piper or Edge), but it is canonicalised here — never a
    # path, URL, model file, or legacy paid id. The exact picked id is honoured.
    engine = str(data.get("engine") or "").strip().lower()
    profile = str(data.get("profile") or "").strip().lower()
    preview_voice = str(data.get("voice") or "").strip().lower()
    from core.tts import normalize_voice_id, synthesize_free, synthesize_persona
    if preview_voice:
        chosen = normalize_voice_id(preview_voice)
        if not chosen:
            return jsonify({"status": "error", "message": "unsupported voice"}), 400
        result = synthesize_persona(text, persona, voice_override=chosen)
        if not (result and result.get("enabled")):
            msg = (result or {}).get("reason") or "tts failed"
            return jsonify({"status": "error", "message": msg}), 502
        return jsonify({"status": "success", **result})
    if engine in ("free", "edge", "edge_tts", "edge_tts_free") or profile:
        result = synthesize_free(text, profile or persona)
        if not (result and result.get("enabled")):
            msg = (result or {}).get("reason") or "tts failed"
            return jsonify({"status": "error", "message": msg}), 502
        return jsonify({"status": "success", **result})
    # Normal persona playback: the server's saved selection wins (Piper or Edge),
    # then the free cache -> Piper -> edge-tts -> browser cascade runs. Qwen can
    # only be reached by an explicit legacy id plus TTS_QWEN_OPT_IN=1.
    saved_voice = _persona_voice_selection(user_id, persona)
    result = synthesize_persona(text, persona, voice_override=saved_voice)
    if not (result and result.get("enabled")):
        msg = (result or {}).get("reason") or "tts failed"
        return jsonify({"status": "error", "message": msg}), 502
    return jsonify({"status": "success", **result})


@app.route("/api/roundtable", methods=["POST"])
def api_roundtable():
    """The Round Table: one 'director' LLM call plans which crew members respond
    to a message, in what order. TTS per turn is done client-side via /api/tts."""
    user_id, error = _require_login()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    message = str(data.get("message") or "").strip()
    history = data.get("history")
    if not message:
        return jsonify({"status": "error", "message": "no message"}), 400
    from core.roundtable import orchestrate, provider_report
    turns = orchestrate(message, history if isinstance(history, list) else [])
    # models: which provider/model each persona ended up on (distinct per persona)
    return jsonify({"status": "success", "turns": turns, "models": provider_report()})


@app.route("/api/music", methods=["POST"])
def api_music():
    """Music Studio — 'Let ValleyMind produce it' stage.

    Turns a brief (which may reference a user-sung/hummed melody recorded in the
    browser) plus production settings into the creative material for a track:
    lyrics and an arrangement/production spec. This is the honest, working AI
    stage of the pipeline: it produces real creative output (lyrics + structure).
    Rendering the finished audio (beat synthesis, AI vocals, mixing) is a
    declared future step and is reported as such rather than faked."""
    user_id, error = _require_login()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    brief = str(data.get("brief") or "").strip()
    role = str(data.get("role") or "singer").strip()
    genre = str(data.get("genre") or "Afrobeats").strip()
    mood = str(data.get("mood") or "romantic").strip()
    tempo = str(data.get("tempo") or "medium").strip()
    key = str(data.get("key") or "").strip()
    language = str(data.get("language") or "English").strip()
    voice = str(data.get("voice") or "").strip()
    user_lyrics = str(data.get("lyrics") or "").strip()

    if not brief and not user_lyrics:
        return jsonify({"status": "error", "message": "Describe your song or add lyrics first"}), 400

    voice_note = ""
    if voice == "clone":
        voice_note = "\nVoice: use the user's recorded voice (they authorized an AI clone of their own voice)."
    elif voice == "elena":
        voice_note = "\nVoice: use ValleyMind's approved AI singing voice, Elena."
    else:
        voice_note = "\nVoice: keep and gently enhance the user's own recorded vocal."

    lyrics_hint = ("\nUser already wrote lyrics (keep them, refine only where asked):\n"
                   + user_lyrics) if user_lyrics else (
                   "\nNo lyrics provided — write full, singable lyrics." )

    system = (
        "You are ValleyMind's music producer. The user sang or hummed a melody "
        "and/or described an idea. You create the working creative package for "
        "the track: complete singable lyrics and a production/arrangement spec. "
        "Do NOT claim to have rendered audio; the mix is produced later. Be "
        "specific and musical."
    )
    prompt = (
        "Brief: " + brief + "\n"
        "Role: " + role + "\n"
        "Genre: " + genre + "\n"
        "Mood: " + mood + "\n"
        "Tempo: " + tempo + "\n"
        "Key: " + (key or "suggest one") + "\n"
        "Language: " + language + lyrics_hint + voice_note + "\n\n"
        "Return JSON exactly like this (no markdown fences):\n"
        "{\"title\":\"...\",\"lyrics\":\"full song lyrics with hooks and sections\","
        "\"structure\":\"e.g. Intro-Verse-Chorus-Verse2-Chorus-Bridge-Outro\","
        "\"arrangement\":\"instruments, beat pattern, tempo BPM, key signature, production notes\","
        "\"note\":\"what the AI produced now vs. what final audio rendering (future) will add\"}"
    )
    try:
        raw, _ = _call_llm_cluster([
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ], timeout=45)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"status": "error", "message": f"Music generation failed: {exc}"}), 502

    out = {}
    try:
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end != -1 and end > start:
            out = json.loads(raw[start:end + 1])
    except Exception:  # noqa: BLE001
        out = {}

    if not isinstance(out, dict):
        out = {}
    return jsonify({
        "status": "success",
        "title": out.get("title", ""),
        "lyrics": out.get("lyrics", ""),
        "structure": out.get("structure", ""),
        "arrangement": out.get("arrangement", ""),
        "note": out.get("note", ""),
        "generated": bool(out),
    })


# ── Music Projects Cloud Sync ─────────────────────────────────────────
# Per-user storage for saved song projects (metadata only — audio blobs
# stay browser-local).  Follows the same file pattern as settings.

_MUSIC_PROJECTS_DIR = PROJECT_ROOT / "memory_data" / "music_projects"


def _music_projects_path(user_id: str) -> Path:
    p = _MUSIC_PROJECTS_DIR / _safe_user_id(user_id)
    p.mkdir(parents=True, exist_ok=True)
    return p / "projects.json"


def _load_music_projects(user_id: str) -> list:
    fpath = _music_projects_path(user_id)
    try:
        if fpath.exists():
            with open(fpath, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
    except (json.JSONDecodeError, OSError):
        pass
    return []


def _save_music_projects(user_id: str, projects: list):
    fpath = _music_projects_path(user_id)
    try:
        fpath.parent.mkdir(parents=True, exist_ok=True)
        tmp = str(fpath) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(projects, f, indent=2)
        os.replace(tmp, fpath)
    except OSError as exc:
        print(f"[ERROR] Failed to save music projects: {exc}")


@app.route("/api/music/projects", methods=["GET", "POST"])
def api_music_projects():
    """Cloud-synced music project storage.

    GET  → returns the user's saved projects array.
    POST → full-replace: accepts {"projects": [...]} and overwrites the
           user's server-side store.  Called by the client after every
           save/delete so the server is always a mirror of the client
           state.
    """
    user_id, error = _require_login()
    if error:
        return error
    if request.method == "GET":
        return jsonify({"status": "success", "projects": _load_music_projects(user_id)})
    body = request.get_json(silent=True) or {}
    projects = body.get("projects")
    if not isinstance(projects, list):
        return jsonify({"status": "error", "message": "projects must be a list"}), 400
    # Cap at 200 projects to prevent abuse.
    projects = projects[:200]
    _save_music_projects(user_id, projects)
    return jsonify({"status": "success", "count": len(projects)})


@app.route("/api/music/projects/<project_id>", methods=["DELETE"])
def api_music_project_delete(project_id: str):
    """Delete a single project by id."""
    user_id, error = _require_login()
    if error:
        return error
    projects = _load_music_projects(user_id)
    projects = [p for p in projects if p.get("id") != project_id]
    _save_music_projects(user_id, projects)
    return jsonify({"status": "success"})


@app.route("/api/music/ai-edit", methods=["POST"])
def api_music_ai_edit():
    """Music Studio AI Edit — incremental refinement.

    Accepts an instruction plus the current project state (lyrics, arrangement,
    settings) and returns targeted changes. Supports:
      - Lyrics editing (rewrite, extend, shorten, translate)
      - Arrangement/instrumentation suggestions
      - Mood/tempo/key changes
      - General production direction

    Returns a JSON object with changed fields the client can apply selectively.
    """
    user_id, error = _require_login()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    instruction = str(data.get("instruction") or "").strip()
    if not instruction:
        return jsonify({"status": "error", "message": "Instruction is required"}), 400

    current_lyrics = str(data.get("lyrics") or "").strip()
    current_arrangement = str(data.get("arrangement") or "").strip()
    current_genre = str(data.get("genre") or "").strip()
    current_mood = str(data.get("mood") or "").strip()
    current_tempo = str(data.get("tempo") or "").strip()
    current_key = str(data.get("key") or "").strip()
    current_name = str(data.get("name") or "").strip()

    system = (
        "You are ValleyMind's music producer assistant. The user has an "
        "existing song project and wants to make specific changes. Analyse "
        "the instruction and return ONLY the fields that changed. Do NOT "
        "rewrite unchanged content. Be precise and musical."
    )
    context = (
        "Current project:\n"
        f"Name: {current_name}\n"
        f"Genre: {current_genre}\n"
        f"Mood: {current_mood}\n"
        f"Tempo: {current_tempo}\n"
        f"Key: {current_key or 'not set'}\n"
        f"Arrangement: {current_arrangement or 'not set'}\n"
        f"Lyrics:\n{current_lyrics or '(none yet)'}\n\n"
        f"User instruction: {instruction}\n\n"
        "Return JSON with ONLY the changed fields (no markdown fences):\n"
        '{"title":"...if changed","lyrics":"...if changed",'
        '"arrangement":"...if changed","genre":"...if changed",'
        '"mood":"...if changed","tempo":"...if changed","key":"...if changed",'
        '"changes_summary":"brief description of what changed"}'
    )
    try:
        raw, _ = _call_llm_cluster([
            {"role": "system", "content": system},
            {"role": "user", "content": context},
        ], timeout=45)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"status": "error", "message": f"AI edit failed: {exc}"}), 502

    out = {}
    try:
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end != -1 and end > start:
            out = json.loads(raw[start:end + 1])
    except Exception:  # noqa: BLE001
        out = {}

    if not isinstance(out, dict):
        out = {}
    return jsonify({
        "status": "success",
        "changes": out,
        "summary": out.pop("changes_summary", ""),
    })


# ── Music Studio "Sing with AI" / AI Edit ──────────────────────────────
# Honest AI-assisted production workflow. The backend is the "producer"
# brain: it analyses the user's raw vocal (analysis gathered in the browser
# via Web Audio) plus their style choices and returns a concrete production
# PLAN (bpm, key, structure, instrumentation, energy/dynamics map). The
# client renders that plan into actual audio using its own synthesis engine,
# keeps the original vocal and the instruments as separate editable tracks,
# and supports stepwise refinement. The backend intentionally does NOT claim
# to have rendered/mastered audio — that step runs client-side today and is
# exposed behind a provider abstraction so a real server-side audio generator
# can be added later.

# ── Music Studio "Sing with AI" / AI Edit ──────────────────────────────
    """Shared helper: run the LLM producer and return a parsed plan dict."""
    try:
        raw, _ = _call_llm_cluster([
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ], timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return None, f"AI producer could not be reached: {exc}"
    out = {}
    try:
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end != -1 and end > start:
            out = json.loads(raw[start:end + 1])
    except Exception:  # noqa: BLE001
        out = {}
    if not isinstance(out, dict):
        out = {}
    return out, None


@app.route("/api/music/sing", methods=["POST"])
def api_music_sing():
    """Sing with AI / AI Edit — turn a raw (possibly beatless) vocal into a
    complete production plan that the client renders into a real track.

    In:  {analysis, genre, mood, production_style, structure, key_override}
         analysis is produced browser-side (bpm, key, mood, energy, duration,
         confidence, sections). It may be partial — the user can override.
    Out: production plan {title, bpm, key, structure, instruments,
         arrangement, energy_map, note} plus honest note about rendering.
    """
    user_id, error = _require_login()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    analysis = data.get("analysis") or {}
    if not isinstance(analysis, dict):
        analysis = {}

    genre = str(data.get("genre") or "Afrobeats").strip()
    mood = str(data.get("mood") or "").strip()
    style_text = str(data.get("production_style") or "").strip()
    structure = str(data.get("structure") or "").strip()
    key_override = str(data.get("key_override") or "").strip()

    bpm = analysis.get("bpm")
    try:
        bpm = float(bpm) if bpm else 0
    except (TypeError, ValueError):
        bpm = 0
    est_key = str(analysis.get("key") or "").strip()
    est_mood = str(analysis.get("mood") or "").strip()
    est_energy = float(analysis.get("energy") or 0.5)
    est_dur = float(analysis.get("duration") or 0)
    confidence = float(analysis.get("confidence") or 0)
    sections = analysis.get("sections")

    if not bpm or bpm <= 0:
        bpm = 0
    if not est_energy or est_energy > 1 or est_energy < 0:
        est_energy = 0.5

    use_key = key_override or est_key
    use_mood = mood or est_mood

    system = (
        "You are ValleyMind's AI music producer. A user uploaded a rough, "
        "possibly beatless vocal or melody idea. You receive an automated "
        "analysis (browser-computed tempo/key/energy) plus their style choices. "
        "You produce a concrete, musical PRODUCTION PLAN the client will render "
        "into actual audio. Be specific and genre-appropriate. Do NOT claim to "
        "have rendered audio — the client renders it. Return ONLY JSON, no "
        "markdown fences. If the analysis confidence is low, make sensible "
        "musical defaults and say so in the note."
    )

    prompt_parts = []
    prompt_parts.append("Uploaded vocal analysis:")
    prompt_parts.append(f"BPM: {int(round(bpm)) if bpm else 'not detected'}")
    prompt_parts.append(f"Key (estimate): {use_key or 'not detected'}")
    prompt_parts.append(f"Energy (0..1): {round(est_energy, 2)}")
    prompt_parts.append(f"Duration (sec): {int(round(est_dur)) if est_dur else 'unknown'}")
    prompt_parts.append(f"Analysis confidence (0..1): {round(confidence, 2)}")
    if sections:
        prompt_parts.append(f"Detected sections (approx time markers): {sections}")
    prompt_parts.append(f"Song structure (user) : {structure or 'adapt to the vocal'}")

    prompt = "\n".join(prompt_parts) + f"""

User style:
  Genre        : {genre}
  Mood         : {use_mood or 'infer from vocal'}
  Production style description : {style_text or '(none)'}

Produce the production plan as JSON exactly like this:
{{
  "title": "a fitting song title",
  "bpm": 112,
  "key": "C minor",
  "structure": "e.g. Intro-Verse-Chorus-Verse2-Chorus-Bridge-Outro (adapt to the vocal, not forced)",
  "instruments": ["Drums", "Bass", "Keys/Pads", ...],
  "beatPattern": "a 16-char pattern string using K (kick), L (soft kick), k, T (snare/clap), t, H (open hat), h (closed hat), 0 (hat tick), - (rest)",
  "bassRoot": "the note letter+octave to center the bass on (must match the key)",
  "energyMap": "a short note describing where energy builds (verses vs chorus) for the client to arrange",
  "arrangement": "concise production notes (feel, dynamics, drop/fills, vocal-friendly moments)",
  "note": "honest note: what is planned now vs. what a future server-side audio renderer would add"
}}
Only output the JSON object. Respond with {use_mood or 'an appropriate'} feel."""
    plan, err = _music_production_plan(system, prompt)
    if err:
        return jsonify({"status": "error", "message": err}), 502

    if not plan.get("bpm") and bpm:
        plan["bpm"] = int(round(bpm))
    plan["sourceBpm"] = int(round(bpm)) if bpm else plan.get("bpm", 100)
    return jsonify({"status": "success", "plan": plan})


@app.route("/api/music/sing/refine", methods=["POST"])
def api_music_sing_refine():
    """Refine/regenerate an existing Sing-with-AI production plan without
    restarting. Accepts an instruction plus the current plan + analysis and
    returns an updated plan (changed fields). Keeps the original vocal."""
    user_id, error = _require_login()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    instruction = str(data.get("instruction") or "").strip()
    if not instruction:
        return jsonify({"status": "error", "message": "Instruction is required"}), 400

    current = data.get("plan") or {}
    if not isinstance(current, dict):
        current = {}
    analysis = data.get("analysis") or {}
    if not isinstance(analysis, dict):
        analysis = {}
    genre = str(data.get("genre") or "").strip()

    system = (
        "You are ValleyMind's AI music producer refining an existing production "
        "plan for the user's uploaded vocal. Apply the user's instruction "
        "(e.g. make it more energetic, cleaner, change genre/mood, new beat) "
        "and return ONLY the fields that changed. Keep everything else. Return "
        "ONLY JSON, no markdown fences. Be precise and musical. Do not claim to "
        "have rendered audio."
    )
    context = (
        f"Current genre: {genre}\n"
        f"Current plan: {json.dumps(current, ensure_ascii=False, default=str)}\n"
        f"User instruction: {instruction}\n\n"
        'Return JSON: {"bpm":"...if changed","key":"...if changed",'
        '"structure":"...if changed","instruments":"[...] if changed",'
        '"beatPattern":"...if changed","bassRoot":"...if changed",'
        '"energyMap":"...if changed","arrangement":"...if changed",'
        '"summary":"what changed in one line"}'
    )
    plan, err = _music_production_plan(system, context)
    if err:
        return jsonify({"status": "error", "message": err}), 502
    if isinstance(plan, dict) and "summary" in plan:
        summary = str(plan.pop("summary", ""))
        return jsonify({"status": "success", "changes": plan, "summary": summary})
    return jsonify({"status": "success", "changes": plan, "summary": ""})


# ── ValleyMind Music Workstation (provider-abstracted engine) ──────────────
# The newer workstation API (create/remix/extend/reference/vocal/stems/master/
# lyrics/copilot/jobs/projects-versions) lives in core.music and reuses this
# app's authentication gate plus its existing project directory, so the older
# /api/music production endpoints above keep working unchanged.
from core import music as _music_workstation  # noqa: E402

_music_workstation.register_routes(
    app,
    _require_login,
    safe_user_id=_safe_user_id,
    projects_dir=lambda: _MUSIC_PROJECTS_DIR,
)


@app.route("/login", methods=["POST"])
@app.route("/auth/login", methods=["POST"])
def login():
    if _auth_rate_limited("login"):
        return jsonify({"status": "error", "message": "Too many attempts. Please try again later."}), 429
    data = request.get_json(silent=True) or {}
    email = str(data.get("email") or "").strip().lower()
    password = str(data.get("password") or "")

    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return jsonify({"status": "error", "message": "Valid email is required"}), 400
    if not password:
        return jsonify({"status": "error", "message": "Password is required"}), 400

    user_id = _safe_user_id(email)
    is_creator = _is_creator(email)
    email_verified = False
    with _users_lock:
        users = _load_users()
        user = users.get(email)

        if not user:
            # Unified auth: login NEVER creates accounts. Unknown credentials
            # are rejected with the same generic message as a wrong password
            # (no account enumeration, no unverified skeleton records).
            # Registration (/auth/register) is the only account-creation path.
            return jsonify({"status": "error", "message": "Invalid email or password"}), 401

        stored_hash = str(user.get("password_hash") or "")
        if not check_password_hash(stored_hash, password):
            return jsonify({"status": "error", "message": "Invalid email or password"}), 401

        from core.auth_migration import is_verified_record
        email_verified = is_verified_record(user)
        if is_creator:
            user["identity_name"] = CREATOR_NAME
            user["title"] = CREATOR_TITLE
            _save_users(users)

    session.clear()
    session.permanent = True
    session["user_id"] = user_id
    session["email"] = email
    session["is_creator"] = is_creator
    session["user"] = {"id": user_id, "email": email, "is_creator": is_creator}
    if is_creator:
        session["user"]["identity_name"] = CREATOR_NAME
        session["user"]["title"] = CREATOR_TITLE

    token = secrets.token_urlsafe(32)
    _set_auth_token(token, {"user_id": user_id, "email": email, "is_creator": is_creator})

    marcus = load_marcus(user_id)
    if marcus:
        _initialize_user_memory(marcus, email)
        if is_creator:
            try:
                marcus.memory.set_creator_identity(CREATOR_NAME, CREATOR_TITLE)
            except Exception as exc:
                print(f"[WARN] Failed to set creator identity in memory: {exc}")
    return jsonify({
        "status": "success",
        "authenticated": True,
        "email": email,
        "character": "marcus",
        "session_token": token,
        "is_creator": is_creator,
        "email_verified": email_verified,
        "needs_verification": not email_verified,
    })


@app.route("/api/auth/google", methods=["POST"])
def google_auth():
    data = request.get_json(silent=True) or {}
    credential = str(data.get("credential") or "").strip()

    if not credential:
        return jsonify({"status": "error", "message": "Credential token is required"}), 400

    google_client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    if not google_client_id:
        return jsonify({"status": "error", "message": "Google auth is not configured"}), 500

    try:
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token

        idinfo = id_token.verify_oauth2_token(
            credential,
            google_requests.Request(),
            google_client_id,
        )
    except ValueError as exc:
        return jsonify({"status": "error", "message": f"Invalid or expired token: {exc}"}), 400
    except Exception as exc:
        return jsonify({"status": "error", "message": f"Token verification failed: {exc}"}), 400

    google_id = str(idinfo.get("sub") or "")
    email = str(idinfo.get("email") or "").strip().lower()
    name = str(idinfo.get("name") or email.split("@")[0] if email else "User")
    picture = str(idinfo.get("picture") or "")

    if not email:
        return jsonify({"status": "error", "message": "Email not provided by Google"}), 400
    if not idinfo.get("email_verified"):
        return jsonify({"status": "error", "message": "Google email is not verified"}), 400

    user_id = _safe_user_id(email)
    is_creator = _is_creator(email)
    from core.auth_migration import is_verified_record
    from core import auth_codes

    # Challenge plaintext (emailed once, never stored) when a send is needed.
    _verify_code = _verify_token = None
    challenge_issued = False

    with _users_lock:
        users = _load_users()
        user = users.get(email)
        is_new_user = user is None
        if user:
            # Existing account: attach/refresh the Google identity but keep
            # THIS account's own verification state. A grandfathered verified
            # record stays verified; an unverified one must still complete
            # ValleyMind OTP regardless of what Google asserted.
            user["google_id"] = google_id
            if name:
                user["name"] = name
            if picture:
                user["picture"] = picture
            email_verified = is_verified_record(user)
        else:
            # Unified auth: even Google sign-ups start UNVERIFIED in
            # ValleyMind. Google proves mailbox ownership; ValleyMind OTP
            # proves this person wants access HERE.
            # When EMAIL_VERIFICATION_ENABLED is False, new accounts start
            # verified so the user can enter the app immediately.
            user = {
                "user_id": user_id,
                "google_id": google_id,
                "name": name,
                "picture": picture,
                "email": email,
                "auth_method": "google",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "email_verified": False if EMAIL_VERIFICATION_ENABLED else True,
            }
            if not EMAIL_VERIFICATION_ENABLED:
                user["email_verified_at"] = datetime.now(timezone.utc).isoformat()
            users[email] = user
            email_verified = user["email_verified"]
        if is_creator:
            users[email]["identity_name"] = CREATOR_NAME
            users[email]["title"] = CREATOR_TITLE

        if EMAIL_VERIFICATION_ENABLED and not email_verified:
            # Issue (or rotate) the single-use verification challenge now so
            # the user can complete it right after this response. The resend
            # endpoint remains available for retries/delivery failures.
            _verify_code, _verify_token = auth_codes.set_challenge(
                user, "verify", ttl_seconds=int(VERIFY_TTL.total_seconds()),
                with_token=True, purpose="email_verification")
            challenge_issued = True
        _save_users(users)

    session.clear()
    session.permanent = True
    session["user_id"] = user_id
    session["email"] = email
    session["is_creator"] = is_creator
    session["user"] = {"id": user_id, "email": email, "is_creator": is_creator}
    if is_creator:
        session["user"]["identity_name"] = CREATOR_NAME
        session["user"]["title"] = CREATOR_TITLE

    token = secrets.token_urlsafe(32)
    _set_auth_token(token, {"user_id": user_id, "email": email, "is_creator": is_creator})

    marcus = load_marcus(user_id)
    if marcus:
        _initialize_user_memory(marcus, email)
        if is_creator:
            try:
                marcus.memory.set_creator_identity(CREATOR_NAME, CREATOR_TITLE)
            except Exception as exc:
                print(f"[WARN] Failed to set creator identity for {email}: {exc}")

    # Verification mail goes out synchronously with an honest result, exactly
    # like /auth/register. If the provider rejects it, email_sent=False tells
    # the frontend to offer the resend button; the challenge stays valid.
    email_sent = False
    if challenge_issued and _verify_code:
        try:
            from core import email_service
            _rid = uuid.uuid4().hex[:12]
            print(f"[EMAIL][rid={_rid}] google_verify_fire email={email.split('@')[0]}@*** configured={email_service.available()}")
            _vlink = f"{APP_BASE_URL}/verify-email?token={_verify_token}"
            email_sent = _send_email_now(email_service.send_verification_email,
                                         email, _verify_code, _vlink,
                                         minutes=int(VERIFY_TTL.total_seconds() // 60),
                                         request_id=_rid)
        except Exception as exc:
            print(f"[EMAIL] google_verify_fire_exception {type(exc).__name__}")

    return jsonify({
        "status": "success",
        "authenticated": True,
        "email": email,
        "name": name,
        "picture": picture,
        "google_id": google_id,
        "character": "marcus",
        "session_token": token,
        "is_creator": is_creator,
        "email_verified": email_verified,
        "needs_verification": not email_verified,
        "is_new_user": is_new_user,
        "email_verification_enabled": EMAIL_VERIFICATION_ENABLED,
        "email_sent": bool(email_sent) if challenge_issued else None,
    })


# ── Registration ───────────────────────────────────────────────

_USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,24}$")


def _normalize_username(value: str) -> str:
    """Return a canonical username (trimmed, lowercased) or empty string."""
    return str(value or "").strip().lower()


def _username_taken(users: dict, username: str, exclude_email: str = "") -> bool:
    """Check whether a username is already in use by another account."""
    uname = _normalize_username(username)
    if not uname:
        return False
    for email, record in users.items():
        if exclude_email and str(email or "").lower() == str(exclude_email or "").lower():
            continue
        if _normalize_username(record.get("username")) == uname:
            return True
        # Legacy accounts named via the old 'name' field are not handles, so
        # only treat exact matches on the explicit username column as taken.
    return False


@app.route("/auth/register", methods=["POST"])
@app.route("/api/auth/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}
    full_name = str(data.get("full_name") or data.get("name") or "").strip()
    username = _normalize_username(data.get("username"))
    email = str(data.get("email") or "").strip().lower()
    password = str(data.get("password") or "")
    confirm_password = str(data.get("confirm_password") or data.get("confirmPassword") or "")
    picture = str(data.get("picture") or "").strip()
    agree_terms = bool(data.get("agree_terms"))
    read_privacy = bool(data.get("read_privacy"))

    # ── Validation ──────────────────────────────────────────────
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return jsonify({"status": "error", "message": "A valid email address is required"}), 400
    if not full_name:
        return jsonify({"status": "error", "message": "Full name is required"}), 400
    if len(full_name) > 120:
        return jsonify({"status": "error", "message": "Full name is too long"}), 400
    if not username or not _USERNAME_RE.match(username):
        return jsonify({"status": "error", "message": "Username must be 3-24 characters using letters, numbers, dots, dashes or underscores"}), 400
    if not password or len(password) < MIN_PASSWORD_LEN:
        return jsonify({"status": "error", "message": f"Password must be at least {MIN_PASSWORD_LEN} characters"}), 400
    if password != confirm_password:
        return jsonify({"status": "error", "message": "Passwords do not match"}), 400
    if not agree_terms:
        return jsonify({"status": "error", "message": "You must agree to the Terms of Service to continue"}), 400
    if not read_privacy:
        return jsonify({"status": "error", "message": "You must confirm you have read the Privacy Policy to continue"}), 400
    if picture and not picture.startswith("data:image/"):
        return jsonify({"status": "error", "message": "Profile picture must be a valid image"}), 400
    if picture and len(picture) > 2_000_000:
        return jsonify({"status": "error", "message": "Profile picture is too large"}), 400

    user_id = _safe_user_id(email)
    is_creator = _is_creator(email)

    with _users_lock:
        users = _load_users()
        if email in users:
            return jsonify({"status": "error", "message": "An account with that email already exists"}), 409
        if _username_taken(users, username):
            return jsonify({"status": "error", "message": "That username is already taken — try another"}), 409

        record = {
            "user_id": user_id,
            "name": full_name,
            "username": username,
            "email": email,
            "picture": picture or "",
            "password_hash": generate_password_hash(password),
            "auth_method": "email",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "email_verified": False,
        }
        if is_creator:
            record["identity_name"] = CREATOR_NAME
            record["title"] = CREATOR_TITLE

        # When email verification is disabled, new accounts start verified
        # so the user can enter the app immediately.  OTP/Resend code is
        # preserved and re-enabled by setting EMAIL_VERIFICATION_ENABLED=true.
        _verify_code = _verify_token = None
        if EMAIL_VERIFICATION_ENABLED:
            # Issue a single-use verification challenge (magic-link token +
            # 6-digit code).  Only the hashes are stored; the plaintext is
            # returned once, to email.
            from core import auth_codes
            _verify_code, _verify_token = auth_codes.set_challenge(
                record, "verify", ttl_seconds=int(VERIFY_TTL.total_seconds()),
                with_token=True, purpose="email_verification")
        else:
            record["email_verified"] = True
            record["email_verified_at"] = datetime.now(timezone.utc).isoformat()
        users[email] = record
        _save_users(users)

    # ── Auto sign-in (mirrors /auth/login) ──────────────────────
    session.clear()
    session.permanent = True
    session["user_id"] = user_id
    session["email"] = email
    session["is_creator"] = is_creator
    session["user"] = {"id": user_id, "email": email, "is_creator": is_creator}
    if is_creator:
        session["user"]["identity_name"] = CREATOR_NAME
        session["user"]["title"] = CREATOR_TITLE

    token = secrets.token_urlsafe(32)
    _set_auth_token(token, {"user_id": user_id, "email": email, "is_creator": is_creator})

    marcus = load_marcus(user_id)
    if marcus:
        try:
            marcus.memory.initialize_user_name(full_name)
            marcus.memory.remember_preference("username", username)
            marcus.memory.remember_fact(
                "fact",
                f"User's full name is {full_name}",
                full_name,
                confidence=0.95,
            )
            marcus.memory.reload()
        except Exception as exc:
            print(f"[WARN] Failed to initialize memory for new user {email}: {exc}")
        if is_creator:
            try:
                marcus.memory.set_creator_identity(CREATOR_NAME, CREATOR_TITLE)
            except Exception as exc:
                print(f"[WARN] Failed to set creator identity in memory: {exc}")

    # Send the verification email SYNCHRONOUSLY (capped at RESEND_TIMEOUT)
    # so the response can reflect whether the provider actually accepted it.
    # The OTP is already persisted on the user record above; if the send fails
    # the user can retry from the verify modal's resend button (which is also
    # synchronous + honest now).  Skipped entirely when verification is disabled.
    email_sent = False
    if EMAIL_VERIFICATION_ENABLED and _verify_code:
        try:
            from core import email_service
            _rid = uuid.uuid4().hex[:12]
            print(f"[EMAIL][rid={_rid}] register_fire email={email.split('@')[0]}@*** configured={email_service.available()}")
            _vlink = f"{APP_BASE_URL}/verify-email?token={_verify_token}"
            email_sent = _send_email_now(email_service.send_verification_email,
                                         email, _verify_code, _vlink,
                                         minutes=int(VERIFY_TTL.total_seconds() // 60),
                                         request_id=_rid)
        except Exception as exc:
            print(f"[EMAIL] register_fire_exception {type(exc).__name__}")

    _reg_email_verified = record.get("email_verified", False)
    return jsonify({
        "status": "success",
        "authenticated": True,
        "email": email,
        "username": username,
        "name": full_name,
        "picture": picture,
        "user_id": user_id,
        "character": "marcus",
        "session_token": token,
        "is_creator": is_creator,
        "email_verified": _reg_email_verified,
        "needs_verification": not _reg_email_verified,
        "email_verification_enabled": EMAIL_VERIFICATION_ENABLED,
        "first_time": True,
        # Honest delivery signal: true only when Resend accepted the message.
        # The account is created either way; the verify modal's resend button
        # covers the failure case. Frontend treats this as advisory only.
        "email_sent": email_sent,
    }), 201


@app.route("/logout", methods=["POST"])
@app.route("/auth/logout", methods=["POST"])
def logout():
    token = str(
        request.headers.get("X-Session-Token")
        or request.headers.get("Authorization", "").replace("Bearer ", "", 1)
        or ""
    ).strip()
    if token:
        _delete_auth_token(token)
    session.clear()
    return jsonify({"status": "success", "authenticated": False})


@app.route("/api/auth/forgot-password", methods=["POST"])
def forgot_password():
    """Step 1 of email-based reset. ALWAYS returns the same generic response so
    it never reveals whether an account exists. If the account does exist, a
    fresh single-use token (only its hash is stored, 30-min expiry) is emailed.
    No account => nothing is sent; the response is identical either way."""
    if _auth_rate_limited("forgot-password"):
        return jsonify({"status": "error", "message": "Too many requests. Please try again later."}), 429

    data = request.get_json(silent=True) or {}
    email = str(data.get("email") or "").strip().lower()
    generic = jsonify({
        "status": "success",
        "message": "If an account exists for that email, a reset link has been sent.",
    })

    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return generic  # never reveal validity/existence

    raw_token = secrets.token_urlsafe(32)
    with _users_lock:
        users = _load_users()
        user = users.get(email)
        if user:
            user["reset_token_hash"] = _hash_token(raw_token)
            user["reset_token_expires"] = time.time() + RESET_TOKEN_TTL.total_seconds()
            users[email] = user
            _save_users(users)

    # Send outside the lock. Only email when the account exists; either way the
    # caller sees `generic`. The raw token appears only in the link, never logged.
    if user:
        link = f"{APP_BASE_URL}/reset-password?token={raw_token}"
        try:
            from core import email_service
            _rid = uuid.uuid4().hex[:12]
            print(f"[EMAIL][rid={_rid}] password_reset_fire email={email.split('@')[0]}@*** configured={email_service.available()}")
            _fire_email(email_service.send_password_reset_email,
                        email, link,
                        minutes=int(RESET_TOKEN_TTL.total_seconds() // 60),
                        request_id=_rid)
        except Exception as exc:
            print(f"[EMAIL] password_reset_fire_exception {type(exc).__name__}")

    return generic


@app.route("/api/auth/reset-password", methods=["POST"])
def reset_password():
    """Step 2 of email-based reset. Accepts only { token, new_password }: the
    token is sha256'd and matched against the stored hash, must be unexpired,
    and is consumed on use. No security-question path exists anymore."""
    if _auth_rate_limited("reset-password"):
        return jsonify({"status": "error", "message": "Too many requests. Please try again later."}), 429

    data = request.get_json(silent=True) or {}
    token = str(data.get("token") or "").strip()
    new_password = str(data.get("new_password") or "")

    if not token:
        return jsonify({"status": "error", "message": "Reset token is required."}), 400
    if not new_password or len(new_password) < MIN_PASSWORD_LEN:
        return jsonify({"status": "error", "message": f"Password must be at least {MIN_PASSWORD_LEN} characters."}), 400

    token_hash = _hash_token(token)
    with _users_lock:
        users = _load_users()
        match_email, match_user = None, None
        for em, rec in users.items():
            if rec.get("reset_token_hash") == token_hash:
                match_email, match_user = em, rec
                break

        # Same generic error for "not found" and "expired" — reveal nothing.
        if not match_user:
            return jsonify({"status": "error", "message": "This reset link is invalid or has expired."}), 400

        expires = float(match_user.get("reset_token_expires") or 0)
        if time.time() > expires:
            match_user.pop("reset_token_hash", None)
            match_user.pop("reset_token_expires", None)
            users[match_email] = match_user
            _save_users(users)
            return jsonify({"status": "error", "message": "This reset link is invalid or has expired."}), 400

        # Reuse the existing werkzeug hashing; consume the token (single use).
        match_user["password_hash"] = generate_password_hash(new_password)
        match_user.pop("reset_token_hash", None)
        match_user.pop("reset_token_expires", None)
        users[match_email] = match_user
        _save_users(users)

    # Transactional security notice (best-effort; never blocks the reset).
    try:
        from core import email_service
        _rid = uuid.uuid4().hex[:12]
        _fire_email(email_service.send_security_email,
                    match_email, "Your password was reset",
                    "Your ValleyMind AI password was just reset using a password-reset link. "
                    "If this wasn't you, secure your account immediately.",
                    request_id=_rid)
    except Exception as exc:
        print(f"[EMAIL] security_email_exception {type(exc).__name__}")

    return jsonify({"status": "success", "message": "Your password has been reset. You can now sign in."})


@app.route("/auth/change-password", methods=["POST"])
def change_password():
    user_id, error = _require_login_only()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    current_password = str(data.get("current_password") or "")
    new_password = str(data.get("new_password") or "")

    if not current_password:
        return jsonify({"status": "error", "message": "Current password required."}), 400
    if not new_password or len(new_password) < MIN_PASSWORD_LEN:
        return jsonify({"status": "error", "message": f"New password must be at least {MIN_PASSWORD_LEN} characters."}), 400

    auth = _current_auth()
    email = str(auth.get("email") or "").strip().lower()

    with _users_lock:
        users = _load_users()
        user = users.get(email)
        if not user:
            return jsonify({"status": "error", "message": "User not found."}), 404
        stored_hash = str(user.get("password_hash") or "")
        if not check_password_hash(stored_hash, current_password):
            return jsonify({"status": "error", "message": "Current password is incorrect."}), 401
        user["password_hash"] = generate_password_hash(new_password)
        _save_users(users)

    try:
        from core import email_service
        _rid = uuid.uuid4().hex[:12]
        _fire_email(email_service.send_security_email,
                    email, "Your password was changed",
                    "Your ValleyMind AI password was just changed from your account settings. "
                    "If this wasn't you, reset your password and contact support.",
                    request_id=_rid)
    except Exception as exc:
        print(f"[EMAIL] security_email_exception {type(exc).__name__}")

    return jsonify({"status": "success", "message": "Password changed successfully."})


# ── Email verification & one-time codes (transactional) ─────────────────────

_EMAIL_UNAVAILABLE = "We couldn't send the email right now. Please try again shortly."
_OTP_PURPOSES = {"email_verification", "login_verification", "password_reset", "security_confirmation"}


def _fire_email(send_fn, *args, **kwargs):
    """Send email in a background thread so the HTTP response is never blocked
    by SMTP.  Failures are logged safely (no secrets) and silently swallowed —
    the caller already returned a generic success/error to the client.

    Only for non-critical mail where the response must stay generic/fast
    (password reset anti-enumeration, security notices). Verification-critical
    sends must use _send_email_now so the API never claims "sent" unconfirmed.
    """
    rid = kwargs.pop("request_id", "") or uuid.uuid4().hex[:12]
    def _bg():
        try:
            send_fn(*args, request_id=rid, **kwargs)
        except Exception as exc:
            print(f"[EMAIL][rid={rid}] bg_fail {type(exc).__name__}: {exc}")
    Thread(target=_bg, daemon=True).start()


def _send_email_now(send_fn, *args, **kwargs) -> bool:
    """Send email SYNCHRONOUSLY and return whether the provider accepted it.

    Used for verification-critical mail (signup verification, resend, OTP) so
    the API response reflects reality: email_service caps the whole Resend
    round-trip at RESEND_TIMEOUT (8s), well inside the frontend's 30s
    fetch timeout. Never logs secrets or codes."""
    from core import email_service
    rid = kwargs.pop("request_id", "") or uuid.uuid4().hex[:12]
    t0 = time.time()
    if not email_service.available():
        print(f"[EMAIL][rid={rid}] sync_skip reason=not_configured elapsed={(time.time() - t0) * 1000:.0f}ms")
        try:
            record_provider_call(
                provider_id="resend", ok=False, capability="email",
                pipeline="resend", latency_ms=(time.time() - t0) * 1000.0,
                http_status=401, error="no RESEND_API_KEY / EMAIL_FROM",
            )
        except Exception:
            pass
        return False
    ok = False
    error = None
    try:
        ok = bool(send_fn(*args, request_id=rid, **kwargs))
        return ok
    except Exception as exc:
        error = str(exc)[:500]
        print(f"[EMAIL][rid={rid}] sync_exception {type(exc).__name__} elapsed={(time.time() - t0) * 1000:.0f}ms")
        return False
    finally:
        try:
            record_provider_call(
                provider_id="resend", ok=ok, capability="email",
                pipeline="resend", latency_ms=(time.time() - t0) * 1000.0,
                http_status=None if ok else 500,
                error=(None if ok else (error or "Resend rejected the email")),
            )
        except Exception:
            pass


@app.route("/verify-email", methods=["GET"])
def verify_email_link():
    """Magic-link handler clicked from the verification email. Validates the
    single-use token, marks the account verified, and redirects into the app with
    a status the SPA can display. No login required — the token is the credential."""
    from core import auth_codes
    token = str(request.args.get("token") or "").strip()
    status = "invalid"
    if token:
        token_hash = _hash_token(token)
        with _users_lock:
            users = _load_users()
            match_email, match_rec = None, None
            for em, rec in users.items():
                if rec.get("verify_token_hash") == token_hash:
                    match_email, match_rec = em, rec
                    break
            if match_rec:
                from core.auth_migration import is_verified_record
                if is_verified_record(match_rec):
                    status = "success"
                else:
                    ok, reason = auth_codes.check_token(match_rec, "verify", token)
                    if ok:
                        match_rec["email_verified"] = True
                        match_rec["email_verified_at"] = datetime.now(timezone.utc).isoformat()
                        status = "success"
                    else:
                        status = reason  # expired / invalid
                    users[match_email] = match_rec
                    _save_users(users)
    return redirect(f"{APP_BASE_URL}/?verify={status}", code=302)


@app.route("/api/auth/verify-email", methods=["POST"])
def verify_email_code():
    """Verify via the 6-digit code entered in the app by the signed-in user."""
    user_id, error = _require_login_only()
    if error:
        return error
    from core import auth_codes
    email = str(_current_auth().get("email") or "").strip().lower()
    code = str((request.get_json(silent=True) or {}).get("code") or "").strip()
    if not code:
        return jsonify({"status": "error", "message": "Verification code is required."}), 400
    with _users_lock:
        users = _load_users()
        user = users.get(email)
        if not user:
            print(f"[OTP] verify_email email={email.split('@')[0]}@*** result=not_found")
            return jsonify({"status": "error", "message": "Account not found."}), 404
        from core.auth_migration import is_verified_record
        if is_verified_record(user):
            print(f"[OTP] verify_email email={email.split('@')[0]}@*** result=already_verified")
            return jsonify({"status": "success", "email_verified": True, "message": "Your email is already verified."})
        has_challenge = bool(user.get("verify_code_hash"))
        attempts_before = int(user.get("verify_attempts") or 0)
        ok, reason = auth_codes.check_code(user, "verify", code, max_attempts=MAX_CODE_ATTEMPTS, purpose="email_verification")
        if ok:
            user["email_verified"] = True
            user["email_verified_at"] = datetime.now(timezone.utc).isoformat()
        users[email] = user
        _save_users(users)
    print(f"[OTP] verify_email email={email.split('@')[0]}@*** result={reason} has_challenge={has_challenge} attempts_before={attempts_before}")
    if ok:
        return jsonify({"status": "success", "email_verified": True, "message": "Your email is verified."})
    msg = {"expired": "That code has expired — request a new one.",
           "locked": "Too many attempts — request a new code."}.get(reason, "That code is incorrect.")
    return jsonify({"status": "error", "message": msg}), 400


@app.route("/api/auth/resend-verification", methods=["POST"])
def resend_verification():
    user_id, error = _require_login_only()
    if error:
        return error
    if _auth_rate_limited("resend-verification"):
        return jsonify({"status": "error", "message": "Too many requests. Please try again later."}), 429
    from core import auth_codes, email_service
    email = str(_current_auth().get("email") or "").strip().lower()
    with _users_lock:
        users = _load_users()
        user = users.get(email)
        if not user:
            return jsonify({"status": "error", "message": "Account not found."}), 404
        from core.auth_migration import is_verified_record
        if is_verified_record(user):
            return jsonify({"status": "success", "message": "Your email is already verified."})
        if auth_codes.cooldown_active(user, "verify", EMAIL_RESEND_COOLDOWN):
            return jsonify({"status": "error", "message": "Please wait a moment before requesting another email."}), 429
        code, tok = auth_codes.set_challenge(user, "verify", ttl_seconds=int(VERIFY_TTL.total_seconds()),
                                             with_token=True, purpose="email_verification")
        users[email] = user
        _save_users(users)
    link = f"{APP_BASE_URL}/verify-email?token={tok}"
    _rid = uuid.uuid4().hex[:12]
    print(f"[EMAIL][rid={_rid}] resend_fire email={email.split('@')[0]}@*** configured={email_service.available()}")
    # Synchronous send: only report "sent" when SMTP actually accepted the
    # message. A failure returns 503 so the frontend shows an error instead of
    # a false success.
    sent = _send_email_now(email_service.send_verification_email,
                           email, code, link,
                           minutes=int(VERIFY_TTL.total_seconds() // 60),
                           request_id=_rid)
    if not sent:
        return jsonify({"status": "error", "message": _EMAIL_UNAVAILABLE}), 503
    return jsonify({"status": "success", "message": "Verification email sent — check your inbox."})


@app.route("/api/auth/otp/request", methods=["POST"])
def otp_request():
    """Issue a reusable one-time code for a given purpose (signed-in user)."""
    user_id, error = _require_login_only()
    if error:
        return error
    if _auth_rate_limited("otp-request"):
        return jsonify({"status": "error", "message": "Too many requests. Please try again later."}), 429
    from core import auth_codes, email_service
    email = str(_current_auth().get("email") or "").strip().lower()
    purpose = str((request.get_json(silent=True) or {}).get("purpose") or "security_confirmation").strip()
    if purpose not in _OTP_PURPOSES:
        purpose = "security_confirmation"
    with _users_lock:
        users = _load_users()
        user = users.get(email)
        if not user:
            return jsonify({"status": "error", "message": "Account not found."}), 404
        if auth_codes.cooldown_active(user, "otp", EMAIL_RESEND_COOLDOWN):
            return jsonify({"status": "error", "message": "Please wait a moment before requesting another code."}), 429
        code, _ = auth_codes.set_challenge(user, "otp", ttl_seconds=int(OTP_TTL.total_seconds()), purpose=purpose)
        users[email] = user
        _save_users(users)
    _rid = uuid.uuid4().hex[:12]
    print(f"[EMAIL][rid={_rid}] otp_request_fire email={email.split('@')[0]}@*** purpose={purpose} configured={email_service.available()}")
    # Synchronous send with an honest result — same contract as resend.
    sent = _send_email_now(email_service.send_otp_email,
                           email, code, purpose=purpose,
                           minutes=int(OTP_TTL.total_seconds() // 60),
                           request_id=_rid)
    if not sent:
        return jsonify({"status": "error", "message": _EMAIL_UNAVAILABLE}), 503
    return jsonify({"status": "success", "message": "A one-time code has been sent to your email."})


@app.route("/api/auth/otp/verify", methods=["POST"])
def otp_verify():
    user_id, error = _require_login_only()
    if error:
        return error
    if _auth_rate_limited("otp-verify"):
        return jsonify({"status": "error", "message": "Too many requests. Please try again later."}), 429
    from core import auth_codes
    email = str(_current_auth().get("email") or "").strip().lower()
    data = request.get_json(silent=True) or {}
    code = str(data.get("code") or "").strip()
    purpose = str(data.get("purpose") or "security_confirmation").strip()
    if not code:
        return jsonify({"status": "error", "message": "Code is required."}), 400
    with _users_lock:
        users = _load_users()
        user = users.get(email)
        if not user:
            return jsonify({"status": "error", "message": "Account not found."}), 404
        ok, reason = auth_codes.check_code(user, "otp", code, max_attempts=MAX_CODE_ATTEMPTS, purpose=purpose)
        users[email] = user
        _save_users(users)
    if ok:
        return jsonify({"status": "success", "verified": True, "purpose": purpose})
    msg = {"expired": "That code has expired.",
           "locked": "Too many attempts — request a new code."}.get(reason, "That code is incorrect.")
    return jsonify({"status": "error", "message": msg}), 400


@app.route("/chat", methods=["POST"])
def chat():
    try:
        user_id, error = _require_login()
        if error:
            return error

        data = request.get_json(silent=True)

        if not data:
            return jsonify({"status": "error", "message": "No JSON body received"}), 400

        message = (data.get("message") or "").strip()
        if not message and not data.get("image") and not data.get("attachments"):
            return jsonify({"status": "error", "message": "message or image is required"}), 400

        chat_id = str(data.get("chat_id") or "").strip()
        image_data = str(data.get("image") or "").strip()
        display_message = _request_display_message(data, message)
        attachments = _request_attachments(data, image_data)
        # Attachment-only turns are valid: an empty composer with files still
        # needs a routing prompt, while the visible bubble stays media-only.
        if not message and attachments:
            message = "Please analyze the attached media."
        context = str(data.get("context") or "").strip()
        welcome_greeting = str(data.get("welcome_greeting") or "").strip()
        confirm_generation = bool(data.get("confirm_generation"))
        attached_video_for_intent = has_video_edit_attachment(message)
        attached_kinds = {str(a.get("type") or "") for a in attachments if isinstance(a, dict)}
        crew_intent = classify_video_intent(
            message,
            has_video=attached_video_for_intent or "video" in attached_kinds,
            has_image=bool(image_data) or "image" in attached_kinds,
            has_audio="audio" in attached_kinds,
            history=_asset_chat_history(user_id, chat_id),
        )
        reference_image = _chat_reference_image(message, image_data, crew_intent)
        source = str(data.get("source") or "").strip() or None
        persona = normalize_persona(data.get("persona"))
        dedup_id = str(data.get("_vm_dedup_id", "")).strip()
        _request_id = str(data.get("request_id") or data.get("turn_id") or "").strip()
        _attempt_id = str(data.get("attempt_id") or _request_id).strip()

        # ── Request-scoped activity session ──
        activity_session = create_activity_session(user_id=user_id, persona=persona)

        try:
            # ── vm-fix22 dedup: match on _vm_dedup_id, not message text.
            # A first turn has no chat_id yet but still resolves to the main
            # chat in Marcus, so it must be deduped there too.
            if not _vm_claim_request_slot(user_id, "chat", _attempt_id):
                return jsonify({"status": "ok", "dedup": True, "chat_id": chat_id}), 200
            if _vm_turn_already_persisted(user_id, persona, chat_id, dedup_id):
                print(f"[DEDUP] Skipping duplicate _vm_dedup_id={dedup_id} chat_id={chat_id or 'main'}")
                return jsonify({"status": "ok", "dedup": True, "chat_id": chat_id}), 200

            # ── Route ─────────────────────────────────────────────────────
            router = get_router()
            attached_video = has_video_edit_attachment(message)
            # Attachments travel in ``attachments`` (type/url), not the legacy
            # ``image`` field, so feed the real attachment kinds into the router
            # (mirrors /chat/stream). A question about an attached image/video
            # must reach vision/chat analysis, never media generation.
            _has_attached_image = bool(image_data) or ("image" in attached_kinds)
            _has_attached_video = bool(attached_video) or ("video" in attached_kinds)
            decision = router.classify(
                message, has_image=_has_attached_image, has_video=_has_attached_video, source=source
            )
            # vm-fix19: never generate fake images for real-world logos/products/people/places
            _filtered_caps = _vm_filter_fake_image_gen(message, decision.capabilities)

            caps_str = ", ".join(c.value for c in _filtered_caps)
            print(f"[Router] Dispatching /chat -> [{caps_str}]")

            # -- Dispatch --
            has_text = pm.Capability.TEXT in _filtered_caps
            has_image = pm.Capability.IMAGE in _filtered_caps
            has_video = pm.Capability.VIDEO in _filtered_caps

            pending_asset = get_pending_asset_request(asset_request_key(user_id, chat_id))
            if pending_asset and str(pending_asset.get("kind")) in ("image", "video"):
                has_image = str(pending_asset.get("kind")) == "image"
                has_video = str(pending_asset.get("kind")) == "video"
                has_text = False

            # Deterministic override: an uploaded clip is edited in place by the
            # browser's /api/editing/run bridge. It must never become a prompt for
            # text-to-video generation, even when a stale pending asset says so.
            if attached_video:
                has_image, has_text, has_video = False, True, False

            # Mixed-attachment analysis (image + document + video) is one
            # conversational turn: documents ride in the message text and the
            # media is already analysed, so never route it to fresh generation.
            if attachments and (
                "video" in attached_kinds
                or any(a.get("type") in ("document", "file") for a in attachments)
            ):
                has_image, has_text, has_video = False, True, False

            # An attached photo plus edit language is an image-edit request even
            # when the semantic router would otherwise call it a vision question.
            if reference_image:
                has_image, has_text, has_video = True, False, False

            if has_image or has_video:
                asset_kind = "video" if has_video else "image"
                message, clarification = _prepare_asset_request(
                    user_id, chat_id, message, asset_kind,
                    reference_image=reference_image,
                    context=context, confirm_generation=confirm_generation,
                )
                if clarification:
                    return _asset_clarification_json(
                        user_id, chat_id, clarification,
                        display_message=display_message, attachments=attachments,
                    )

            _request_meta = {
                "display_message": display_message,
                "attachments": attachments,
            }
            if has_video and has_text:
                return _dispatch_video_text_json(user_id, message, chat_id, image_data, **_request_meta)
            if has_video:
                return _dispatch_video_json(user_id, message, chat_id, image_data, **_request_meta)
            if has_text and has_image:
                return _dispatch_multi_json(user_id, message, chat_id, image_data, dedup_id=dedup_id, route=decision, **_request_meta)
            if has_image:
                return _dispatch_image_json(
                    user_id, message, chat_id, image_data, reference_image=reference_image,
                    dedup_id=dedup_id, **_request_meta,
                )
            return _dispatch_chat_json(
                user_id, message, chat_id, image_data, persona=persona,
                activity_session=activity_session, dedup_id=dedup_id, route=decision,
                welcome_greeting=welcome_greeting, **_request_meta,
            )

        finally:
            # Attach accumulated activity events to JSON response and clear session.
            try:
                activities = activity_session.get_history()
            except Exception:
                activities = []
            clear_current_session()

    except Exception as e:
        print(f"[CRITICAL] /chat crashed: {e}")
        return jsonify({
            "status": "error",
            "message": "Internal server error",
        }), 500


# ── Dispatch functions ────────────────────────────────────────────────────────
# Router decides.  These functions execute.  Each one calls an existing pipeline
# directly — no duplication of business logic.


def _request_display_message(data: dict, fallback: str = "") -> str:
    """The exact user-visible text, with no hidden model context attached."""
    data = data or {}
    if "display_message" in data:
        value = str(data.get("display_message") or "")
    else:
        value = str(fallback or "")
    return clean_user_display_text(value)


def _request_attachments(data: dict, image_data: str = "") -> list:
    """Normalize structured attachment metadata sent by the browser.

    Only display metadata is stored: attachment kind, a preview URL (usually a
    compact data URI) and the original file name. Raw analysis text never gets
    a place here, so a reload can never leak it into a chat bubble.
    """
    raw = (data or {}).get("attachments")
    items = raw if isinstance(raw, list) else []
    allowed = {"image", "video", "audio", "document", "file"}
    clean = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type") or item.get("kind") or "").strip().lower()
        if kind not in allowed:
            continue
        entry = {
            "type": kind,
            "url": str(item.get("url") or "").strip(),
            "name": str(item.get("name") or "").strip(),
        }
        try:
            _size = int(item.get("size") or 0)
        except Exception:
            _size = 0
        if _size > 0:
            entry["size"] = _size
        if not any(entry.values()):
            continue
        fingerprint = (entry["type"], entry["url"], entry["name"])
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        clean.append(entry)
    if image_data and not any(item["type"] == "image" for item in clean):
        clean.insert(0, {"type": "image", "url": image_data, "name": "Uploaded photo"})
    return clean


def _persist_chat_message(
    user_id: str, chat_id: str, role: str, content: str,
    image_url: str = "", video_url: str = "", image_data: str = "",
    attachments: list = None, dedup_id: str = "",
):
    """Persist a single message to Marcus memory (best-effort).

    ``image_data`` keeps a user's uploaded reference photo attached to the chat
    bubble after reload; generated media continues to use ``image_url``.
    ``dedup_id`` marks the user's single logical send so a stream retry or
    stream → /chat fallback re-send is recognised and dropped.
    """
    marcus = load_marcus(user_id)
    if not marcus:
        return
    resolved = chat_id or f"{marcus.profile.key}_main_chat"
    persist_kwargs = {
        "image_data": image_data, "image_url": image_url, "video_url": video_url,
    }
    if attachments:
        persist_kwargs["attachments"] = attachments
    if dedup_id:
        persist_kwargs["dedup_id"] = dedup_id
    try:
        marcus.memory.add_message(resolved, role, content, **persist_kwargs)
    except Exception as exc:
        print(f"[Dispatch] Failed to persist {role} message: {exc}")


# One logical browser attempt may only own one live request. Retries rotate the
# attempt_id, so a duplicate frame/send with the same attempt is a stale replay
# and is answered with the same quiet dedup response a persisted duplicate gets.
_VM_REQUEST_CLAIMS = {}
_VM_REQUEST_CLAIM_TTL_S = 300
_VM_REQUEST_CLAIM_LOCK = threading.Lock()


def _vm_claim_request_slot(user_id: str, endpoint: str, attempt_id: str) -> bool:
    attempt_id = str(attempt_id or "").strip()
    if not attempt_id:
        return True
    now = time.time()
    key = (str(user_id or ""), str(endpoint or ""), attempt_id)
    with _VM_REQUEST_CLAIM_LOCK:
        for old_key, claimed_at in list(_VM_REQUEST_CLAIMS.items()):
            if now - float(claimed_at) > _VM_REQUEST_CLAIM_TTL_S:
                _VM_REQUEST_CLAIMS.pop(old_key, None)
        if key in _VM_REQUEST_CLAIMS:
            print(f"[DEDUP] Duplicate in-flight {endpoint} attempt rejected: {attempt_id}")
            return False
        _VM_REQUEST_CLAIMS[key] = now
        return True


def _vm_turn_already_persisted(user_id: str, persona: str, chat_id: str, dedup_id: str) -> bool:
    """Check the effective chat (including the first-turn main-chat default)."""
    dedup_id = str(dedup_id or "").strip()
    if not dedup_id:
        return False
    try:
        brain = load_persona_brain(user_id, persona)
        if not brain:
            return False
        resolved = chat_id or f"{getattr(brain.profile, 'key', 'marcus')}_main_chat"
        recent = brain.memory.get_chat(resolved) or []
        return any(str(msg.get("dedup_id") or "") == dedup_id for msg in recent[-5:])
    except Exception as exc:
        print(f"[DEDUP] Persisted-turn check failed (non-fatal): {exc}")
        return False


def _asset_chat_history(user_id: str, chat_id: str) -> list:
    marcus = load_marcus(user_id)
    if not marcus:
        return []
    try:
        return marcus.memory.get_chat(chat_id) or []
    except Exception:
        return []


def _image_card_markup(image_url: str, alt: str = "Generated image") -> str:
    """Structured block rendered by vm_richrender.js as a real image card."""
    url = str(image_url or "").strip().replace("\n", " ").replace("|", "%7C")
    if not url:
        return ""
    label = str(alt or "Generated image").strip().replace("\n", " ").replace("|", "/") or "Generated image"
    return f"[[IMAGE_CARD: {url} | {label} | valleymind_image.png]]"


def _image_reply_copy(message: str, image_url: str, revised_prompt: str = "", reference: bool = False) -> str:
    """Conversational copy plus an embedded, downloadable generated image."""
    intro, followups = asset_generation_copy("image", message, reference=reference)
    card = _image_card_markup(image_url, revised_prompt or "Generated image")
    parts = [intro]
    if card:
        parts.append(card)
    parts.append(followups)
    return _privacy_guard("\n\n".join(part for part in parts if part))


def _chat_reference_image(message: str, image_data: str, intent_result=None):
    """Treat a chat attachment as an identity reference only for a full restage.

    Overlays, captions and small refinements are composed locally. A full
    outfit/background/identity replacement may use the image editor, but the
    original uploaded bytes/data URI are handed straight through — no vision
    description or hosted copy is substituted for them.
    """
    if not image_data or is_photo_overlay_request(message):
        return None
    if intent_result is not None and str(intent_result.get("intent") or "") == "modify":
        return None
    if not wants_reference_image_edit(message, True):
        return None
    mime = "image/jpeg"
    head = str(image_data)[:48].lower()
    if head.startswith("data:") and ";" in head:
        mime = str(image_data)[5:].split(";", 1)[0].strip() or "image/jpeg"
    return {"data": image_data, "mimeType": mime}


def _prepare_asset_request(
    user_id: str, chat_id: str, message: str, kind: str, reference_image=None,
    context: str = "", confirm_generation: bool = False,
):
    """Merge a clarification answer or ask 2-3 questions before generating.

    ``context``/``confirm_generation`` carry a follow-up chip's original brief
    out-of-band so the visible message stays exactly what the user sent.
    """
    key = asset_request_key(user_id, chat_id)
    pending = pop_pending_asset_request(key)
    visible = str(message or "").strip()
    carried_context = str(context or "").strip()
    if pending and str(pending.get("kind")) == kind:
        detail = visible
        if confirm_generation and carried_context:
            detail = f"{carried_context}\nAdditional direction from the user: {detail or 'create it now'}"
        return merge_pending_asset_request(pending, detail), None
    # A chip can confirm generation out-of-band even when the pending request
    # was lost (page reload/session change). The visible bubble still shows only
    # the short words the user actually clicked.
    effective = visible
    if confirm_generation and carried_context:
        effective = f"{carried_context}\n{visible or 'create it now'}"
    history = _asset_chat_history(user_id, chat_id)
    vague = needs_asset_clarification(effective, kind, history)
    if reference_image and str(kind).lower() == "image":
        vague = vague or needs_reference_edit_clarification(effective, history)
    if vague:
        reply = asset_clarification_message(effective, kind, reference=bool(reference_image))
        remember_pending_asset_request(key, kind, effective)
        return None, reply
    return effective, None


def _asset_clarification_json(user_id: str, chat_id: str, reply: str, display_message: str = "", attachments: list = None):
    _persist_chat_message(
        user_id, chat_id, "user", clean_user_display_text(display_message),
        attachments=attachments,
    )
    _persist_chat_message(user_id, chat_id, "assistant", reply)
    return jsonify({
        "status": "success",
        "chat_id": chat_id,
        "reply": reply,
        "text": reply,
        "detected_route": "asset_clarification",
    })


def _asset_clarification_stream(user_id: str, chat_id: str, reply: str, request_id="", turn_id="", attempt_id="", display_message: str = "", attachments: list = None):
    _persist_chat_message(
        user_id, chat_id, "user", clean_user_display_text(display_message),
        attachments=attachments,
    )
    _persist_chat_message(user_id, chat_id, "assistant", reply)

    def generate():
        yield _sse_padding_frame()
        yield _sse_frame({"reply": reply, "detected_route": "asset_clarification"}, request_id, turn_id, attempt_id)
        yield _sse_frame({"done": True, "chat_id": chat_id}, request_id, turn_id, attempt_id)

    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no', 'Connection': 'keep-alive'},
    )


def _embed_media_exchange(user_id: str, prompt: str, kind: str, chat_id: str):
    """Embed a media-generation exchange into semantic memory, off-thread.

    Text chats are embedded inside MarcusBrain; media generations bypass the
    brain, so without this a user's "remember that image you made me?" would
    find nothing.
    """
    def _bg():
        try:
            from core.brain import _get_memory_mgr
            mm = _get_memory_mgr()
            if mm:
                mm.save_sync(prompt, f"[generated a {kind} for this request]", chat_id, namespace=user_id)
        except Exception as exc:
            print(f"[MEMORY] media exchange embed failed: {exc}")

    Thread(target=_bg, daemon=True).start()


def _safe_persist_url(media_record: dict | None, source_url: str) -> str:
    """Resolve the URL to persist for a media message. Prefer our permanent
    GridFS path. If the GridFS save failed, only fall back to a URL that is our
    OWN (``/static/...``) — never an external provider URL, which may carry an
    expiry and rot. Returns "" if there's nothing safe to persist."""
    if media_record and media_record.get("local_path"):
        return media_record["local_path"]
    if source_url.startswith("/static/"):
        return source_url
    return ""


def _public_media_url(local_path: str) -> str:
    """Absolute stable URL for an app-served media path.

    The path 302-redirects to a fresh R2 presigned URL on every request, so the
    link itself never expires. Falls back to the relative path in local dev.
    """
    path = str(local_path or "")
    if path.startswith("/") and APP_BASE_URL:
        return APP_BASE_URL.rstrip("/") + path
    return path


def _spawn_video_generation(user_id: str, chat_id: str, message: str, reference_image=None) -> dict:
    """Run the full video lifecycle (generate → download → GridFS save → persist)
    in a background daemon thread, so it completes even if the browser
    disconnects mid-generation. Returns a mutable ``state`` dict the SSE stream
    can observe for progress and the final permanent URL.

    ``reference_image`` enables image-to-video on providers that support it.

    The chat message is persisted with our OWN permanent GridFS URL — never the
    provider's temporary signed URL (which carries an Expires param and would
    rot within hours).
    """
    state = {"done": False, "status": "submitted", "stored_url": "", "error": ""}

    def _run():
        try:
            dispatcher = get_video_dispatcher()
            task = dispatcher.generate(message, reference_image=reference_image)
            if task.status.value == "failed" or not task.video_url:
                state.update(done=True, status="failed", error=public_video_error(task.error))
                print(f"[VIDEO] Background generation failed: {task.error}")
                return

            media = get_media_manager(user_id)
            media_record = media.save_video(
                task.video_url, prompt=message, provider="video", chat_id=chat_id,
            )
            stored_url = media_record["local_path"] if media_record else ""
            if not stored_url:
                state.update(done=True, status="failed", error="Video generated but could not be saved")
                print("[VIDEO] Background save to gallery failed")
                return

            # Persist with our permanent URL so the video shows in the chat on
            # every future reload, independent of the browser session.
            _persist_chat_message(user_id, chat_id, "assistant", f"[Video: {stored_url}]", video_url=stored_url)
            _embed_media_exchange(user_id, message, "video", chat_id)
            state.update(done=True, status="completed", stored_url=stored_url)
            print(f"[VIDEO] Background generation complete, persisted {stored_url}")
        except Exception as exc:
            state.update(done=True, status="failed", error=public_video_error(exc))
            print(f"[VIDEO] Background generation crashed: {exc}")

    Thread(target=_run, daemon=True).start()
    return state


def _stream_video_state(state: dict, resolved_chat_id: str, updated_title=None, message: str = "", request_id="", turn_id="", attempt_id=""):
    """SSE generator that tails a background video ``state`` and emits progress,
    the final permanent URL, then done. Safe to abandon: if the client
    disconnects, the background thread still finishes the save + persist."""
    import time as _time
    yield _sse_padding_frame()
    intro, followups = asset_generation_copy("video", message) if message else ("", "")
    intro = _privacy_guard(intro)
    followups = _privacy_guard(followups)
    media_type = "video"
    yield _vm_media_status_frame(media_type, "intent", request_id, turn_id, attempt_id)
    yield _vm_media_status_frame(media_type, "generating", request_id, turn_id, attempt_id)
    yield _sse_frame({'intent': 'generating_video', 'query': '', 'status': 'preparing', 'status_message': 'Preparing video generation...'}, request_id, turn_id, attempt_id)
    if intro:
        yield _sse_frame({'token': intro}, request_id, turn_id, attempt_id)
    while not state["done"]:
        _time.sleep(2)
        yield _sse_frame({'intent': 'video_progress', 'status': state['status'], 'status_message': 'Generating video, this can take a few minutes...'}, request_id, turn_id, attempt_id)
    if state["error"]:
        yield _sse_frame({'error': public_video_error(state['error'])}, request_id, turn_id, attempt_id)
    else:
        yield _vm_media_status_frame(media_type, "saving", request_id, turn_id, attempt_id)
        yield _sse_frame({'video_url': state['stored_url']}, request_id, turn_id, attempt_id)
        if followups:
            yield _sse_frame({'token': followups}, request_id, turn_id, attempt_id)
    done_evt = {'done': True, 'chat_id': resolved_chat_id}
    if updated_title:
        done_evt['updated_title'] = updated_title
    yield _sse_frame(done_evt, request_id, turn_id, attempt_id)


# ── Video generation kill switch ─────────────────────────────────────────────

VIDEO_DISABLED_MESSAGE = (
    "Video generation is currently unavailable — it's turned off right now. "
    "Everything else still works, and any videos you've already made remain "
    "playable in your Video Gallery."
)


def _video_generation_enabled() -> bool:
    """Global kill switch for video generation. FAILS CLOSED: only an explicit
    truthy VIDEO_GENERATION_ENABLED turns it on; a missing or misconfigured var
    leaves video OFF. Applies to ALL users including the creator — no bypass.

    This is a permanent outer gate. Any future paywall / entitlement check must
    sit INSIDE this flag (only consulted when this returns True), never replace
    it: `if _video_generation_enabled() and user_has_video_access(...)`.
    """
    return os.getenv("VIDEO_GENERATION_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")


def _video_disabled_json(user_id, message, chat_id, display_message=None, attachments=None):
    """JSON response for a blocked video request. No provider is ever called."""
    resolved = chat_id or f"marcus_main_chat"
    _persist_chat_message(
        user_id, resolved, "user", clean_user_display_text(display_message or message),
        attachments=attachments,
    )
    _persist_chat_message(user_id, resolved, "assistant", VIDEO_DISABLED_MESSAGE)
    return jsonify({
        "status": "success",
        "chat_id": resolved,
        "character": "marcus",
        "reply": VIDEO_DISABLED_MESSAGE,
        "video_disabled": True,
    })


def _video_disabled_stream(user_id, message, chat_id, request_id="", turn_id="", attempt_id="", display_message=None, attachments=None):
    """SSE response for a blocked video request. No provider is ever called."""
    marcus = load_marcus(user_id)
    resolved = chat_id or (f"{marcus.profile.key}_main_chat" if marcus else chat_id)
    _persist_chat_message(
        user_id, resolved, "user", clean_user_display_text(display_message or message),
        attachments=attachments,
    )
    _persist_chat_message(user_id, resolved, "assistant", VIDEO_DISABLED_MESSAGE)

    def generate():
        yield _sse_padding_frame()
        yield _sse_frame({'token': VIDEO_DISABLED_MESSAGE}, request_id, turn_id, attempt_id)
        yield _sse_frame({'done': True, 'chat_id': resolved, 'video_disabled': True}, request_id, turn_id, attempt_id)

    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no', 'Connection': 'keep-alive'},
    )



def _vm_filter_fake_image_gen(message: str, capabilities):
    """STEP 2.4 / vm-fix19: Never call image generation for real-world logos,
    products, people, or places. If the request is asking to SEE/SHOW/FIND a
    real entity's logo/photo/picture (not to create/design/draw one), strip
    IMAGE capability and fall back to TEXT so we never produce fake AI images.
    Returns a (possibly filtered) tuple of capabilities."""
    try:
        caps = tuple(capabilities) if capabilities else ()
        if not caps:
            return caps
        # Check if IMAGE is in capabilities
        try:
            from core.provider_manager import Capability
            has_img = Capability.IMAGE in caps
        except Exception:
            has_img = any(getattr(c, 'value', c) == 'image' for c in caps)
        if not has_img:
            return caps
        text = (message or '').lower()
        # Explicit creative generation verbs — allow image gen.  A generation
        # verb anywhere in the prompt, paired with any visual/art noun, means
        # the user wants to CREATE (not look up) an image.  "portrait",
        # "character", "scene", etc. are valid image nouns here.
        creative_nouns = r"image|picture|photo|portrait|character|scene|figure|logo|poster|flyer|banner|artwork|illustration|graphic|icon|art|visual|infographic|diagram|rendering|sketch|painting|wallpaper|avatar|headshot|mockup"
        creative = re.search(r'\b(create|design|draw|generate|make|paint|illustrate|render|sketch|imagine|produce|compose|craft|build|edit|restyle|recolor)\b.{0,100}?' + creative_nouns + r'|' + creative_nouns + r'.{0,60}?\b(create|design|draw|generate|make|paint|illustrate|render|sketch|imagine|produce|compose|craft|build|edit|restyle|recolor)\b', text)
        if creative:
            return caps
        # Generation verb anywhere + any visual noun anywhere → always create.
        if re.search(r'\b(generate|create|draw|render|paint|design|make|produce|sketch|illustrate|imagine|compose|craft|build|edit|restyle|recolor)\b', text) and re.search(creative_nouns, text):
            return caps
        # Real-entity lookup patterns: show/find/display/what does X look like / logo of / photo of
        lookup = re.search(r'\b(show|find|get|display|see|view|what does|what do|look like|looks like|picture of|photo of|image of|logo of|logos? of|logo for|brand logo|product image|headshot of|portrait of)\b', text)
        entity = re.search(r'\b(logo|logos|product|products|person|people|place|places|brand|brands|company|companies|screenshot|headshot|portrait|face|celebrity|iphone|samsung|chatgpt|google|apple|microsoft|amazon|meta|nvidia)\b', text)
        if lookup and entity:
            # Strip IMAGE, keep/ensure TEXT
            filtered = tuple(c for c in caps if getattr(c, 'value', str(c)) != 'image')
            if not filtered:
                try:
                    from core.provider_manager import Capability
                    filtered = (Capability.TEXT,)
                except Exception:
                    filtered = caps
            print(f"[Router] vm-fix19: stripped IMAGE for real-entity lookup (no fake images): {text[:80]!r}")
            return filtered
        return caps
    except Exception:
        return capabilities


def _image_primary_budget():
    """Hard wall-clock budget for the HF Comfy stage (default 180s).

    Raised from 100s to 180s: a cold Comfy Space can take up to ~150s for a
    first render (model load + inference), so the router stage must survive
    that without killing a valid render. The 150s post-wake read timeout in
    ``core/image_gen.py`` plus the 35s wake-poll keeps the worst case at
    ~185s, which this 180s wall-clock budget covers for the common warm case.
    """
    try:
        return max(5.0, float(os.getenv("HF_IMAGE_PRIMARY_BUDGET", "180")))
    except (TypeError, ValueError):
        return 180.0


def _run_image_stage(fn, deadline_s, label):
    """Run one provider stage with a hard wall-clock deadline.

    The individual HTTP calls now have strict (connect, read) timeouts, but a
    wedged Space can still stall inside a third-party client (InferenceClient,
    ``view_api``) that exposes no timeout. Running the stage in a daemon thread
    and abandoning it at the deadline is the only way to guarantee the request
    falls back to a fast backup instead of hanging the turn.
    """
    state = {"result": None, "error": None, "done": False}

    def _worker():
        try:
            state["result"] = fn()
        except Exception as exc:  # reported to the caller, never raised here
            state["error"] = exc
        finally:
            state["done"] = True

    thread = threading.Thread(target=_worker, daemon=True, name=f"image-{label}")
    thread.start()
    thread.join(max(1.0, deadline_s))
    if not state["done"]:
        detail = f"{label} timed out after {deadline_s:.0f}s"
        print(f"[Router]   IMAGE {detail} — abandoning stage and falling back", flush=True)
        return None, detail
    if state["error"] is not None:
        err = f"{label} crashed: {state['error']}"
        print(f"[Router]   IMAGE {err}", flush=True)
        return None, err
    return state["result"], None


def _execute_image_chain(user_id, message, reference_image=None, size=None, model=None, steps=None):
    """One full pass over the image providers, in two bounded stages:

    1. our own HF Comfy Space, called directly so a stale "down" health flag
       can never route around the primary provider, hard-capped at
       ``HF_IMAGE_PRIMARY_BUDGET`` seconds (default 180s). Every HTTP call also
       uses strict (connect, read) timeouts, so a sleeping/stalled Space cannot
       hold the turn open for minutes;
    2. fast backups — Pollinations first (usually a few seconds), then any
       other configured non-Comfy provider — so a dead primary still returns an
       image instead of failing.

    Never raises; returns a (possibly failed) ProviderResult.
    """
    hf_token = os.getenv("HF_TOKEN") or ""
    prompt = _build_image_user_context(user_id, message)
    kwargs = {
        "prompt": prompt,
        "api_key": hf_token or None,
        "enhance": True,
        "reference_image": reference_image,
        "mode": "image_to_image" if reference_image else "text_to_image",
    }
    if steps is not None:
        kwargs["steps"] = steps
    if size is not None:
        kwargs["size"] = size
    if model:
        kwargs["model"] = model

    manager = pm.get_manager()
    primary_budget = _image_primary_budget()

    # Primary stage: always our own Comfy Space, in both create and edit mode.
    # Calling the provider object directly (instead of manager.execute) keeps
    # a health flag left "down" by an earlier failure from routing around it.
    comfy = next(
        (
            provider
            for provider in manager._providers.get(pm.Capability.IMAGE, [])
            if isinstance(provider, pm.ComfySpaceImageProvider)
        ),
        None,
    ) or pm.ComfySpaceImageProvider()

    print(
        f"[Router]   IMAGE stage 1: HF Comfy Space (budget {primary_budget:.0f}s, "
        f"mode={'edit' if reference_image else 'create'})",
        flush=True,
    )
    result, stage_error = _run_image_stage(
        lambda: comfy.execute(**kwargs),
        primary_budget,
        "HF Comfy image",
    )
    if result is not None:
        try:
            comfy.record(result)
        except Exception as record_exc:
            print(f"[Router]   IMAGE stage 1 record failed: {record_exc}", flush=True)
    if result is not None and result.success:
        print(
            f"[Router]   IMAGE stage 1 OK — provider={result.provider_name} "
            f"latency={result.latency_ms:.0f}ms",
            flush=True,
        )
        return result
    if result is None:
        result = pm.ProviderResult(
            success=False,
            error=stage_error or "Image generation failed unexpectedly",
        )
    else:
        print(f"[Router]   IMAGE stage 1 failed — {result.error}", flush=True)

    # Identity-preserving reference edits must never reach a hosted backup
    # provider (see ProviderManager.execute), so the secondary fallback is
    # text-to-image only.
    if reference_image:
        return result

    primary_reason = str(getattr(result, "error", "") or "unknown")
    print(
        f"[Router]   IMAGE fallback ? primary HF Comfy failed: {primary_reason}",
        flush=True,
    )

    # Stage 2: Cloudflare Workers AI (Flux 1 Schnell) ? fast, watermark-free.
    cf_provider = next(
        (
            provider
            for provider in manager._providers.get(pm.Capability.IMAGE, [])
            if isinstance(provider, pm.CloudflareImageProvider)
        ),
        None,
    ) or pm.CloudflareImageProvider()
    if (os.getenv("CLOUDFLARE_ACCOUNT_ID") or "").strip() and (os.getenv("CLOUDFLARE_API_TOKEN") or "").strip():
        print("[Router]   IMAGE stage 2: Cloudflare Workers AI Flux 1 Schnell", flush=True)
        try:
            cf_kwargs = dict(kwargs)
            cf_kwargs["reference_image"] = None
            cf_kwargs["mode"] = "text_to_image"
            cf_res = cf_provider.execute(**cf_kwargs)
            try:
                cf_provider.record(cf_res)
            except Exception:
                pass
        except Exception as cf_exc:
            cf_res = pm.ProviderResult(success=False, error=str(cf_exc)[:300])
        if cf_res.success:
            print(
                f"[Router]   IMAGE stage 2 OK ? provider=cloudflare_flux "
                f"latency={cf_res.latency_ms:.0f}ms "
                f"(served after primary HF Comfy failed: {primary_reason})",
                flush=True,
            )
            return cf_res
        print(f"[Router]   IMAGE stage 2 failed ? {cf_res.error}", flush=True)
    else:
        print("[Router]   IMAGE stage 2 skipped ? Cloudflare Workers AI not configured", flush=True)

    # Stage 3: fast backups. Pollinations first, then any other configured
    # non-Comfy/non-Cloudflare provider.
    candidates = [
        provider
        for provider in manager._providers.get(pm.Capability.IMAGE, [])
        if str(getattr(provider, "name", "")).lower()
        not in ("huggingface", "hugging face", "hf", "cloudflare_flux")
    ]
    candidates.sort(
        key=lambda p: (
            0 if "pollinations" in str(getattr(p, "name", "")).lower() else 1,
            getattr(p, "priority", 100),
        )
    )
    for sec in candidates:
        sec_name = getattr(sec, "name", "?")
        print(f"[Router]   IMAGE stage 2: trying secondary provider {sec_name}", flush=True)
        try:
            sec_kwargs = dict(kwargs)
            sec_kwargs["reference_image"] = None
            sec_kwargs["mode"] = "text_to_image"
            sec_res = sec.execute(**sec_kwargs)
            sec.record(sec_res)
        except Exception as sec_exc:
            print(
                f"[Router]   secondary provider {sec_name} crashed: {sec_exc}",
                flush=True,
            )
            continue
        if sec_res.success:
            print(
                f"[Router]   IMAGE stage 2 OK — provider={sec_name} "
                f"latency={sec_res.latency_ms:.0f}ms "
                f"(served after primary HF Comfy failed: {primary_reason})",
                flush=True,
            )
            return sec_res
        print(
            f"[Router]   secondary provider {sec_name} failed: {sec_res.error}",
            flush=True,
        )
    return result


def _image_failure_copy(reference_image, error):
    """User-facing copy for a fully-failed image chain: surface the real
    provider error instead of a misleading 'model is warming up' line."""
    if reference_image:
        return REFERENCE_EDIT_RETRY_MESSAGE
    real = str(error or "provider error").strip()[:300]
    return f"Image generation is currently unavailable ({real}). Please try again in a moment."


def _dispatch_image_json(user_id, message, chat_id, image_data, reference_image=None, display_message=None, attachments=None, dedup_id=""):
    """IMAGE → non-streaming JSON.  Reuses the existing ProviderManager image pipeline."""
    print(f"[Router]   Dispatch: IMAGE (json) — prompt={message[:120]!r}")

    _persist_chat_message(
        user_id, chat_id, "user", clean_user_display_text(display_message or message),
        image_data=image_data, attachments=attachments, dedup_id=dedup_id,
    )

    result = _execute_image_chain(user_id, message, reference_image=reference_image, steps=8)

    if not result.success:
        print(f"[Router]   IMAGE failed: {result.error}")
        message = _image_failure_copy(reference_image, result.error)
        return jsonify({"status": "error", "message": message}), 500

    image_url = result.data.get("image_url", "")
    revised = result.data.get("revised_prompt", "")
    print(f"[Router]   IMAGE success — provider={result.provider_name} latency={result.latency_ms:.0f}ms")

    media = get_media_manager(user_id)
    media_record = media.save_image(
        image_url, prompt=message, revised_prompt=revised,
        provider=result.provider_name, chat_id=chat_id,
    )
    stored_url = _safe_persist_url(media_record, image_url)
    if not stored_url:
        return jsonify({"status": "error", "message": "Image generated but could not be saved. Please try again."}), 500
    public_url = _public_media_url(stored_url)
    _embed_media_exchange(user_id, message, "image", chat_id)

    reply_copy = _image_reply_copy(message, public_url, revised, reference=bool(reference_image))
    _persist_chat_message(
        user_id, chat_id, "assistant",
        f"{reply_copy}\n\n[Image: {public_url}]", image_url=public_url,
    )

    return jsonify({
        "status": "success",
        "image_url": public_url,
        "image_path": stored_url,
        "media_id": (media_record or {}).get("media_id", ""),
        "r2_key": (media_record or {}).get("r2_key", ""),
        "provider": result.provider_name,
        "revised_prompt": revised,
        "reply": reply_copy,
        "text": reply_copy,
    })


def _dispatch_image_stream(user_id, message, chat_id, image_data, activity_session=None, request_id="", turn_id="", attempt_id="", reference_image=None, display_message=None, attachments=None, dedup_id=""):
    """IMAGE → SSE stream.  Reuses the existing ProviderManager image pipeline."""
    print(f"[Router]   Dispatch: IMAGE (stream) — prompt={message[:120]!r}")

    marcus = load_marcus(user_id)
    resolved_chat_id = chat_id or (f"{marcus.profile.key}_main_chat" if marcus else chat_id)

    if marcus:
        try:
            marcus.memory.add_message(
                resolved_chat_id, "user", clean_user_display_text(display_message or message),
                image_data=image_data, attachments=attachments, dedup_id=dedup_id,
            )
        except Exception:
            pass

    def generate():
        yield _sse_padding_frame()
        updated_title = None
        media_type = "image"
        yield _vm_media_status_frame(media_type, "intent", request_id, turn_id, attempt_id)
        yield _vm_media_status_frame(media_type, "generating", request_id, turn_id, attempt_id)
        activity_payload = _tag_sse_frames(
            drain_sse_activities(activity_session), request_id, turn_id, attempt_id
        )
        if activity_payload:
            yield activity_payload
        if message and resolved_chat_id:
            try:
                sessions = _list_user_sessions(user_id)
                current_title = next((s.get("title", "") for s in sessions if s.get("chat_id") == resolved_chat_id), None)
                if current_title in (None, "", "New Chat", "Untitled Thread"):
                    words = message.split()
                    if len(words) >= 3:
                        title = " ".join(words[:8]).rstrip(".,!?;:")
                        if len(title) > 60:
                            title = title[:60].rsplit(" ", 1)[0] if " " in title[:60] else title[:60]
                        if marcus:
                            marcus.memory.set_title(resolved_chat_id, title)
                        _upsert_chat_session_meta(user_id, resolved_chat_id, title=title, message_count=2)
                        updated_title = title
                    else:
                        _upsert_chat_session_meta(user_id, resolved_chat_id, message_count=2)
            except Exception as exc:
                print(f"[WARN] Auto-title fallback failed: {exc}")

        intro, followups = asset_generation_copy("image", message, reference=bool(reference_image))
        intro = _privacy_guard(intro)
        followups = _privacy_guard(followups)
        yield _sse_frame(
            {'intent': 'generating_image', 'query': message, 'reference': bool(reference_image)},
            request_id, turn_id, attempt_id,
        )
        yield _sse_frame({'token': intro}, request_id, turn_id, attempt_id)

        # Run the image provider chain in a worker thread and emit a
        # lightweight heartbeat every 10s so the client's 45s inactivity
        # timeout (index.html _vmReadWithTimeout) never kills a valid
        # CPU-Space render mid-generation.
        _img_state = {"result": None, "error": None}

        def _image_worker():
            try:
                _img_state["result"] = _execute_image_chain(
                    user_id, message, reference_image=reference_image, steps=8,
                )
            except Exception as exc:
                _img_state["error"] = str(exc)

        _worker = threading.Thread(target=_image_worker, daemon=True)
        _worker.start()
        _beat_elapsed = 0.0
        while _worker.is_alive():
            _worker.join(2.0)
            _beat_elapsed += 2.0
            if _beat_elapsed >= 10.0:
                _beat_elapsed = 0.0
                yield _sse_frame({'status': 'generating', 'heartbeat': True}, request_id, turn_id, attempt_id)
        _worker.join()

        result = _img_state["result"]
        if result is None:
            result = pm.ProviderResult(
                success=False,
                error=_img_state["error"] or "Image generation failed unexpectedly",
            )

        if not result.success:
            print(f"[Router]   IMAGE failed: {result.error}")
            error_copy = _image_failure_copy(reference_image, result.error)
            yield _sse_frame({'error': error_copy}, request_id, turn_id, attempt_id)
            yield _sse_frame({'done': True, 'chat_id': resolved_chat_id, 'updated_title': updated_title}, request_id, turn_id, attempt_id)
            return

        image_url = result.data.get("image_url", "")
        revised = result.data.get("revised_prompt", "")
        print(f"[Router]   IMAGE success — provider={result.provider_name} latency={result.latency_ms:.0f}ms")

        media = get_media_manager(user_id)
        yield _vm_media_status_frame(media_type, "saving", request_id, turn_id, attempt_id)
        media_record = media.save_image(
            image_url, prompt=message, revised_prompt=revised,
            provider=result.provider_name, chat_id=resolved_chat_id,
        )
        stored_url = _safe_persist_url(media_record, image_url)
        if not stored_url:
            yield _sse_frame({'error': 'Image generated but could not be saved. Please try again.'}, request_id, turn_id, attempt_id)
            yield _sse_frame({'done': True, 'chat_id': resolved_chat_id, 'updated_title': updated_title}, request_id, turn_id, attempt_id)
            return
        public_url = _public_media_url(stored_url)
        _embed_media_exchange(user_id, message, "image", resolved_chat_id)

        yield _sse_frame({'image_url': public_url, 'revised_prompt': revised, 'provider': result.provider_name}, request_id, turn_id, attempt_id)
        final_copy = _image_reply_copy(message, public_url, revised, reference=bool(reference_image))
        yield _sse_frame({'reply': final_copy}, request_id, turn_id, attempt_id)

        if marcus:
            try:
                marcus.memory.add_message(
                    resolved_chat_id, "assistant",
                    f"{final_copy}\n\n[Image: {public_url}]", image_url=public_url,
                )
            except Exception:
                pass

        yield _sse_frame({'done': True, 'chat_id': resolved_chat_id, 'updated_title': updated_title}, request_id, turn_id, attempt_id)

    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no', 'Connection': 'keep-alive'},
    )


def _dispatch_chat_json(user_id, message, chat_id, image_data, persona="marcus", activity_session=None, display_message=None, attachments=None, dedup_id="", route=None, welcome_greeting=None):
    """TEXT → non-streaming JSON, in the selected persona's voice."""
    marcus = load_persona_brain(user_id, persona)
    if not marcus:
        return jsonify({"status": "error", "message": "Marcus is not configured"}), 404

    auth = _current_auth()
    _initialize_user_memory(marcus, auth.get("email", ""))

    reply = marcus.respond(
        message, chat_id=chat_id, image_data=image_data,
        display_message=display_message, attachments=attachments,
        dedup_id=dedup_id, route=route,
        welcome_greeting=welcome_greeting,
    )
    meta = getattr(marcus, "last_response_meta", {}) or {}
    voice = (
        {"enabled": True, "spoken": False, "engine": "browser", "reason": "reply too long for blocking server TTS"}
        if len(reply) > 900
        # Each crew member speaks in their own configured voice
        else speak_marcus(reply, voice=getattr(marcus.profile, "voice", "") or "en-US-GuyNeural")
    )

    # Collect activity events from non-streaming respond() for frontend display.
    activity_events = getattr(marcus, "activity_events", []) or []

    updated_title = None
    if message and chat_id:
        try:
            sessions = _list_user_sessions(user_id)
            current_title = next((s.get("title", "") for s in sessions if s.get("chat_id") == chat_id), None)
            if current_title in (None, "", "New Chat", "Untitled Thread"):
                words = message.split()
                if len(words) >= 3:
                    title = " ".join(words[:8]).rstrip(".,!?;:")
                    if len(title) > 60:
                        title = title[:60].rsplit(" ", 1)[0] if " " in title[:60] else title[:60]
                    marcus.memory.set_title(chat_id, title)
                    _upsert_chat_session_meta(user_id, chat_id, title=title)
                    updated_title = title
        except Exception as exc:
            print(f"[WARN] Auto-title fallback failed: {exc}")

    resp = {
        "status": "success",
        "chat_id": chat_id or f"{marcus.profile.key}_main_chat",
        "character": normalize_persona(persona),
        "reply": reply,
        "voice": voice,
        "updated_title": updated_title,
        "sources": meta.get("sources") or [],
        "detected_route": str(meta.get("detected_route") or ""),
        "groq_used": bool(meta.get("groq_used")),
        "live_routing_used": bool(meta.get("live_routing_used")),
        "fallback_used": bool(meta.get("fallback_used")),
        "fallback_source": str(meta.get("fallback_source") or ""),
        "activity_events": activity_events,
    }
    if activity_session is not None:
        resp["activities"] = activity_session.get_history()
    return jsonify(resp)


def _sse_frame(payload, request_id="", turn_id="", attempt_id=""):
    """Build an SSE frame carrying the per-turn identity echoed by the client.

    Every frame from a chat stream is tagged so a late chunk from an aborted
    attempt can be rejected by the browser before it touches a newer bubble.
    """
    event = dict(payload) if isinstance(payload, dict) else {"token": payload}
    if request_id:
        event["request_id"] = request_id
    if turn_id:
        event["turn_id"] = turn_id
    if attempt_id:
        event["attempt_id"] = attempt_id
    return f"data: {json.dumps(event)}\n\n"


def _sse_padding_frame():
    """Immediate SSE comment frame used to open the stream right away.

    Render/nginx buffer a generator until its first bytes arrive. Image and
    video generators go straight into a 40-90s provider call, so without an
    immediate write the browser sits on "Thinking..." and proxies may hold the
    whole response. An SSE comment (leading colon) flushes the connection
    without emitting an event, so the client's media loader appears at once.
    """
    return ": stream-open\n\n"


def _vm_media_status_frame(media_type, stage, request_id="", turn_id="", attempt_id=""):
    """Immediate media-status SSE frame so the frontend can mount the curved
    blue vortex loader the instant image/video intent is classified, well
    before the 40-90s Hugging Face generation call returns.

    Stages:
      intent    - router classified image/video create/edit/reframe
      generating- HF Space/video call has started
      saving    - result is about to be persisted to the library (R2/GridFS)
    """
    messages = {
        "intent": "Understanding your intent...",
        "saving": "Saving to your library...",
    }
    if stage == "generating":
        messages["generating"] = "Generating your video..." if media_type == "video" else "Generating your image..."
    return _sse_frame(
        {
            "type": "media_pending",
            "media_type": media_type,
            "stage": stage,
            "message": messages[stage],
        },
        request_id, turn_id, attempt_id,
    )


def _tag_sse_frames(payload, request_id="", turn_id="", attempt_id=""):
    """Re-tag already-framed SSE text (e.g. activity events) with turn IDs."""
    if not payload:
        return ""
    frames = []
    for raw in str(payload).split("\n\n"):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("data: "):
            try:
                event = json.loads(line[6:].strip())
            except Exception:
                frames.append(line)
                continue
            frames.append(_sse_frame(event, request_id, turn_id, attempt_id).strip())
        else:
            frames.append(line)
    return "".join(frame + "\n\n" for frame in frames)


def _dispatch_chat_stream(user_id, message, chat_id, image_data, persona="marcus", activity_session=None, request_id="", turn_id="", attempt_id="", display_message=None, attachments=None, dedup_id="", route=None, welcome_greeting=None):
    """TEXT → SSE stream, in the selected persona's voice."""
    marcus = load_persona_brain(user_id, persona)
    if not marcus:
        return jsonify({"status": "error", "message": "Marcus not configured"}), 404

    auth = _current_auth()
    _initialize_user_memory(marcus, auth.get("email", ""))
    resolved_chat_id = chat_id or f"{marcus.profile.key}_main_chat"

    def generate():
        yield _sse_padding_frame()
        # Immediate status so Render/proxies see first bytes right away.
        yield _sse_frame({"type": "status", "step": "Thinking..."}, request_id, turn_id, attempt_id)

        import queue as _queue
        import threading as _threading

        updated_title = None
        if message and resolved_chat_id:
            try:
                sessions = _list_user_sessions(user_id)
                current_title = next((s.get("title", "") for s in sessions if s.get("chat_id") == resolved_chat_id), None)
                if current_title in (None, "", "New Chat", "Untitled Thread"):
                    words = message.split()
                    if len(words) >= 3:
                        title = " ".join(words[:8]).rstrip(".,!?;:")
                        if len(title) > 60:
                            title = title[:60].rsplit(" ", 1)[0] if " " in title[:60] else title[:60]
                        marcus.memory.set_title(resolved_chat_id, title)
                        _upsert_chat_session_meta(user_id, resolved_chat_id, title=title)
                        updated_title = title
            except Exception as exc:
                print(f"[WARN] Auto-title fallback failed: {exc}")

        # Yield any accumulated activity frames before streaming tokens.
        activity_payload = _tag_sse_frames(
            drain_sse_activities(activity_session), request_id, turn_id, attempt_id
        )
        if activity_payload:
            yield activity_payload

        _q = _queue.Queue()

        def _worker():
            try:
                # A single assistant turn may only publish ONE final reply. A second
                # reply payload would make the client render the same answer twice
                # (summary + follow-up, then another essay), so ignore late duplicates.
                final_reply_emitted = False
                for token in marcus.stream_respond(
                    message, chat_id=resolved_chat_id, image_data=image_data,
                    display_message=display_message, attachments=attachments,
                    dedup_id=dedup_id, route=route,
                    welcome_greeting=welcome_greeting,
                ):
                    if token is None:
                        continue
                    if isinstance(token, dict):
                        if "reply" in token:
                            if final_reply_emitted:
                                continue
                            final_reply_emitted = True
                        _q.put(("frame", token))
                    elif token:
                        _q.put(("frame", {"token": token}))
                _q.put(("done", None))
            except Exception as exc:
                _q.put(("error", str(exc)))
                _q.put(("done", None))

        try:
            from flask import copy_current_request_context as _copy_ctx
            _worker = _copy_ctx(_worker)
        except Exception:
            pass

        _t = _threading.Thread(target=_worker, daemon=True)
        _t.start()

        _worker_done = False
        while not _worker_done:
            try:
                kind, payload = _q.get(timeout=5.0)
            except _queue.Empty:
                # Keep-alive comment to prevent Render/proxy idle timeout.
                yield ": ping\n\n"
                continue
            if kind == "frame":
                yield _sse_frame(payload, request_id, turn_id, attempt_id)
            elif kind == "error":
                yield _sse_frame({"error": payload}, request_id, turn_id, attempt_id)
            elif kind == "done":
                _worker_done = True

        yield _sse_frame({
            "done": True,
            "chat_id": resolved_chat_id,
            "updated_title": updated_title,
            "reply_mode": bool(getattr(marcus, '_reply_mode', False)),
        }, request_id, turn_id, attempt_id)

    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no', 'Connection': 'keep-alive'},
    )


# ── Multi-capability dispatch (TEXT + IMAGE together) ────────────────────────
# The router returned multiple capabilities.  We execute each pipeline in order
# and stream/return them together.  Reuses all existing single-capability
# dispatch logic internally — zero duplication of ProviderManager calls.


def _dispatch_multi_json(user_id, message, chat_id, image_data, display_message=None, attachments=None, dedup_id="", route=None):
    """TEXT + IMAGE → non-streaming JSON.  Returns both text reply and image URL."""
    print(f"[Router]   Dispatch: TEXT+IMAGE (json) — prompt={message[:120]!r}")

    # ── 1. Generate text via Marcus Brain (it owns user persistence) ───
    marcus = load_marcus(user_id)
    text_reply = ""
    if marcus:
        auth = _current_auth()
        _initialize_user_memory(marcus, auth.get("email", ""))
        text_reply = marcus.respond(
            message, chat_id=chat_id, image_data=image_data,
            display_message=display_message, attachments=attachments,
            dedup_id=dedup_id, route=route,
        )
    meta = getattr(marcus, "last_response_meta", {}) or {} if marcus else {}

    # ── 2. Generate image via ProviderManager (HF_TOKEN default route) ────
    image_result = _execute_image_chain(user_id, message, steps=8)

    image_url = ""
    revised = ""
    if image_result.success:
        image_url = image_result.data.get("image_url", "")
        revised = image_result.data.get("revised_prompt", "")
        print(f"[Router]   IMAGE success — provider={image_result.provider_name} latency={image_result.latency_ms:.0f}ms")

        media = get_media_manager(user_id)
        media_record = media.save_image(
            image_url, prompt=message, revised_prompt=revised,
            provider=image_result.provider_name, chat_id=chat_id,
        )
        stored_url = _safe_persist_url(media_record, image_url)
        image_url = _public_media_url(stored_url) if stored_url else ""
    else:
        print(f"[Router]   IMAGE failed after retries: {image_result.error}")

    # ── 3. Persist ────────────────────────────────────────────────────
    if image_url:
        asset_copy = _image_reply_copy(message, image_url, revised)
        text_reply = _privacy_guard(f"{text_reply}\n\n{asset_copy}".strip())
    assistant_content = text_reply
    if image_url:
        assistant_content += f"\n\n[Image: {image_url}]"
    _persist_chat_message(user_id, chat_id, "assistant", assistant_content, image_url=image_url)

    voice = (
        {"enabled": True, "spoken": False, "engine": "browser", "reason": "reply too long for blocking server TTS"}
        if len(text_reply) > 900
        else speak_marcus(text_reply)
    )

    return jsonify({
        "status": "success",
        "chat_id": chat_id or (f"{marcus.profile.key}_main_chat" if marcus else chat_id),
        "character": "marcus",
        "reply": text_reply,
        "image_url": image_url,
        "revised_prompt": revised,
        "provider": image_result.provider_name,
        "voice": voice,
        "detected_route": str(meta.get("detected_route") or ""),
        "groq_used": bool(meta.get("groq_used")),
        "live_routing_used": bool(meta.get("live_routing_used")),
        "fallback_used": bool(meta.get("fallback_used")),
        "fallback_source": str(meta.get("fallback_source") or ""),
    })


def _dispatch_multi_stream(user_id, message, chat_id, image_data, activity_session=None, request_id="", turn_id="", attempt_id="", display_message=None, attachments=None, dedup_id="", route=None):
    """TEXT + IMAGE → SSE stream.  Streams text tokens first, then sends image URL.

    The frontend already handles both token events and image_url events in the
    same stream — text accumulates into a bubble, image renders below it.
    """
    print(f"[Router]   Dispatch: TEXT+IMAGE (stream) — prompt={message[:120]!r}")

    marcus = load_marcus(user_id)
    auth = _current_auth()
    resolved_chat_id = chat_id or (f"{marcus.profile.key}_main_chat" if marcus else chat_id)

    if marcus:
        _initialize_user_memory(marcus, auth.get("email", ""))

    def generate():
        yield _sse_padding_frame()
        updated_title = None
        activity_payload = _tag_sse_frames(
            drain_sse_activities(activity_session), request_id, turn_id, attempt_id
        )
        if activity_payload:
            yield activity_payload

        # ── 1. Stream text tokens via Marcus Brain ────────────────────
        if marcus:
            try:
                sessions = _list_user_sessions(user_id)
                current_title = next((s.get("title", "") for s in sessions if s.get("chat_id") == resolved_chat_id), None)
                if current_title in (None, "", "New Chat", "Untitled Thread"):
                    words = message.split()
                    if len(words) >= 3:
                        title = " ".join(words[:8]).rstrip(".,!?;:")
                        if len(title) > 60:
                            title = title[:60].rsplit(" ", 1)[0] if " " in title[:60] else title[:60]
                        marcus.memory.set_title(resolved_chat_id, title)
                        _upsert_chat_session_meta(user_id, resolved_chat_id, title=title)
                        updated_title = title
            except Exception as exc:
                print(f"[WARN] Auto-title fallback failed: {exc}")

            try:
                # Match the text-only stream: one final reply per assistant turn.
                final_reply_emitted = False
                for token in marcus.stream_respond(
                    message, chat_id=resolved_chat_id, image_data=image_data,
                    display_message=display_message, attachments=attachments,
                    dedup_id=dedup_id, route=route,
                ):
                    if token is None:
                        continue
                    if isinstance(token, dict):
                        if "reply" in token:
                            if final_reply_emitted:
                                continue
                            final_reply_emitted = True
                        yield _sse_frame(token, request_id, turn_id, attempt_id)
                    elif token:
                        yield _sse_frame({"token": token}, request_id, turn_id, attempt_id)
            except Exception as exc:
                yield _sse_frame({"error": str(exc)}, request_id, turn_id, attempt_id)

        # ── 2. Generate image via ProviderManager ─────────────────────
        media_type = "image"
        yield _vm_media_status_frame(media_type, "intent", request_id, turn_id, attempt_id)
        yield _vm_media_status_frame(media_type, "generating", request_id, turn_id, attempt_id)
        yield _sse_frame({"intent": "generating_image", "query": message}, request_id, turn_id, attempt_id)

        # Run the image provider chain in a worker thread and emit a
        # lightweight heartbeat every 10s so the client's 45s inactivity
        # timeout (index.html _vmReadWithTimeout) never kills a valid
        # CPU-Space render mid-generation.
        _img_state = {"result": None, "error": None}

        def _image_worker():
            try:
                _img_state["result"] = _execute_image_chain(user_id, message, steps=8)
            except Exception as exc:
                _img_state["error"] = str(exc)

        _worker = threading.Thread(target=_image_worker, daemon=True)
        _worker.start()
        _beat_elapsed = 0.0
        while _worker.is_alive():
            _worker.join(2.0)
            _beat_elapsed += 2.0
            if _beat_elapsed >= 10.0:
                _beat_elapsed = 0.0
                yield _sse_frame({'status': 'generating', 'heartbeat': True}, request_id, turn_id, attempt_id)
        _worker.join()

        image_result = _img_state["result"]
        if image_result is None:
            image_result = pm.ProviderResult(
                success=False,
                error=_img_state["error"] or "Image generation failed unexpectedly",
            )

        if image_result.success:
            image_url = image_result.data.get("image_url", "")
            revised = image_result.data.get("revised_prompt", "")
            print(f"[Router]   IMAGE success — provider={image_result.provider_name} latency={image_result.latency_ms:.0f}ms")

            media = get_media_manager(user_id)
            yield _vm_media_status_frame(media_type, "saving", request_id, turn_id, attempt_id)
            media_record = media.save_image(
                image_url, prompt=message, revised_prompt=revised,
                provider=image_result.provider_name, chat_id=resolved_chat_id,
            )
            stored_url = _safe_persist_url(media_record, image_url)
            public_url = _public_media_url(stored_url) if stored_url else ""
            if not public_url:
                yield _sse_frame({"error": "Image generated but could not be saved. Please try again."}, request_id, turn_id, attempt_id)
                yield _sse_frame({"done": True, "chat_id": resolved_chat_id, "updated_title": updated_title}, request_id, turn_id, attempt_id)
                return

            yield _sse_frame({"image_url": public_url, "revised_prompt": revised, "provider": image_result.provider_name}, request_id, turn_id, attempt_id)
            asset_copy = _image_reply_copy(message, public_url, revised)
            yield _sse_frame({"token": asset_copy}, request_id, turn_id, attempt_id)

            if marcus:
                try:
                    marcus.memory.add_message(
                        resolved_chat_id, "assistant",
                        f"{asset_copy}\n\n[Image: {public_url}]", image_url=public_url,
                    )
                except Exception:
                    pass
        else:
            print(f"[Router]   IMAGE failed: {image_result.error}")
            yield _sse_frame({"error": _image_failure_copy(None, image_result.error)}, request_id, turn_id, attempt_id)

        yield _sse_frame({
            "done": True,
            "chat_id": resolved_chat_id,
            "updated_title": updated_title,
            "reply_mode": bool(getattr(marcus, '_reply_mode', False)),
        }, request_id, turn_id, attempt_id)

    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no', 'Connection': 'keep-alive'},
    )


# ── Video generation dispatch ────────────────────────────────────────────────
# Video generation is fully asynchronous — the dispatcher manages the lifecycle
# (submit → poll → download) and yields progress events for SSE streaming.
# All ProviderManager interaction is encapsulated in the video providers.


def _dispatch_video_json(user_id, message, chat_id, image_data, display_message=None, attachments=None):
    """VIDEO → non-streaming JSON.  Blocks until video is ready or failed."""
    if not _video_generation_enabled():
        print("[Router]   VIDEO blocked — generation disabled (kill switch)")
        return _video_disabled_json(user_id, message, chat_id, display_message=display_message, attachments=attachments)
    print(f"[Router]   Dispatch: VIDEO (json) — prompt={message[:120]!r}")

    _persist_chat_message(
        user_id, chat_id, "user", clean_user_display_text(display_message or message),
        attachments=attachments,
    )

    dispatcher = get_video_dispatcher()
    task = dispatcher.generate(message, reference_image=image_data)

    if task.status.value == "failed":
        print(f"[Router]   VIDEO failed: {task.error}")
        return jsonify({"status": "error", "message": public_video_error(task.error)}), 500

    print(f"[Router]   VIDEO success — video_url={task.video_url}")

    media = get_media_manager(user_id)
    media_record = media.save_video(task.video_url, prompt=message, provider="video", chat_id=chat_id)
    if not media_record:
        # Never fall back to task.video_url — it's a temporary signed URL that
        # would rot. If GridFS save failed, report failure rather than persist
        # a link that dies within hours.
        return jsonify({"status": "error", "message": "Video generated but could not be saved. Please try again."}), 500
    stored_url = media_record["local_path"]
    _embed_media_exchange(user_id, message, "video", chat_id)

    intro, followups = asset_generation_copy("video", message)
    reply_copy = _privacy_guard(f"{intro}\n\n{followups}")
    _persist_chat_message(
        user_id, chat_id, "assistant",
        f"{reply_copy}\n\n[Video: {stored_url}]", video_url=stored_url,
    )

    return jsonify({
        "status": "success",
        "video_url": stored_url,
        "thumbnail_url": task.thumbnail_url,
        "task_id": task.task_id,
        "reply": reply_copy,
        "text": reply_copy,
    })


def _dispatch_video_stream(user_id, message, chat_id, image_data, activity_session=None, request_id="", turn_id="", attempt_id="", display_message=None, attachments=None):
    """VIDEO → SSE stream. Generation runs in a background thread (survives
    client disconnect); the stream just tails its progress."""
    if not _video_generation_enabled():
        print("[Router]   VIDEO blocked — generation disabled (kill switch)")
        return _video_disabled_stream(
            user_id, message, chat_id, request_id, turn_id, attempt_id,
            display_message=display_message, attachments=attachments,
        )
    print(f"[Router]   Dispatch: VIDEO (stream) — prompt={message[:120]!r}")

    marcus = load_marcus(user_id)
    resolved_chat_id = chat_id or (f"{marcus.profile.key}_main_chat" if marcus else chat_id)

    if marcus:
        try:
            marcus.memory.add_message(
                resolved_chat_id, "user", clean_user_display_text(display_message or message),
                attachments=attachments,
            )
        except Exception:
            pass

    state = _spawn_video_generation(user_id, resolved_chat_id, message, image_data)

    return Response(
        stream_with_context(_stream_video_state(
            state, resolved_chat_id, message=message,
            request_id=request_id, turn_id=turn_id, attempt_id=attempt_id,
        )),
        mimetype='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no', 'Connection': 'keep-alive'},
    )


def _build_image_user_context(user_id: str, prompt: str) -> str:
    """Prepend only image-relevant user preferences to the prompt.
    For images we inject: language (for text-in-image), cultural context,
    creative style — NOT all preferences blindly.  The user's explicit
    request is always passed through unchanged AFTER the context block and
    always takes precedence over any preference-derived hint."""
    try:
        settings = _load_settings(user_id)
        prefs = settings.get("preferences") or {}
        lang_section = settings.get("language") or {}
        culture_section = settings.get("culture") or {}
    except Exception:
        return prompt

    context_parts = []

    # Language context — affects text rendered inside images
    response_lang = lang_section.get("response_language") or ""
    if response_lang and response_lang != "en":
        context_parts.append(f"User's preferred language: {response_lang}")

    # Cultural expression — affects visual motifs and style
    cultural_expr = culture_section.get("cultural_expression") or ""
    if cultural_expr and cultural_expr != "off":
        context_parts.append(f"Cultural expression preference: {cultural_expr}")

    # Creative context — relevant for image generation
    creative_style = prefs.get("voice_style") or ""
    if creative_style:
        context_parts.append(f"Visual tone: {creative_style}")

    # Use-case context — helps tailor the image purpose
    use_cases = prefs.get("use_cases")
    if isinstance(use_cases, list) and use_cases:
        context_parts.append(f"User's creative context: {', '.join(use_cases[:3])}")

    if not context_parts:
        return prompt

    ctx = " | ".join(context_parts)
    # The explicit request below always takes precedence over this reference
    # context — preferences only add relevant colour, never override intent.
    return (
        f"[User context (reference only — the explicit request below always "
        f"takes precedence): {ctx}]\n{prompt}"
    )


def _dispatch_video_text_json(user_id, message, chat_id, image_data, display_message=None, attachments=None):
    """TEXT + VIDEO → non-streaming JSON.  Returns both text reply and video URL."""
    if not _video_generation_enabled():
        print("[Router]   TEXT+VIDEO blocked — generation disabled (kill switch)")
        return _video_disabled_json(
            user_id, message, chat_id,
            display_message=display_message, attachments=attachments,
        )
    print(f"[Router]   Dispatch: TEXT+VIDEO (json) — prompt={message[:120]!r}")

    # ── 1. Generate text via Marcus Brain (it owns user persistence) ───
    marcus = load_marcus(user_id)
    text_reply = ""
    if marcus:
        auth = _current_auth()
        _initialize_user_memory(marcus, auth.get("email", ""))
        text_reply = marcus.respond(
            message, chat_id=chat_id, image_data=image_data,
            display_message=display_message, attachments=attachments,
        )
    meta = getattr(marcus, "last_response_meta", {}) or {} if marcus else {}

    # ── 2. Generate video via VideoDispatcher ─────────────────────────
    dispatcher = get_video_dispatcher()
    task = dispatcher.generate(message, reference_image=image_data)

    video_url = ""
    video_error = ""
    if task.status.value != "failed" and task.video_url:
        print(f"[Router]   VIDEO success — provider url received")
        media = get_media_manager(user_id)
        media_record = media.save_video(task.video_url, prompt=message, provider="video", chat_id=chat_id)
        if media_record:
            video_url = media_record["local_path"]  # permanent GridFS URL only
        else:
            print("[Router]   VIDEO save-to-gallery failed; not persisting a temporary URL")
    else:
        video_error = public_video_error(task.error)
        print(f"[Router]   VIDEO failed: {task.error}")

    if video_error:
        text_reply = _privacy_guard(f"{text_reply}\n\n{video_error}".strip())

    # ── 3. Persist ────────────────────────────────────────────────────
    if video_url:
        intro, followups = asset_generation_copy("video", message)
        asset_copy = _privacy_guard(f"{intro}\n\n{followups}")
        text_reply = _privacy_guard(f"{text_reply}\n\n{asset_copy}".strip())
    # Marcus already persisted his own spoken reply above. Persisting the same
    # confirmation text again here produced TWO stacked assistant bubbles with
    # identical copy on reload, so this row only carries the generated video.
    if video_url:
        _persist_chat_message(
            user_id, chat_id, "assistant", f"[Video: {video_url}]", video_url=video_url,
        )
    elif video_error:
        _persist_chat_message(user_id, chat_id, "assistant", text_reply)

    voice = (
        {"enabled": True, "spoken": False, "engine": "browser", "reason": "reply too long for blocking server TTS"}
        if len(text_reply) > 900
        else speak_marcus(text_reply)
    )

    return jsonify({
        "status": "success",
        "chat_id": chat_id or (f"{marcus.profile.key}_main_chat" if marcus else chat_id),
        "character": "marcus",
        "reply": text_reply,
        "video_url": video_url,
        "video_error": video_error or None,
        "task_id": task.task_id,
        "voice": voice,
        "detected_route": str(meta.get("detected_route") or ""),
        "groq_used": bool(meta.get("groq_used")),
        "live_routing_used": bool(meta.get("live_routing_used")),
        "fallback_used": bool(meta.get("fallback_used")),
        "fallback_source": str(meta.get("fallback_source") or ""),
    })


def _dispatch_video_text_stream(user_id, message, chat_id, image_data, activity_session=None, request_id="", turn_id="", attempt_id="", display_message=None, attachments=None):
    """TEXT + VIDEO → SSE stream.  Streams text first, then video progress + URL."""
    if not _video_generation_enabled():
        print("[Router]   TEXT+VIDEO blocked — generation disabled (kill switch)")
        return _video_disabled_stream(
            user_id, message, chat_id, request_id, turn_id, attempt_id,
            display_message=display_message, attachments=attachments,
        )
    print(f"[Router]   Dispatch: TEXT+VIDEO (stream) — prompt={message[:120]!r}")

    marcus = load_marcus(user_id)
    auth = _current_auth()
    resolved_chat_id = chat_id or (f"{marcus.profile.key}_main_chat" if marcus else chat_id)

    if marcus:
        _initialize_user_memory(marcus, auth.get("email", ""))

    dispatcher = get_video_dispatcher()

    def generate():
        yield _sse_padding_frame()
        updated_title = None
        activity_payload = _tag_sse_frames(
            drain_sse_activities(activity_session), request_id, turn_id, attempt_id
        )
        if activity_payload:
            yield activity_payload

        # ── 1. Stream text tokens via Marcus Brain ────────────────────
        if marcus:
            try:
                sessions = _list_user_sessions(user_id)
                current_title = next((s.get("title", "") for s in sessions if s.get("chat_id") == resolved_chat_id), None)
                if current_title in (None, "", "New Chat", "Untitled Thread"):
                    words = message.split()
                    if len(words) >= 3:
                        title = " ".join(words[:8]).rstrip(".,!?;:")
                        if len(title) > 60:
                            title = title[:60].rsplit(" ", 1)[0] if " " in title[:60] else title[:60]
                        marcus.memory.set_title(resolved_chat_id, title)
                        _upsert_chat_session_meta(user_id, resolved_chat_id, title=title)
                        updated_title = title
            except Exception as exc:
                print(f"[WARN] Auto-title fallback failed: {exc}")

            try:
                # Match the text-only stream: one final reply per assistant turn.
                final_reply_emitted = False
                for token in marcus.stream_respond(
                    message, chat_id=resolved_chat_id, image_data=image_data,
                    display_message=display_message, attachments=attachments,
                ):
                    if token is None:
                        continue
                    if isinstance(token, dict):
                        if "reply" in token:
                            if final_reply_emitted:
                                continue
                            final_reply_emitted = True
                        yield _sse_frame(token, request_id, turn_id, attempt_id)
                    elif token:
                        yield _sse_frame({'token': token}, request_id, turn_id, attempt_id)
            except Exception as exc:
                yield _sse_frame({'error': str(exc)}, request_id, turn_id, attempt_id)

        # ── 2. Generate video in background (survives disconnect), tail it ─
        state = _spawn_video_generation(user_id, resolved_chat_id, message, image_data)
        for chunk in _stream_video_state(
            state, resolved_chat_id, updated_title=updated_title, message=message,
            request_id=request_id, turn_id=turn_id, attempt_id=attempt_id,
        ):
            yield chunk

    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no', 'Connection': 'keep-alive'},
    )


@app.route("/chat/stream", methods=["POST"])
def chat_stream():
    try:
        user_id, error = _require_login()
        if error:
            return error

        data = request.get_json(silent=True)
        if not data:
            return jsonify({"status": "error", "message": "No JSON body received"}), 400

        message = (data.get("message") or "").strip()
        if not message and not data.get("image") and not data.get("attachments"):
            return jsonify({"status": "error", "message": "message or image is required"}), 400

        chat_id = str(data.get("chat_id") or "").strip()
        image_data = str(data.get("image") or "").strip()
        display_message = _request_display_message(data, message)
        attachments = _request_attachments(data, image_data)
        # Attachment-only turns are valid: an empty composer with files still
        # needs a routing prompt, while the visible bubble stays media-only.
        if not message and attachments:
            message = "Please analyze the attached media."
        context = str(data.get("context") or "").strip()
        welcome_greeting = str(data.get("welcome_greeting") or "").strip()
        confirm_generation = bool(data.get("confirm_generation"))
        attached_video_for_intent = has_video_edit_attachment(message)
        attached_kinds = {str(a.get("type") or "") for a in attachments if isinstance(a, dict)}
        crew_intent = classify_video_intent(
            message,
            has_video=attached_video_for_intent or "video" in attached_kinds,
            has_image=bool(image_data) or "image" in attached_kinds,
            has_audio="audio" in attached_kinds,
            history=_asset_chat_history(user_id, chat_id),
        )
        reference_image = _chat_reference_image(message, image_data, crew_intent)
        source = str(data.get("source") or "").strip() or None
        persona = normalize_persona(data.get("persona"))
        dedup_id = str(data.get("_vm_dedup_id", "")).strip()
        # Per-turn SSE identity. A retry keeps the same turn_id but gets a fresh
        # attempt_id, so late frames from the aborted attempt are rejected.
        request_id = str(data.get("request_id") or data.get("turn_id") or "").strip() or str(uuid.uuid4())
        turn_id = str(data.get("turn_id") or request_id).strip() or request_id
        attempt_id = str(data.get("attempt_id") or request_id).strip() or request_id

        # ── vm-fix22 dedup: match on _vm_dedup_id, not message text. A first
        # turn has no chat_id yet, so check the default main chat as well.
        if not _vm_claim_request_slot(user_id, "stream", attempt_id):
            return jsonify({"status": "ok", "dedup": True, "chat_id": chat_id}), 200
        if _vm_turn_already_persisted(user_id, persona, chat_id, dedup_id):
            print(f"[DEDUP] Skipping duplicate _vm_dedup_id={dedup_id} chat_id={chat_id or 'main'}")
            return jsonify({"status": "ok", "dedup": True, "chat_id": chat_id}), 200

        # ── Request-scoped activity session ──
        activity_session = create_activity_session(user_id=user_id, persona=persona)

        # ── Route ─────────────────────────────────────────────────────
        router = get_router()
        attached_video = has_video_edit_attachment(message)
        # Attachments travel in ``attachments`` (type/url), not the legacy
        # ``image`` field, so feed the real attachment kinds into the router.
        # Otherwise a question about an attached image/video is routed without
        # the attachment context and can fall through to media generation.
        _has_attached_image = bool(image_data) or ("image" in attached_kinds)
        _has_attached_video = bool(attached_video) or ("video" in attached_kinds)
        decision = router.classify(
            message, has_image=_has_attached_image, has_video=_has_attached_video, source=source
        )
        # vm-fix19: never generate fake images for real-world logos/products/people/places
        _filtered_caps = _vm_filter_fake_image_gen(message, decision.capabilities)

        caps_str = ", ".join(c.value for c in _filtered_caps)
        print(f"[Router] Dispatching /chat/stream -> [{caps_str}]")

        # -- Dispatch --
        has_text = pm.Capability.TEXT in _filtered_caps
        has_image = pm.Capability.IMAGE in _filtered_caps
        has_video = pm.Capability.VIDEO in _filtered_caps

        pending_asset = get_pending_asset_request(asset_request_key(user_id, chat_id))
        if pending_asset and str(pending_asset.get("kind")) in ("image", "video"):
            has_image = str(pending_asset.get("kind")) == "image"
            has_video = str(pending_asset.get("kind")) == "video"
            has_text = False

        # An uploaded clip is edited in place by the browser's /api/editing/run
        # bridge. It must never be routed to text-to-video generation.
        if attached_video:
            has_image, has_text, has_video = False, True, False

        # Mixed-attachment analysis (image + document + video) is one
        # conversational turn: documents ride in the message text and the
        # media is already analysed, so never route it to fresh generation.
        if attachments and (
            "video" in attached_kinds
            or any(a.get("type") in ("document", "file") for a in attachments)
        ):
            has_image, has_text, has_video = False, True, False

        # Chat photo + edit language must reach the identity-preserving pipeline.
        if reference_image:
            has_image, has_text, has_video = True, False, False

        if has_image or has_video:
            asset_kind = "video" if has_video else "image"
            message, clarification = _prepare_asset_request(
                user_id, chat_id, message, asset_kind,
                reference_image=reference_image,
                context=context, confirm_generation=confirm_generation,
            )
            if clarification:
                return _asset_clarification_stream(
                    user_id, chat_id, clarification,
                    request_id=request_id, turn_id=turn_id, attempt_id=attempt_id,
                    display_message=display_message, attachments=attachments,
                )

        _turn_ids = {"request_id": request_id, "turn_id": turn_id, "attempt_id": attempt_id}
        _request_meta = {
            "display_message": display_message,
            "attachments": attachments,
        }
        if has_video and has_text:
            return _dispatch_video_text_stream(
                user_id, message, chat_id, image_data,
                activity_session=activity_session, **_turn_ids, **_request_meta,
            )
        if has_video:
            return _dispatch_video_stream(
                user_id, message, chat_id, image_data,
                activity_session=activity_session, **_turn_ids, **_request_meta,
            )
        if has_text and has_image:
            return _dispatch_multi_stream(
                user_id, message, chat_id, image_data,
                activity_session=activity_session, **_turn_ids, dedup_id=dedup_id, route=decision, **_request_meta,
            )
        if has_image:
            return _dispatch_image_stream(
                user_id, message, chat_id, image_data,
                activity_session=activity_session, **_turn_ids,
                reference_image=reference_image, dedup_id=dedup_id, **_request_meta,
            )
        return _dispatch_chat_stream(
            user_id, message, chat_id, image_data, persona=persona,
            activity_session=activity_session, **_turn_ids, dedup_id=dedup_id, route=decision,
            welcome_greeting=welcome_greeting, **_request_meta,
        )

    except Exception as e:
        print(f"[CRITICAL] /chat/stream crashed: {e}")
        return jsonify({"status": "error", "message": "Internal server error"}), 500


@app.route("/api/chat/message", methods=["POST"])
def api_chat_message():
    try:
        user_id, error = _require_login()
        if error:
            return error

        data = request.get_json(silent=True)
        if not data:
            return jsonify({"status": "error", "message": "No JSON body received"}), 400

        chat_id = str(data.get("session_id") or "").strip()
        user_message = str(data.get("message") or "").strip()
        ai_response = str(data.get("response") or "").strip()

        if not chat_id:
            return jsonify({"status": "error", "message": "session_id is required"}), 400
        if not user_message and not ai_response:
            return jsonify({"status": "error", "message": "message or response is required"}), 400

        marcus = load_marcus(user_id)
        if not marcus:
            return jsonify({"status": "error", "message": "Marcus not configured"}), 404

        if user_message:
            marcus.memory.add_message(chat_id, "user", user_message)
        if ai_response:
            marcus.memory.add_message(chat_id, "assistant", ai_response)

        return jsonify({"status": "success"})

    except Exception as e:
        print(f"[CRITICAL] /api/chat/message crashed: {e}")
        return jsonify({"status": "error", "message": "Internal server error"}), 500


@app.route("/api/generate-image", methods=["POST"])
def api_generate_image():
    reference_image = None
    try:
        user_id, error = _require_login()
        if error:
            return error

        data = request.get_json(silent=True)
        if not data:
            return jsonify({"status": "error", "message": "Please describe the image you want to create."}), 400

        prompt = str(data.get("prompt") or "").strip()
        reference_image_raw = data.get("reference_image")
        reference_image = None
        if isinstance(reference_image_raw, dict):
            ref_data = str(reference_image_raw.get("data") or "").strip()
            ref_url = str(reference_image_raw.get("url") or "").strip()
            ref_mime = str(reference_image_raw.get("mimeType") or "image/jpeg").strip()
            if ref_data or ref_url.startswith(("http://", "https://")):
                reference_image = {"data": ref_data, "url": ref_url, "mimeType": ref_mime}
        elif isinstance(reference_image_raw, str) and reference_image_raw.strip().startswith(("data:", "http://", "https://")):
            reference_image = {"data": reference_image_raw.strip()}

        size = data.get("size")
        requested_model = str(data.get("model") or "").strip() or None
        chat_id = str(data.get("chat_id") or data.get("session_id") or "").strip()

        if not prompt:
            return jsonify({"status": "error", "message": "Please describe the image you want to create."}), 400

        prompt, clarification = _prepare_asset_request(
            user_id, "", prompt, "image", reference_image=reference_image
        )
        if clarification:
            return jsonify({
                "status": "success",
                "detected_route": "asset_clarification",
                "reply": clarification,
                "text": clarification,
            })

        result = _execute_image_chain(
            user_id, prompt, reference_image=reference_image, size=size, model=requested_model,
        )

        if not result.success:
            print(f"[IMAGE] Provider execution failed: {result.error}")
            return jsonify({
                "status": "error",
                "message": _image_failure_copy(reference_image, result.error),
            }), 500

        image_url = result.data["image_url"]
        print(f"[IMAGE] Success — url={image_url} provider={result.provider_name} latency={result.latency_ms:.0f}ms")

        revised = str(result.data.get("revised_prompt") or "")
        media = get_media_manager(user_id)
        media_record = media.save_image(
            image_url, prompt=prompt, revised_prompt=revised,
            provider=result.provider_name, chat_id=chat_id,
        )
        stored_url = _safe_persist_url(media_record, image_url)
        if not stored_url:
            return jsonify({
                "status": "error",
                "message": "Image generated but could not be saved. Please try again.",
            }), 500
        public_url = _public_media_url(stored_url)

        reply_copy = _image_reply_copy(prompt, public_url, revised, reference=bool(reference_image))
        if chat_id:
            _embed_media_exchange(user_id, prompt, "image", chat_id)
            reference_data = ""
            if isinstance(reference_image, dict):
                reference_data = str(reference_image.get("data") or reference_image.get("url") or "")
            _persist_chat_message(
                user_id, chat_id, "user", clean_user_display_text(prompt),
                image_data=reference_data,
            )
            _persist_chat_message(
                user_id, chat_id, "assistant",
                f"{reply_copy}\n\n[Image: {public_url}]", image_url=public_url,
            )

        return jsonify({
            "status": "success",
            "image_url": public_url,
            "image_path": stored_url,
            "media_id": (media_record or {}).get("media_id", ""),
            "r2_key": (media_record or {}).get("r2_key", ""),
            "provider": result.provider_name,
            "mode": result.data.get("mode", ""),
            "revised_prompt": revised,
            "reply": reply_copy,
            "text": reply_copy,
        })

    except Exception as e:
        import traceback
        print(f"[IMAGE] EXCEPTION in api_generate_image: {e}")
        traceback.print_exc()
        return jsonify({
            "status": "error",
            "message": _image_failure_copy(reference_image, e),
        }), 500


@app.route("/api/studio/photo-enhance", methods=["POST"])
@app.route("/api/studio/remove-bg", methods=["POST"])
def api_studio_photo_enhance():
    """Studio photo finishing: Retouch / Auto Enhance / transparent cutout."""
    try:
        _, error = _require_login()
        if error:
            return error

        remove_background = request.path.rstrip("/").endswith("/remove-bg")
        mode = str(request.form.get("mode") or "").strip().lower()
        uploaded = request.files.get("image") or request.files.get("file")
        if uploaded and uploaded.filename:
            image_bytes = uploaded.read()
        else:
            payload = request.get_json(silent=True) or {}
            if not mode:
                mode = str(payload.get("mode") or "").strip().lower()
            raw = str(
                payload.get("image")
                or payload.get("image_data")
                or payload.get("data")
                or ""
            ).strip()
            if raw.startswith("data:"):
                raw = raw.partition(",")[2].strip()
            image_bytes = base64.b64decode(raw, validate=False) if raw else b""

        if not image_bytes:
            return jsonify({"status": "error", "message": "Please choose a photo first."}), 400
        if len(image_bytes) > 25 * 1024 * 1024:
            return jsonify({"status": "error", "message": "Please choose a smaller photo."}), 413

        if remove_background or mode in REMOVE_BG_MODES:
            finished, mime = remove_background_bytes(image_bytes)
            mode = "remove-bg"
        else:
            finished, mime = enhance_photo_bytes(image_bytes, mode or "auto")
            mode = mode if mode in ("auto", "retouch") else "auto"
        return jsonify({
            "status": "success",
            "mode": mode,
            "mime": mime,
            "transparent": mode == "remove-bg",
            "image": make_preview_data_uri(finished, mime),
        })
    except Exception as exc:
        print(f"[STUDIO PHOTO] Enhancement failed: {exc}")
        return jsonify({
            "status": "error",
            "message": "Photo finishing is temporarily unavailable. Please try again.",
        }), 500


# ── Settings API ─────────────────────────────────────────────────

_SETTINGS_DIR = PROJECT_ROOT / "memory_data" / "settings"


def _settings_path(user_id: str) -> Path:
    p = _SETTINGS_DIR / _safe_user_id(user_id)
    p.mkdir(parents=True, exist_ok=True)
    return p / "settings.json"


def _load_settings(user_id: str) -> dict:
    fpath = _settings_path(user_id)
    try:
        if fpath.exists():
            with open(fpath, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
    except (json.JSONDecodeError, OSError):
        pass
    return {}


def _save_settings(user_id: str, data: dict):
    fpath = _settings_path(user_id)
    try:
        fpath.parent.mkdir(parents=True, exist_ok=True)
        tmp = str(fpath) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, fpath)
    except OSError as exc:
        print(f"[ERROR] Failed to save settings: {exc}")


def _get_section_settings(user_id: str, section: str) -> dict:
    settings = _load_settings(user_id)
    return settings.get(section, {})


def _put_section_settings(user_id: str, section: str, data: dict):
    settings = _load_settings(user_id)
    settings[section] = data
    _save_settings(user_id, settings)


def _merge_section_settings(user_id: str, section: str, patch: dict):
    """Atomically merge *patch* keys into the existing section, preserving every
    key the patch does not mention.

    Why this exists: `_put_section_settings` replaces the whole section, which is
    correct for callers that read-modify-write the full object (cloud prefs,
    cloud_state, preferences setup status). But a partial save such as the
    per-persona voice map must NOT wipe unrelated keys (accent,
    personality_style, voice_preference). The read-modify-write happens here,
    inside one load/save cycle on the server, so there is no client-side race.
    """
    settings = _load_settings(user_id)
    current = settings.get(section)
    if not isinstance(current, dict):
        current = {}
    merged = dict(current)
    merged.update(patch)
    settings[section] = merged
    _save_settings(user_id, settings)


@app.route("/api/settings/<section>", methods=["GET", "POST", "PUT"])
def api_settings(section):
    user_id, error = _require_login()
    if error:
        return error
    allowed = {
        "account", "memory", "projects", "creator", "preferences",
        "appearance", "notifications", "knowledge", "billing",
        "privacy", "language", "culture", "integrations", "extensions",
        "interests", "goals", "accessibility", "security",
        "connected", "tutorials", "help", "cloud",
    }
    if section not in allowed:
        return jsonify({"status": "error", "message": "Unknown section"}), 400
    if request.method == "GET":
        data = _get_section_settings(user_id, section)
        return jsonify({"status": "success", "section": section, "data": data})
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"status": "error", "message": "Body must be a JSON object"}), 400
    # Opt-in atomic merge: a partial save (e.g. the per-persona voice map) must
    # not delete unrelated keys in the same section. Default behaviour stays an
    # exact section replacement so existing read-modify-write callers are
    # unaffected. The flag is a value on the existing route — no new endpoint,
    # no new keys accepted, same auth and response shape.
    merge = str(request.args.get("merge") or "").strip().lower() in ("1", "true", "yes")
    if merge:
        _merge_section_settings(user_id, section, body)
    else:
        _put_section_settings(user_id, section, body)
    # Personalization must actually change the brain, so every saved section is
    # mirrored into long-term memory as preferences the assistant can read.
    _mirror_settings_to_memory(user_id, section, body)
    return jsonify({"status": "success", "section": section, "message": "Saved"})


# ── Preferences Setup Status API ─────────────────────────────────────
# Server-side per-user flag that replaces the fragile sessionStorage
# "vm_pref_setup_pending" flag.  Stored inside the existing preferences
# section of settings.json — no second database, single source of truth.

@app.route("/api/settings/setup-status", methods=["GET", "POST"])
def api_settings_setup_status():
    user_id, error = _require_login()
    if error:
        return error
    prefs = _get_section_settings(user_id, "preferences")
    if request.method == "GET":
        status = prefs.get("preferences_setup_status", "not_started")
        # Authoritative derivation: if the user has saved any meaningful
        # preference data but the flag is still absent (legacy accounts where
        # the setup_status POST was clobbered by a concurrent preferences PUT,
        # or users who configured preferences manually via Settings without
        # going through the wizard), treat the setup as completed.  Only
        # applies when the flag is "not_started" (absent) — an explicit
        # "skipped" or "completed" is always preserved as-is.
        if status == "not_started":
            has_content = any(
                prefs.get(k)
                for k in ("communication_style", "use_cases", "voice_style",
                          "custom_preference", "expressive_language",
                          "preferred_characters", "multilingual_behavior")
            )
            if has_content:
                status = "completed"
        return jsonify({"status": "success", "setup_status": status})
    body = request.get_json(silent=True) or {}
    new_status = str(body.get("setup_status") or "").strip().lower()
    if new_status not in ("completed", "skipped", "not_started"):
        return jsonify({"status": "error", "message": "Invalid setup_status value"}), 400
    prefs["preferences_setup_status"] = new_status
    _put_section_settings(user_id, "preferences", prefs)
    return jsonify({"status": "success", "setup_status": new_status})


def _mirror_preference_to_memory(marcus, key: str, text: str, label: str):
    """Write one user preference into long-term memory as BOTH the legacy
    preference dict entry AND a first-class, AI-readable fact (the preference
    dict is only migrated into facts once, so newly saved keys must be added as
    facts explicitly to stay visible to the brain)."""
    text = str(text or "").strip()
    if not text or text.lower() in ("none", "n/a", "na"):
        return
    marcus.memory.remember_preference(key, text[:2000])
    marcus.memory.remember_fact(
        "preference",
        f"User prefers {label}: {text}"[:400],
        text[:2000],
        confidence=0.9,
    )


def _mirror_settings_to_memory(user_id: str, section: str, body: dict):
    """Persist relevant settings into the user's long-term memory so the brain
    can personalise recommendations and replies. This is the single choke point
    through which every Settings save reaches Marcus memory."""
    try:
        marcus = load_marcus(user_id)
        if not marcus:
            return
        if section == "language":
            lang = str(body.get("language") or "").strip()
            if lang:
                marcus.memory.long_term["reply_language"] = lang
            # NEW: persistent response language (canonical code, e.g. "ig", "pcm", "en")
            response_lang = str(body.get("response_language") or "").strip()
            if response_lang:
                marcus.memory.long_term["response_language"] = response_lang
            # Voluntarily-provided language & cultural background (NEVER inferred —
            # only what the user typed/selected explicitly). Kept as preferences
            # the brain may draw on, not as identity assertions.
            for key, label in (
                ("country", "country"),
                ("state_province", "region/state/province"),
                ("native_languages", "native language(s)"),
                ("cultural_background", "cultural background"),
            ):
                val = body.get(key)
                if isinstance(val, list):
                    val = ", ".join(str(i).strip() for i in val if str(i).strip())
                _mirror_preference_to_memory(marcus, f"language_{key}", val, label)
            prefer_no = body.get("prefer_not_to_say")
            if prefer_no is True or prefer_no == "true":
                marcus.memory.remember_preference("language_prefer_not_to_say", "true")
            elif prefer_no is False or prefer_no == "false":
                marcus.memory.remember_preference("language_prefer_not_to_say", "false")
            marcus.memory.save_memory()
        elif section == "culture":
            # CULTURAL IDENTITY is INDEPENDENT from response language (by design).
            cid = str(body.get("cultural_identity") or "").strip().lower()
            if cid:
                marcus.memory.long_term["culture_identity"] = cid
            use = body.get("use_cultural_adages")
            if use is not None:
                marcus.memory.long_term["use_cultural_adages"] = bool(use)
            # Cultural expression level (off/natural/deep) — stored as a stated
            # preference only; retrieval/rendering arrives in a later phase.
            expr = str(body.get("cultural_expression") or "").strip().lower()
            if expr:
                marcus.memory.long_term["cultural_expression"] = expr
                _mirror_preference_to_memory(marcus, "cultural_expression", expr, "the level of cultural expression in replies")
            marcus.memory.save_memory()
        elif section == "interests":
            tags = body.get("tags", body.get("interests"))
            if isinstance(tags, list):
                tags_text = ", ".join(str(t).strip() for t in tags if str(t).strip())
                if tags_text:
                    marcus.memory.remember_preference("interests", tags_text)
            elif isinstance(tags, str) and tags.strip():
                marcus.memory.remember_preference("interests", tags.strip())
            goals = body.get("goals")
            if isinstance(goals, list):
                goals_text = ", ".join(str(g).strip() for g in goals if str(g).strip())
                if goals_text:
                    marcus.memory.remember_preference("goals", goals_text)
        elif section == "goals":
            for key, val in body.items():
                if isinstance(val, str) and val.strip():
                    marcus.memory.remember_preference(key, val.strip())
        elif section == "preferences":
            _DISPLAY_LABELS = {
                "communication_style": "communication style",
                "communication_note": "extra communication guidance",
                "use_cases": "primary uses of ValleyMind",
                "use_cases_other": "what they use ValleyMind for (other)",
                "use_case_profile": "use-case profile and goals",
                "expressive_language": "expressive language features",
                "about_me": "personal information the user wants remembered",
                "custom_preference": "custom working preference",
                "voice_style": "voice style",
                "language": "response language",
            }
            for key, val in body.items():
                if val is None or val == "" or (isinstance(val, list) and not val):
                    continue
                text = str(val)
                if isinstance(val, list):
                    text = ", ".join(str(i) for i in val)
                text = text[:2000]
                marcus.memory.remember_preference(f"preferences_{key}", text)
                label = _DISPLAY_LABELS.get(key, key.replace("_", " "))
                marcus.memory.remember_fact(
                    "preference",
                    f"User prefers {label}: {text}"[:400],
                    text,
                    confidence=0.9,
                )
            # about_me is personal info the user explicitly wants remembered.
            # Store as a high-confidence fact so the brain treats it as
            # settled truth, not a tentative preference.
            about_me = str(body.get("about_me") or "").strip()
            if about_me:
                marcus.memory.remember_fact(
                    "identity",
                    f"User-provided personal context: {about_me}"[:400],
                    about_me[:2000],
                    confidence=1.0,
                )
            # use_case_profile gives richer context than the checkbox list.
            ucp = str(body.get("use_case_profile") or "").strip()
            if ucp:
                marcus.memory.remember_fact(
                    "preference",
                    f"User use-case profile: {ucp}"[:400],
                    ucp[:2000],
                    confidence=0.95,
                )
        elif section == "cloud":
            _CLOUD_LABELS = {
                "presentation": "Cloud character presentation",
                "personality_style": "Cloud personality style",
                "voice_preference": "Cloud voice preference",
                "appearance": "Cloud appearance preference",
                "accent": "Cloud accent color",
                "animation_intensity": "Cloud animation intensity",
                "cloud_name": "Cloud companion name",
            }
            for key, label in _CLOUD_LABELS.items():
                val = body.get(key)
                if val is None or val == "":
                    continue
                if isinstance(val, str) and val.strip().lower() in ("none", "auto", "n/a"):
                    continue
                _mirror_preference_to_memory(marcus, f"cloud_{key}", val, label)
        elif section in ("appearance", "notifications", "accessibility", "creator"):
            for key, val in body.items():
                if val is None or val == "":
                    continue
                text = str(val)
                if isinstance(val, list):
                    text = ", ".join(str(i) for i in val)
                marcus.memory.remember_preference(f"{section}_{key}", text[:2000])
    except Exception as exc:
        print(f"[SETTINGS] could not mirror {section} into memory: {exc}")


# ── Cloud API ────────────────────────────────────────────────────────────
# ValleyMind Cloud is the companion BODY around the EXISTING brain and
# memory. Nothing below creates an AI or a memory system: every message is
# handed to the same MarcusBrain.respond() the normal Chat tab uses, and the
# Chat's per-user long-term memory does all persistence. Cloud preferences
# live in the existing settings.json "cloud" section; runtime state lives in
# the settings-backed "cloud_state" section (deliberately NOT part of the
# settings API so it does not leak into mr-cleared preference mirroring).

@app.route("/api/cloud/chat", methods=["POST"])
def api_cloud_chat():
    try:
        user_id, error = _require_login()
        if error:
            return error
        data = request.get_json(silent=True) or {}
        message = str(data.get("message") or "").strip()
        if not message:
            return jsonify({"status": "error", "message": "message is required"}), 400
        chat_id = str(data.get("chat_id") or "").strip()
        persona = normalize_persona(data.get("persona"))
        # Optional screen-context frame shared through the EXPLICIT screen-share
        # flow. Frames are capped in size; invalid payloads are ignored. They are
        # passed into the EXISTING brain for the current turn only and are never
        # persisted into long-term memory (see persist_image_data in respond()).
        image_data = _sanitize_screen_frame(data.get("image_data"))
        # Also accept general image uploads (camera/screen share from companion)
        raw_image = str(data.get("image") or data.get("image_data_uri") or "").strip()
        if raw_image and not image_data:
            # Use vision service to validate
            vs = get_vision_service()
            valid, _ = vs.validate_image(raw_image)
            if valid:
                image_data = raw_image

        from core import cloud as cloud_model
        prefs = _get_section_settings(user_id, "cloud")

        augmented = cloud_model.augment_cloud_message(message, prefs)
        marcus = load_persona_brain(user_id, persona)
        if not marcus:
            return jsonify({"status": "error", "message": "Cloud companion is not configured"}), 404
        _initialize_user_memory(marcus, str(_current_auth().get("email", "")).strip())

        if image_data:
            # If no message or generic message, get description from vision
            if not message or message.lower() in ("image", "(image attached)", "what is this", "what's this"):
                try:
                    vs = get_vision_service()
                    desc = vs.describe_for_brain(image_data, message)
                    if desc and not desc.startswith("[Vision analysis unavailable"):
                        augmented = f"{augmented}\n\n[Vision Context]: {desc}"
                        if not message or message.lower() in ("image", "(image attached)"):
                            message = "What do you see in this image?"
                            augmented = cloud_model.augment_cloud_message(message, prefs)
                except Exception as e:
                    print(f"[VISION] Failed to pre-describe: {e}")
            reply = marcus.respond(
                augmented, chat_id=chat_id,
                image_data=image_data, persist_image_data=False,
            )
        else:
            reply = marcus.respond(augmented, chat_id=chat_id)
        meta = getattr(marcus, "last_response_meta", {}) or {}

        updated_title = None
        if message and chat_id:
            try:
                sessions = _list_user_sessions(user_id)
                current_title = next(
                    (str(s.get("title", "") or "") for s in sessions if s.get("chat_id") == chat_id),
                    None,
                )
                if not current_title or current_title in ("New Chat", "Untitled Thread"):
                    words = message.split()
                    if len(words) >= 3:
                        title = " ".join(words[:8]).rstrip(".,!?;:")
                        if len(title) > 60:
                            title = title[:60].rsplit(" ", 1)[0] if " " in title[:60] else title[:60]
                        try:
                            marcus.memory.set_title(chat_id, title)
                        except Exception as exc:
                            print(f"[CLOUD] set_title failed: {exc}")
                        _upsert_chat_session_meta(user_id, chat_id, title=title)
                        updated_title = title
            except Exception as exc:
                print(f"[WARN] Cloud auto-title failed: {exc}")

        return jsonify({
            "status": "success",
            "chat_id": chat_id or f"{getattr(marcus.profile, 'key', 'marcus')}_main_chat",
            "reply": reply,
            "personality_style": cloud_model.normalize_personality(prefs.get("personality_style")),
            "presentation": cloud_model.normalize_presentation(prefs.get("presentation")),
            "state": cloud_model.cloud_default_state(prefs),
            "animation": getattr(marcus, "last_animation", None),
            "updated_title": updated_title,
            "sources": list(meta.get("sources") or []),
            "fallback_used": bool(meta.get("fallback_used")),
        })
    except Exception as exc:
        print(f"[CRITICAL] /api/cloud/chat crashed: {exc}")
        return jsonify({"status": "error", "message": "Internal server error"}), 500


@app.route("/api/cloud/state", methods=["GET", "POST", "PUT"])
def api_cloud_state():
    try:
        user_id, error = _require_login()
        if error:
            return error
        from core import cloud as cloud_model
        prefs = _get_section_settings(user_id, "cloud")
        runtime = _get_section_settings(user_id, "cloud_state")
        if not isinstance(runtime, dict):
            runtime = {}
        base = cloud_model.cloud_default_state(prefs)
        if any(k in runtime for k in cloud_model.STATE_KEYS):
            base.update({k: runtime[k] for k in cloud_model.STATE_KEYS if k in runtime})
        if request.method == "GET":
            return jsonify({"status": "success", "state": base})
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return jsonify({"status": "error", "message": "Body must be a JSON object"}), 400
        state = cloud_model.normalize_state_patch(body, base=base)
        _put_section_settings(user_id, "cloud_state", state)
        return jsonify({"status": "success", "state": state})
    except Exception as exc:
        print(f"[CRITICAL] /api/cloud/state crashed: {exc}")
        return jsonify({"status": "error", "message": "Internal server error"}), 500


# ── Task execution layer ─────────────────────────────────────────────────
# The companion's safe, observable action system. The server NEVER runs
# generated code or shell commands: core.tasks only validates/plans a bounded
# set of browser-scoped actions, gates consequential ones behind explicit user
# confirmation, and records outcomes idempotently. The browser performs the
# actual interaction through the SEPARATE static/task_controller.js adapter.

@app.route("/api/task/plan", methods=["POST"])
def api_task_plan():
    from core import tasks as task_model
    try:
        user_id, error = _require_login()
        if error:
            return error
        data = request.get_json(silent=True) or {}
        request_text = str(data.get("request") or "").strip()
        if not request_text:
            return jsonify({"status": "error", "message": "request is required"}), 400
        permissions = task_model.normalize_permissions(data.get("permissions"))
        request_id = str(data.get("request_id") or "").strip()[:64]
        if request_id:
            cached = task_model.get_cached_plan(request_id)
            if cached is not None:
                return jsonify({
                    "status": "success",
                    "plan": cached,
                    "source": cached.get("source", "cache"),
                    "cached": True,
                })
        plan = task_model.build_plan(request_text, permissions=permissions)
        if request_id:
            task_model.cache_plan(request_id, plan)
        return jsonify({"status": "success", "plan": plan, "source": plan.get("source"), "cached": False})
    except task_model.ActionValidationError as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400
    except Exception as exc:
        print(f"[CRITICAL] /api/task/plan crashed: {exc}")
        return jsonify({"status": "error", "message": "Internal server error"}), 500


@app.route("/api/task/outcome", methods=["POST"])
def api_task_outcome():
    from core import tasks as task_model
    try:
        user_id, error = _require_login()
        if error:
            return error
        data = request.get_json(silent=True) or {}
        try:
            result = task_model.record_outcome(
                user_id,
                task_id=data.get("task_id"),
                step_id=data.get("step_id"),
                state=data.get("state"),
                outcome=data.get("outcome"),
                message=data.get("message", ""),
            )
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 400
        return jsonify(result)
    except Exception as exc:
        print(f"[CRITICAL] /api/task/outcome crashed: {exc}")
        return jsonify({"status": "error", "message": "Internal server error"}), 500


@app.route("/api/task/status", methods=["GET"])
def api_task_status():
    from core import tasks as task_model
    try:
        user_id, error = _require_login()
        if error:
            return error
        try:
            limit = int(request.args.get("limit", 20))
        except (TypeError, ValueError):
            limit = 20
        return jsonify({
            "status": "success",
            "states": list(task_model.TASK_STATES),
            "permissions": list(task_model.PERMISSIONS),
            "tasks": task_model.get_tasks(user_id, limit=limit),
        })
    except Exception as exc:
        print(f"[CRITICAL] /api/task/status crashed: {exc}")
        return jsonify({"status": "error", "message": "Internal server error"}), 500


# ── User profile endpoint ──────────────────────────────────────

@app.route("/api/settings/profile", methods=["GET", "PUT"])
def api_settings_profile():
    user_id, error = _require_login()
    if error:
        return error
    auth = _current_auth()
    email = str(auth.get("email") or "").strip()
    with _users_lock:
        users = _load_users()
        user = users.get(email, {})
    if request.method == "GET":
        display_name = user.get("name") or user.get("username") or (email.split("@")[0] if email else "")
        return jsonify({
            "status": "success",
            "profile": {
                "full_name": user.get("name", ""),
                "username": user.get("username", display_name),
                "name": display_name,
                "email": email,
                "avatar": user.get("picture", ""),
                "auth_method": user.get("auth_method", ""),
                "is_creator": user.get("is_creator", False),
                "created_at": user.get("created_at", ""),
            }
        })
    body = request.get_json(silent=True) or {}
    full_name = str(body.get("full_name") or "").strip()
    username = _normalize_username(body.get("username"))
    with _users_lock:
        users = _load_users()
        if email in users:
            if full_name:
                users[email]["name"] = full_name[:120]
            if username:
                if not _USERNAME_RE.match(username):
                    return jsonify({"status": "error", "message": "Username must be 3-24 characters using letters, numbers, dots, dashes or underscores"}), 400
                if _username_taken(users, username, exclude_email=email):
                    return jsonify({"status": "error", "message": "That username is already taken"}), 409
                users[email]["username"] = username
            if "picture" in body:
                users[email]["picture"] = str(body["picture"]).strip()
            _save_users(users)
        # Keep Marcus memory in sync so the brain refers to the user correctly.
        marcus = load_marcus(user_id)
        if marcus:
            try:
                if full_name:
                    marcus.memory.initialize_user_name(full_name)
                if username:
                    marcus.memory.remember_preference("username", username)
            except Exception as exc:
                print(f"[WARN] Failed to sync profile into memory: {exc}")
    return jsonify({"status": "success", "message": "Profile updated"})


# ── Account deletion (GDPR-style full wipe) ────────────────────

@app.route("/api/settings/account", methods=["DELETE"])
def api_settings_delete_account():
    user_id, error = _require_login()
    if error:
        return error
    auth = _current_auth()
    email = str(auth.get("email") or "").strip()

    # Remove the auth record from the users store.
    with _users_lock:
        users = _load_users()
        if email in users:
            users.pop(email, None)
            _save_users(users)

    # Drop the user's settings, sessions and long-term memory directories.
    try:
        import shutil
        for target in (
            _SETTINGS_DIR / _safe_user_id(user_id),
            PROJECT_ROOT / "memory_data" / "users" / str(user_id),
        ):
            if target.exists():
                shutil.rmtree(target, ignore_errors=True)
    except Exception as exc:
        print(f"[ERROR] Failed to remove user data on delete: {exc}")

    # Remove stored bearer tokens + chat/session records for this user.
    coll = auth_tokens_collection()
    if coll is not None:
        try:
            coll.delete_many({"user_id": user_id})
        except Exception as exc:
            print(f"[ERROR] Failed to purge auth tokens: {exc}")
    chats = chats_collection()
    if chats is not None:
        try:
            chats.delete_many({"user_id": user_id})
        except Exception as exc:
            print(f"[ERROR] Failed to purge chat records: {exc}")

    session.clear()
    return jsonify({"status": "success", "message": "Your account has been deleted"})


# ── Memory fields API (long-term memory) ───────────────────────

_MEMORY_FIELDS = [
    "about_me", "my_goals", "current_projects", "long_term_vision",
    "skills", "interests", "preferred_communication_style",
    "always_remember", "never_remember",
]


@app.route("/api/settings/memory-fields", methods=["GET", "PUT"])
def api_settings_memory_fields():
    user_id, error = _require_login()
    if error:
        return error
    if request.method == "GET":
        data = _get_section_settings(user_id, "memory")
        return jsonify({"status": "success", "fields": data})
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"status": "error", "message": "Body must be a JSON object"}), 400
    # Merge with existing
    existing = _get_section_settings(user_id, "memory")
    existing.update(body)
    _put_section_settings(user_id, "memory", existing)
    # Feed it into the memory the brain actually reads: store as a high-
    # confidence FACT so it appears in active_facts and shapes replies (a bare
    # preference dict is no longer injected once facts migration has run).
    marcus = load_marcus(user_id)
    if marcus:
        for key, val in body.items():
            val = str(val or "").strip()
            if not val:
                continue
            marcus.memory.remember_preference(key, val[:2000])
            label = key.replace("_", " ").strip()
            summary = val if key.lower() in ("about", "note", "remember", "bio") else f"User's {label}: {val}"
            marcus.memory.remember_fact("fact", summary[:400], val[:2000], confidence=0.95)
    return jsonify({"status": "success", "message": "Memory updated"})


# ── Memory timeline / review ───────────────────────────────────

@app.route("/api/settings/memory-timeline", methods=["GET"])
def api_settings_memory_timeline():
    user_id, error = _require_login()
    if error:
        return error
    marcus = load_marcus(user_id)
    if not marcus:
        return jsonify({"status": "success", "entries": []})
    try:
        mem = marcus.memory.get_full_memory()
        prefs = mem.get("preferences", {})
        identity = mem.get("identity", {})
        entries = []
        for k, v in prefs.items():
            entries.append({"key": k, "value": str(v)[:200], "type": "preference", "time": ""})
        for k, v in identity.items():
            entries.append({"key": k, "value": str(v)[:200], "type": "identity", "time": ""})
        return jsonify({"status": "success", "entries": entries})
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 500


# ── Projects CRUD ──────────────────────────────────────────────

@app.route("/api/settings/projects", methods=["GET", "POST"])
@app.route("/api/settings/projects/<project_id>", methods=["PUT", "DELETE"])
def api_settings_projects(project_id=None):
    user_id, error = _require_login()
    if error:
        return error
    settings = _load_settings(user_id)
    projects = settings.get("projects_list", [])
    if not isinstance(projects, list):
        projects = []

    if request.method == "GET":
        return jsonify({"status": "success", "projects": projects})

    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        pid = f"proj_{secrets.token_hex(6)}"
        project = {
            "id": pid,
            "name": str(body.get("name", "Untitled Project"))[:100],
            "description": str(body.get("description", ""))[:2000],
            "goal": str(body.get("goal", ""))[:500],
            "deadline": str(body.get("deadline", ""))[:100],
            "status": str(body.get("status", "active"))[:20],
            "created_at": datetime.now().isoformat(),
            "updated_at": datetime.now().isoformat(),
        }
        projects.append(project)
        settings["projects_list"] = projects
        _save_settings(user_id, settings)
        # Update Marcus memory
        marcus = load_marcus(user_id)
        if marcus:
            marcus.memory.remember_preference("current_project", project["name"])
        return jsonify({"status": "success", "project": project})

    if not project_id:
        return jsonify({"status": "error", "message": "project_id required"}), 400

    if request.method == "PUT":
        body = request.get_json(silent=True) or {}
        for p in projects:
            if p.get("id") == project_id:
                for key in ("name", "description", "goal", "deadline", "status"):
                    if key in body:
                        p[key] = str(body[key])[:2000]
                p["updated_at"] = datetime.now().isoformat()
                break
        settings["projects_list"] = projects
        _save_settings(user_id, settings)
        return jsonify({"status": "success", "message": "Project updated"})

    if request.method == "DELETE":
        projects = [p for p in projects if p.get("id") != project_id]
        settings["projects_list"] = projects
        _save_settings(user_id, settings)
        return jsonify({"status": "success", "message": "Project deleted"})

    return jsonify({"status": "error", "message": "Method not allowed"}), 405


# ── Storage usage (real data) ──────────────────────────────────

def _get_storage_usage(user_id: str) -> dict:
    usage = {"images_mb": 0, "videos_mb": 0, "documents_mb": 0, "knowledge_mb": 0, "memory_mb": 0, "cache_mb": 0}
    try:
        # Count generated images
        gen_dir = PROJECT_ROOT / "static" / "generated"
        if gen_dir.exists():
            total_bytes = sum(f.stat().st_size for f in gen_dir.glob("**/*") if f.is_file())
            usage["images_mb"] = round(total_bytes / (1024 * 1024), 1)

        # Memory data
        mem_dir = PROJECT_ROOT / "memory_data" / "users" / _safe_user_id(user_id)
        if mem_dir.exists():
            total_bytes = sum(f.stat().st_size for f in mem_dir.glob("**/*") if f.is_file())
            usage["memory_mb"] = round(total_bytes / (1024 * 1024), 1)

        # Settings/knowledge
        settings_dir = PROJECT_ROOT / "memory_data" / "settings"
        if settings_dir.exists():
            total_bytes = sum(f.stat().st_size for f in settings_dir.glob("**/*") if f.is_file())
            usage["documents_mb"] = round(total_bytes / (1024 * 1024), 1)

        # Cache estimate
        usage["cache_mb"] = round(usage["memory_mb"] * 0.15, 1)

        total = sum(usage.values())
        usage["total_mb"] = round(total, 1)
        usage["available_mb"] = round(max(500 - total, 0), 1)
        usage["used_pct"] = round(min((total / 500) * 100, 100), 1)
    except Exception:
        pass
    return usage


@app.route("/api/settings/storage", methods=["GET"])
def api_settings_storage():
    user_id, error = _require_login()
    if error:
        return error
    return jsonify({"status": "success", "usage": _get_storage_usage(user_id)})


# ── Usage analytics ────────────────────────────────────────────

@app.route("/api/settings/usage", methods=["GET"])
def api_settings_usage():
    user_id, error = _require_login()
    if error:
        return error
    marcus = load_marcus(user_id)
    sessions = _load_sessions_index(user_id)
    total_messages = sum(int(s.get("message_count", 0)) for s in sessions)

    images_done, videos_done = _get_usage_counts(user_id)
    tier = _get_user_tier(user_id)
    limits = _tier_limits()

    usage = {
        "chat_sessions": len(sessions),
        "chat_messages": total_messages,
        "tier": tier,
        "images_generated": images_done,
        "videos_generated": videos_done,
        "images_limit": limits[tier]["images"],
        "videos_limit": limits[tier]["videos"],
        "limits": limits,
        "memory_entries": len(marcus.memory.get_full_memory().get("preferences", {})) + len(marcus.memory.get_full_memory().get("identity", {})) if marcus else 0,
        "knowledge_items": len(_load_settings(user_id).get("knowledge_items", []) or []),
        "storage_mb": _get_storage_usage(user_id).get("total_mb", 0),
        "sessions": sessions[:50],
    }
    return jsonify({"status": "success", "usage": usage})


def _tier_limits() -> dict:
    """Per-tier caps (env-overridable). Paid video count is the creator-set ACTIVE
    limit (see _video_active_limit), which is always clamped to the authoritative
    VIDEO_GENERATION_LIMIT env maximum. Display + gate share this one source."""
    def _i(name, default):
        try:
            return int(os.getenv(name, str(default)))
        except (TypeError, ValueError):
            return default
    return {
        "free": {"images": _i("FREE_IMAGE_LIMIT", 30), "videos": _i("FREE_VIDEO_LIMIT", 5)},
        "paid": {"images": _i("PAID_IMAGE_LIMIT", 1000), "videos": _video_active_limit()},
    }


def _video_env_max() -> int:
    """Authoritative maximum for a paid user's video generations. The Render env
    var VIDEO_GENERATION_LIMIT is the ceiling — the creator can only lower the
    active limit, never raise it above this. Defaults to 200."""
    try:
        return max(1, int(os.getenv("VIDEO_GENERATION_LIMIT", "200") or 200))
    except (TypeError, ValueError):
        return 200


def _video_active_limit() -> int:
    """The creator-set ACTIVE video limit (50/100/200). Persisted in the app_config
    doc so it takes effect immediately without a deploy, and clamped to the env max.
    Falls back to the env maximum when unset or the DB is unreachable."""
    ceiling = _video_env_max()
    try:
        override = int(os.getenv("_VIDEO_ACTIVE_LIMIT_OVERRIDE", "") or 0)
        if override > 0:
            return max(1, min(override, ceiling))
    except (TypeError, ValueError):
        pass
    try:
        coll = app_config_collection()
        if coll is not None:
            doc = coll.find_one({"_id": "video_config"})
            if doc and doc.get("active_limit") is not None:
                return max(1, min(int(doc["active_limit"]), ceiling))
    except Exception as exc:
        print(f"[VIDEO] active limit read failed: {exc}")
    return ceiling


def _video_limit_for(user_id: str) -> int:
    """Per-user video limit. Normal paid users get the creator-set ACTIVE limit;
    the creator's own testing always uses the full env maximum so testing quota is
    never shared with (or capped by the settings meant for) normal users."""
    email = _current_auth().get("email", "")
    if _is_creator(email):
        return _video_env_max()
    return _video_active_limit()


def _get_user_tier(user_id: str) -> str:
    users = _load_users()
    for u in users.values():
        if _safe_user_id(u.get("email", "")) == user_id:
            t = str(u.get("tier", "free")).strip().lower()
            return t if t in ("free", "paid") else "free"
    return "free"


def _get_usage_counts(user_id: str) -> tuple:
    coll = usage_collection()
    if coll is not None:
        try:
            doc = coll.find_one({"_id": user_id}) or {}
            return int(doc.get("images", 0)), int(doc.get("videos", 0))
        except Exception as exc:
            print(f"[USAGE] read failed: {exc}")
    return 0, 0


# ── Knowledge items ────────────────────────────────────────────

def _sync_knowledge_to_memory(user_id: str, items: list) -> None:
    """Mirror the user's knowledge items into their brain memory so the chat
    engine can ground answers in them (see MarcusBrain._user_documents_context).
    Best-effort — never blocks the settings write on failure."""
    try:
        marcus = load_marcus(user_id)
        if not marcus:
            return
        docs = []
        for it in items or []:
            content = str(it.get("content") or "").strip()
            if not content:
                continue
            docs.append({
                "id": it.get("id"),
                "title": it.get("title") or "Untitled",
                "type": it.get("type") or "note",
                "content": content,
            })
        marcus.memory.long_term["documents"] = docs
        marcus.memory.save_memory()
    except Exception as exc:
        print(f"[KNOWLEDGE] Failed to sync knowledge to memory: {exc}")


@app.route("/api/settings/knowledge", methods=["GET", "POST", "DELETE"])
def api_settings_knowledge():
    user_id, error = _require_login()
    if error:
        return error
    settings = _load_settings(user_id)
    items = settings.get("knowledge_items", [])
    if not isinstance(items, list):
        items = []

    if request.method == "GET":
        return jsonify({"status": "success", "items": items})

    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        # PDFs carry extracted text (client-side, via pdf.js) and can be long;
        # notes stay short. Cap generously so real documents survive.
        is_doc = str(body.get("type", "note")) in ("pdf", "doc", "txt")
        max_len = 40000 if is_doc else 5000
        item = {
            "id": f"know_{secrets.token_hex(6)}",
            "type": str(body.get("type", "note"))[:50],
            "title": str(body.get("title", "Untitled"))[:200],
            "content": str(body.get("content", ""))[:max_len],
            "created_at": datetime.now().isoformat(),
        }
        items.append(item)
        settings["knowledge_items"] = items
        _save_settings(user_id, settings)
        # Mirror into the user's brain memory so it's retrievable in chat.
        _sync_knowledge_to_memory(user_id, items)
        return jsonify({"status": "success", "item": item})

    if request.method == "DELETE":
        body = request.get_json(silent=True) or {}
        item_id = str(body.get("id") or "").strip()
        items = [i for i in items if i.get("id") != item_id]
        settings["knowledge_items"] = items
        _save_settings(user_id, settings)
        _sync_knowledge_to_memory(user_id, items)
        return jsonify({"status": "success", "message": "Deleted"})

    return jsonify({"status": "error", "message": "Method not allowed"}), 405


# ── Media library ──────────────────────────────────────────────

@app.route("/api/settings/media", methods=["GET", "DELETE"])
def api_settings_media():
    user_id, error = _require_login()
    if error:
        return error
    if request.method == "DELETE":
        body = request.get_json(silent=True) or {}
        url = str(body.get("url") or "").strip()
        if url:
            fname = url.rsplit("/", 1)[-1]
            fpath = PROJECT_ROOT / "static" / "generated" / fname
            if fpath.exists() and fpath.is_file():
                fpath.unlink()
                return jsonify({"status": "success", "message": "Deleted"})
        return jsonify({"status": "error", "message": "File not found"}), 404
    images = []
    gen_dir = PROJECT_ROOT / "static" / "generated"
    if gen_dir.exists():
        for f in sorted(gen_dir.glob("*.*"), key=lambda x: x.stat().st_mtime, reverse=True):
            ext = f.suffix.lower()
            if ext in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
                images.append({
                    "url": f"/static/generated/{f.name}",
                    "name": f.name,
                    "size_kb": round(f.stat().st_size / 1024, 1),
                    "type": "image",
                    "created_at": datetime.fromtimestamp(f.stat().st_mtime).isoformat(),
                })
    return jsonify({"status": "success", "images": images, "videos": []})


# ── Billing/plans info ─────────────────────────────────────────

@app.route("/api/settings/billing", methods=["GET"])
def api_settings_billing():
    user_id, error = _require_login()
    if error:
        return error
    return jsonify({
        "status": "success",
        "plan": "free",
        "subscription_status": "active",
        "billing_history": [],
        "payment_methods": [],
        "invoices": [],
        "usage": {
            "monthly_chats": 0,
            "monthly_images": 0,
            "credits_remaining": 100,
            "monthly_limit": 100,
        },
        "plans": {
            "free": {
                "name": "Free",
                "price": 0,
                "currency": "NGN",
                "features": ["100 chats/month", "50 images/month", "Basic memory", "Standard support"],
            },
            "pro": {
                "name": "Pro",
                "price": 15000,
                "currency": "NGN",
                "features": ["Unlimited chats", "500 images/month", "Advanced memory", "Priority support", "Knowledge base", "Creator profile"],
            },
            "enterprise": {
                "name": "Enterprise",
                "price": 50000,
                "currency": "NGN",
                "features": ["Everything in Pro", "Unlimited images", "Team access", "Custom integrations", "Dedicated support", "API access"],
            },
        },
    })


# ── Login history / devices / active sessions ──────────────────

@app.route("/api/settings/security", methods=["GET"])
def api_settings_security():
    user_id, error = _require_login()
    if error:
        return error
    auth = _current_auth()
    return jsonify({
        "status": "success",
        "two_factor_enabled": False,
        "connected_accounts": [
            {"provider": "google", "connected": bool(auth.get("email"))},
        ],
        "login_history": [
            {
                "time": datetime.now().isoformat(),
                "ip": request.remote_addr or "127.0.0.1",
                "device": request.headers.get("User-Agent", "Unknown")[:100],
            }
        ],
        "devices": [
            {
                "name": request.headers.get("User-Agent", "Current Device")[:50],
                "current": True,
                "last_active": datetime.now().isoformat(),
            }
        ],
        "active_sessions": 1,
    })


# ── Developer Mode API (internal only; never exposed in normal UI) ──────


def _dev_providers_payload() -> dict:
    """Single source of truth for Developer Mode provider cards."""
    return {
        "status": "success",
        "providers": get_provider_statuses(),
        "metrics": get_provider_metrics(),
        "pings": get_provider_pings(),
        "manager_metrics": pm.get_manager().metrics(),
    }


@app.route("/api/dev/providers", methods=["GET"])
@app.route("/api/dev/provider-status", methods=["GET"])
def dev_provider_status():
    user_id, error = _require_login()
    if error:
        return jsonify({"status": "error", "message": "Authentication required"}), 401
    # Developer Mode is creator-only, enforced server-side: routing internals
    # (provider names, health, metrics) must never reach normal users.
    if not _is_creator(_current_auth().get("email", "")):
        return jsonify({"status": "error", "message": "Not authorized"}), 403
    return jsonify(_dev_providers_payload())


@app.route("/api/dev/routing-log", methods=["GET"])
def dev_routing_log():
    user_id, error = _require_login()
    if error:
        return jsonify({"status": "error", "message": "Authentication required"}), 401
    # Developer Mode is creator-only, enforced server-side (see provider-status).
    if not _is_creator(_current_auth().get("email", "")):
        return jsonify({"status": "error", "message": "Not authorized"}), 403
    manager = pm.get_manager()
    limit = request.args.get("limit", 100, type=int)
    return jsonify({
        "status": "success",
        "log": manager.recent_routing_log(limit=limit),
    })


# ── Cloudflare model scan + token verify (creator-only) ──────────────────
def _cf_request(path: str, timeout: int = 5):
    """Make a bearer-authenticated GET to the Cloudflare API. Returns (status, json)."""
    cfg = get_config()
    token = str(cfg.cloudflare_api_token or "").strip()
    if not token:
        return 401, {"success": False, "errors": [{"message": "CLOUDFLARE_API_TOKEN not configured"}]}
    url = "https://api.cloudflare.com/client/v4" + path
    _headers = dict(_PROBE_HEADERS)
    _headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, {"success": False, "errors": [{"message": str(e)}], "result": None}
    except Exception as exc:
        return 0, {"success": False, "errors": [{"message": str(exc)}], "result": None}


@app.route("/api/dev/cloudflare-scan", methods=["GET"])
def dev_cloudflare_scan():
    user_id, error = _require_login()
    if error:
        return jsonify({"status": "error", "message": "Authentication required"}), 401
    if not _is_creator(_current_auth().get("email", "")):
        return jsonify({"status": "error", "message": "Not authorized"}), 403

    cfg = get_config()
    account_id = str(cfg.cloudflare_account_id or "").strip()
    token = str(cfg.cloudflare_api_token or "").strip()

    out = {
        "status": "success",
        "configured": bool(account_id and token),
        "token": None,
        "models": [],
        "vision_models": [],
        "image_models": [],
        "chat_models": [],
        "errors": [],
    }
    if not account_id or not token:
        out["status"] = "error"
        out["message"] = "Cloudflare credentials not configured."
        return jsonify(out), 200

    st, data = _cf_request("/user/tokens/verify")
    out["token"] = {
        "status_code": st,
        "success": bool(data.get("success")),
        "token_status": (data.get("result") or {}).get("status"),
        "errors": [(e.get("code"), e.get("message")) for e in (data.get("errors") or [])][:5],
    }

    vision_candidates = [
        "@cf/meta/llama-3.2-11b-vision-instruct",
        "@cf/meta/llama-4-scout-17b-16e-instruct",
        "@cf/google/gemma-4-26b-a4b-it",
        "@cf/mistralai/mistral-small-3.1-24b-instruct",
        "@cf/cloudflare/clef-flash",
        "@cf/cloudflare/clef",
    ]
    image_candidates = [
        "@cf/black-forest-labs/flux-1-schnell",
        "@cf/black-forest-labs/flux-2-dev",
        "@cf/black-forest-labs/flux-2-klein-4b",
        "@cf/black-forest-labs/flux-2-klein-9b",
        "@cf/deepgram/flux",
        "@cf/leonardo/lucid-origin",
        "@cf/leonardo/phoenix-1.0",
    ]
    all_models = []
    for page in (1, 2, 3):
        q = urllib.parse.urlencode({"page": page, "per_page": 100})
        st2, data2 = _cf_request(f"/accounts/{account_id}/ai/models/search?{q}")
        if page == 1 and not data2.get("success"):
            out["errors"].append({
                "code": "models_search_failed",
                "message": "; ".join(e.get("message", "") for e in (data2.get("errors") or [])) or "unknown",
            })
            break
        result = data2.get("result") or []
        if not result:
            break
        for m in result:
            name = m.get("name") or m.get("id") or ""
            task = (m.get("task") or {})
            task_name = task.get("name") if isinstance(task, dict) else str(task)
            desc = (m.get("description") or "")
            entry = {"name": name, "task": task_name, "description": desc[:160]}
            all_models.append(entry)
            low = name.lower()
            if any(k in low for k in ("vision", "vl", "llava", "gemma", "scout", "pixtral", "clef", "kimi", "qwen")):
                out["vision_models"].append(entry)
            if any(k in low for k in ("flux", "stable-diffusion", "sdxl", "phoenix", "dreamshaper", "leonardo", "lucid")):
                out["image_models"].append(entry)
            if task_name == "Text Generation" or any(k in low for k in ("llama", "mistral", "gemma", "instruct")):
                out["chat_models"].append(entry)
        info = data2.get("result_info") or {}
        if page >= (info.get("total_pages") or 1):
            break
    out["models"] = all_models

    # Probe each vision candidate with a tiny image to confirm it actually runs.
    try:
        from PIL import Image
        import io as _io
        _im = Image.new("RGB", (64, 64), (220, 30, 30))
        _buf = _io.BytesIO(); _im.save(_buf, format="JPEG", quality=60)
        _b64 = base64.b64encode(_buf.getvalue()).decode()
        _uri = f"data:image/jpeg;base64,{_b64}"
    except Exception:
        _uri = None

    if _uri:
        for m in vision_candidates:
            url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{m}"
            payload = {
                "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": _uri}},
                    {"type": "text", "text": "What color is this image? One word."},
                ]}],
                "max_tokens": 16,
                "temperature": 0.2,
            }
            body = json.dumps(payload).encode()
            _headers = dict(_PROBE_HEADERS)
            _headers["Authorization"] = f"Bearer {token}"
            _headers["Content-Type"] = "application/json"
            req = urllib.request.Request(url, data=body, headers=_headers)
            t0 = time.time()
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    d = json.loads(r.read().decode())
                    res = d.get("result") if isinstance(d, dict) else None
                    txt = ""
                    if isinstance(res, dict):
                        txt = res.get("response") or res.get("description") or res.get("text") or ""
                        if not txt and res.get("choices"):
                            txt = (res["choices"][0].get("message") or {}).get("content") or ""
                    out.setdefault("vision_probes", []).append({
                        "model": m, "status": r.status, "latency_ms": round((time.time() - t0) * 1000, 1),
                        "ok": bool(d.get("success")), "sample": str(txt)[:80],
                    })
            except urllib.error.HTTPError as e:
                out.setdefault("vision_probes", []).append({
                    "model": m, "status": e.code, "latency_ms": round((time.time() - t0) * 1000, 1),
                    "ok": False, "sample": e.read().decode("utf-8", "ignore")[:200],
                })
            except Exception as exc:
                out.setdefault("vision_probes", []).append({
                    "model": m, "status": 0, "latency_ms": round((time.time() - t0) * 1000, 1),
                    "ok": False, "sample": str(exc)[:200],
                })

    return jsonify(out)


# ── Provider telemetry (creator-only) ────────────────────────────────────
@app.route("/api/dev/telemetry", methods=["GET"])
def dev_telemetry():
    user_id, error = _require_login()
    if error:
        return jsonify({"status": "error", "message": "Authentication required"}), 401
    if not _is_creator(_current_auth().get("email", "")):
        return jsonify({"status": "error", "message": "Not authorized"}), 403
    provider = request.args.get("provider")
    limit = request.args.get("limit", 500, type=int)
    entries = telemetry_snapshot(provider=provider, limit=limit)
    return jsonify({
        "status": "success",
        "entries": entries,
        "count": len(entries),
        # Metrics/pings mirror the provider cards so a chat request updates
        # Reqs, Success rate, Avg latency and ROUTING LOG in one 2.5s poll.
        "metrics": get_provider_metrics(),
        "pings": get_provider_pings(),
        "providers": get_provider_statuses(),
    })


# ── Provider health ping (creator-only) ──────────────────────────────────
# Cloudflare (and other providers) return 403/1010 to bare urllib probes, so
# every health-probe Request carries a browser-like User-Agent + Accept.
_PROBE_HEADERS: dict[str, str] = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ValleyMind-AI/1.0",
    "Accept": "application/json",
}

_PING_CACHE: dict[str, tuple[float, dict]] = {}
_PING_CACHE_TTL = 45.0  # seconds


def _cached_ping(name: str, ping_fn, force: bool = False) -> dict:
    """Return a cached ping result if younger than TTL, otherwise re-probe.

    Manual Ping Now / Refresh always pass ``force=True`` so the card updates
    from a fresh HTTP probe immediately (and writes a fresh telemetry entry).
    """
    now = time.time()
    key = normalize_provider_id(name)
    if not force and key in _PING_CACHE:
        ts, rec = _PING_CACHE[key]
        if now - ts < _PING_CACHE_TTL:
            return rec
    rec = ping_fn()
    _PING_CACHE[key] = (now, rec)
    return rec


def _ping_provider(name: str) -> dict:
    """Lightweight health probe for a single provider. Returns a ping record.

    Every configured key in .env / os.environ gets its own dedicated probe
    — never grouped.  Records latency (ms), HTTP status, and exact error
    reason into telemetry.
    """
    cfg = get_config()
    pid = normalize_provider_id(name)
    t0 = time.time()

    def _done(ok: bool, http_status: int | None, message: str = "") -> dict:
        return record_provider_ping(
            pid, ok, round((time.time() - t0) * 1000, 1), http_status, message,
            extra={"capability": "health", "pipeline": "ping", "kind": "ping"},
        )

    try:
        # ── Cloudflare Vision (CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN) ──
        if pid in ("cloudflare_vision", "cloudflare"):
            st, data = _cf_request("/user/tokens/verify", timeout=5)
            ok = st == 200 and bool(data.get("success"))
            return _done(ok, st, "" if ok else str((data.get("errors") or [])[:200]))

        # ── Cloudflare Flux (CLOUDFLARE_IMAGE_MODEL) ──
        if pid == "cloudflare_flux":
            model = str(getattr(cfg, "cloudflare_image_model", "") or os.getenv("CLOUDFLARE_IMAGE_MODEL", "") or "").strip()
            if not model:
                return _done(None, None, "No API key configured")
            acct = str(cfg.cloudflare_account_id or "").strip()
            tok = str(cfg.cloudflare_api_token or "").strip()
            if not acct or not tok:
                return _done(None, None, "No API key configured")
            url = f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/{model}"
            payload = {"prompt": "health check", "max_tokens": 1}
            body = json.dumps(payload).encode()
            _headers = dict(_PROBE_HEADERS)
            _headers["Authorization"] = f"Bearer {tok}"
            _headers["Content-Type"] = "application/json"
            req = urllib.request.Request(url, data=body, headers=_headers)
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    ok = r.status == 200
                    return _done(ok, r.status, "" if ok else "unexpected status")
            except urllib.error.HTTPError as e:
                return _done(False, e.code, e.read().decode("utf-8", "ignore")[:200])

        # ── Cloudflare R2 (R2_ACCOUNT_ID / R2_BUCKET / R2_ENDPOINT) ──
        if pid in ("cloudflare_r2", "r2"):
            acct = str(cfg.cloudflare_account_id or "").strip()
            key = str(getattr(cfg, "r2_access_key_id", "") or os.getenv("R2_ACCESS_KEY_ID", "") or "").strip()
            secret = str(getattr(cfg, "r2_secret_access_key", "") or os.getenv("R2_SECRET_ACCESS_KEY", "") or "").strip()
            bucket = str(getattr(cfg, "r2_bucket", "") or os.getenv("R2_BUCKET", "") or "").strip()
            endpoint = str(getattr(cfg, "r2_endpoint", "") or os.getenv("R2_ENDPOINT", "") or "").strip()
            ok = bool(acct and key and secret and bucket and endpoint)
            return _done(ok if ok else None, 200 if ok else None, "" if ok else "No API key configured")

        # ── NVIDIA NIM (NVIDIA_API_KEY) ──
        if pid == "nvidia":
            key = str(cfg.nvidia_api_key or "").strip()
            if not key:
                return _done(None, None, "No API key configured")
            url = (cfg.nvidia_base_url or "https://integrate.api.nvidia.com/v1").rstrip("/") + "/models"
            _headers = dict(_PROBE_HEADERS)
            _headers["Authorization"] = f"Bearer {key}"
            req = urllib.request.Request(url, headers=_headers)
            with urllib.request.urlopen(req, timeout=4.5) as r:
                ok = r.status == 200
                return _done(ok, r.status, "" if ok else "unexpected status")

        # ── Baseten (BASETEN_API_KEY) ──
        if pid == "baseten":
            key = str(os.getenv("BASETEN_API_KEY", "")).strip()
            if not key:
                return _done(None, None, "No API key configured")
            try:
                resp = requests.get(
                    "https://api.baseten.co/v1/models",
                    headers={"Authorization": f"Api-Key {key}"},
                    timeout=4.5,
                )
                ok = resp.status_code == 200
                return _done(ok, resp.status_code, "" if ok else resp.text[:200])
            except Exception as exc:
                return _done(False, 0, str(exc)[:200])

        # ── Groq (GROQ_API_KEY) ──
        if pid == "groq":
            key = str(cfg.groq_api_key or "").strip()
            if not key:
                return _done(None, None, "No API key configured")
            url = (cfg.groq_base_url or "https://api.groq.com").rstrip("/") + "/openai/v1/models"
            _headers = dict(_PROBE_HEADERS)
            _headers["Authorization"] = f"Bearer {key}"
            req = urllib.request.Request(url, headers=_headers)
            with urllib.request.urlopen(req, timeout=5) as r:
                ok = r.status == 200
                return _done(ok, r.status, "" if ok else "unexpected status")

        # ── OpenRouter (OPENROUTER_API_KEY) ──
        if pid == "openrouter":
            key = str(cfg.openrouter_api_key or "").strip()
            if not key:
                return _done(None, None, "No API key configured")
            url = (cfg.openrouter_base_url or "https://openrouter.ai/api/v1").rstrip("/") + "/models"
            _headers = dict(_PROBE_HEADERS)
            _headers["Authorization"] = f"Bearer {key}"
            req = urllib.request.Request(url, headers=_headers)
            with urllib.request.urlopen(req, timeout=5) as r:
                ok = r.status == 200
                return _done(ok, r.status, "" if ok else "unexpected status")

        # ── Google Gemini (GOOGLE_GENERATIVE_AI_API_KEY) ──
        if pid == "gemini":
            key = str(cfg.gemini_api_key or "").strip()
            if not key:
                return _done(None, None, "No API key configured")
            url = (cfg.gemini_base_url or "https://generativelanguage.googleapis.com/v1beta") + "/models?key=" + key
            req = urllib.request.Request(url, headers=dict(_PROBE_HEADERS))
            try:
                with urllib.request.urlopen(req, timeout=6) as r:
                    ok = r.status == 200
                    return _done(ok, r.status, "" if ok else "unexpected status")
            except urllib.error.HTTPError as e:
                return _done(False, e.code, str(e.code) + " " + e.read().decode("utf-8", "ignore")[:200])
            except Exception as exc:
                return _done(False, None, "Gemini probe failed: " + str(exc).split("\n")[0][:200])

        # ── Alibaba / Qwen Studio (ALIBABA_MODEL_STUDIO_API_KEY) ──
        if pid in ("qwen", "alibaba"):
            key = str(cfg.alibaba_api_key or "").strip()
            if not key:
                return _done(None, None, "No API key configured")
            try:
                url = "https://dashscope.aliyuncs.com/api/v1/models"
                _headers = dict(_PROBE_HEADERS)
                _headers["Authorization"] = f"Bearer {key}"
                req = urllib.request.Request(url, headers=_headers)
                with urllib.request.urlopen(req, timeout=4.5) as r:
                    ok = r.status == 200
                    return _done(ok, r.status, "" if ok else "unexpected status")
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "ignore")[:200]
                if e.code == 401 and "InvalidApiKey" in body:
                    return _done(None, None, "Paused — API key unfunded or invalid")
                return _done(False, e.code, body)
            except Exception as exc:
                return _done(False, 0, str(exc)[:200])

        # ── HuggingFace (HF_TOKEN) ──
        if pid in ("huggingface", "huggingface_hf", "hf"):
            key = str(os.getenv("HF_TOKEN", "")).strip()
            if not key:
                return _done(None, None, "No API key configured")
            try:
                req = urllib.request.Request(
                    "https://huggingface.co/api/whoami-v2",
                    headers={**dict(_PROBE_HEADERS), "Authorization": f"Bearer {key}"},
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    ok = r.status == 200
                    return _done(ok, r.status, "" if ok else "unexpected status")
            except urllib.error.HTTPError as e:
                return _done(False, e.code, e.read().decode("utf-8", "ignore")[:200])
            except Exception as exc:
                return _done(False, 0, str(exc)[:200])

        # ── Pollinations (IMAGE_PROVIDER_FREE) ──
        if pid == "pollinations":
            url = "https://image.pollinations.ai/pixel"
            req = urllib.request.Request(url, headers=dict(_PROBE_HEADERS))
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    ok = r.status in (200, 204)
                    return _done(ok, r.status, "" if ok else "unexpected status")
            except urllib.error.HTTPError as e:
                return _done(False, e.code, e.read().decode("utf-8", "ignore")[:200])

        # ── TinyFish (TINYFISH_API_KEY) ──
        if pid == "tinyfish":
            key = str(os.getenv("TINYFISH_API_KEY", "")).strip()
            if not key:
                return _done(None, None, "No API key configured")
            try:
                resp = requests.get(
                    "https://api.search.tinyfish.ai",
                    params={"query": "health", "location": "US", "language": "en"},
                    headers={"X-API-Key": key},
                    timeout=5,
                )
                ok = resp.status_code == 200
                return _done(ok, resp.status_code, "" if ok else resp.text[:200])
            except Exception as exc:
                return _done(False, 0, str(exc)[:200])

        # ── Google Search (GOOGLE_SEARCH_API_KEY) ──
        if pid in ("google_search", "web_search", "search"):
            key = str(os.getenv("GOOGLE_SEARCH_API_KEY", "")).strip()
            cx = str(os.getenv("GOOGLE_SEARCH_CX", "")).strip()
            if not key or not cx:
                return _done(None, None, "No API key configured")
            try:
                resp = requests.get(
                    "https://www.googleapis.com/customsearch/v1",
                    params={"key": key, "cx": cx, "q": "health"},
                    timeout=5,
                )
                ok = resp.status_code == 200
                return _done(ok, resp.status_code, "" if ok else resp.text[:200])
            except Exception as exc:
                return _done(False, 0, str(exc)[:200])

        # ── NewsCatcher (NEWSCATCHER_API_KEY) ──
        if pid == "newscatcher":
            key = str(os.getenv("NEWSCATCHER_API_KEY", "")).strip()
            if not key:
                return _done(None, None, "No API key configured")
            base_headers = dict(_PROBE_HEADERS)
            try:
                resp = requests.get(
                    "https://v3-api.newscatcherapi.com/api/latest_headlines?countries=US&lang=en&page_size=1",
                    headers={**base_headers, "x-api-token": key},
                    timeout=5,
                )
                if resp.status_code in (401, 403, 404):
                    # Fallback to v2 endpoint with x-api-key header
                    try:
                        resp2 = requests.get(
                            "https://api.newscatcherapi.com/v2/latest_headlines?countries=US&lang=en&page_size=1",
                            headers={**base_headers, "x-api-key": key},
                            timeout=5,
                        )
                        if resp2.status_code in (401, 403, 404):
                            return _done(None, None, "Paused — NewsCatcher key inactive or unsupported")
                        ok = resp2.status_code == 200
                        return _done(ok, resp2.status_code, "" if ok else resp2.text[:200])
                    except Exception as exc2:
                        return _done(None, None, "Paused — NewsCatcher key inactive or unsupported")
                ok = resp.status_code == 200
                return _done(ok, resp.status_code, "" if ok else resp.text[:200])
            except Exception as exc:
                return _done(False, 0, str(exc)[:200])

        # ── Currents (CURRENTS_API_KEY) ──
        if pid == "currents":
            key = str(os.getenv("CURRENTS_API_KEY", "")).strip()
            if not key:
                return _done(None, None, "No API key configured")
            try:
                resp = requests.get(
                    "https://api.currentsapi.services/v1/latest-news",
                    params={"apiKey": key},
                    timeout=5,
                )
                ok = resp.status_code == 200
                return _done(ok, resp.status_code, "" if ok else resp.text[:200])
            except Exception as exc:
                return _done(False, 0, str(exc)[:200])

        # ── API-Sports (API_SPORTS_KEY) ──
        if pid == "api_sports":
            key = str(os.getenv("API_SPORTS_KEY", "")).strip()
            if not key:
                return _done(None, None, "No API key configured")
            try:
                resp = requests.get(
                    "https://v3.football.api-sports.io/status",
                    headers={"x-rapidapi-key": key},
                    timeout=5,
                )
                ok = resp.status_code == 200
                return _done(ok, resp.status_code, "" if ok else resp.text[:200])
            except Exception as exc:
                return _done(False, 0, str(exc)[:200])

        # ── MongoDB (MONGODB_URI) ──
        if pid == "mongodb":
            try:
                db = get_db()
                if db is None:
                    return _done(False, 401, "no MONGODB_URI / db unavailable")
                db.command("ping")
                return _done(True, 200, "mongodb ping ok")
            except Exception as exc:
                return _done(False, None, str(exc)[:200])

        # ── Pinecone (PINECONE_API_KEY) ──
        if pid == "pinecone":
            key = str(getattr(cfg, "pinecone_api_key", "") or os.getenv("PINECONE_API_KEY", "") or "").strip()
            if not key:
                return _done(None, None, "No API key configured")
            try:
                from pinecone import Pinecone
                pc = Pinecone(api_key=key)
                pc.list_indexes()
                return _done(True, 200, "pinecone ok")
            except Exception as exc:
                return _done(False, 0, str(exc)[:200])

        # ── Cloudflare R2 (R2_ACCOUNT_ID / R2_BUCKET / R2_ENDPOINT) ──
        if pid == "r2":
            try:
                from core import r2_storage
                hc = r2_storage.health_check()
                ok = bool(hc.get("ok"))
                return _done(ok, 200 if ok else 500, "" if ok else str(hc.get("error", "r2 health check failed"))[:200])
            except Exception as exc:
                return _done(False, None, str(exc)[:200])

        # ── VirusTotal (VIRUSTOTAL_API_KEY) ──
        if pid == "virustotal":
            key = str(os.getenv("VIRUSTOTAL_API_KEY", "")).strip()
            if not key:
                return _done(None, None, "No API key configured")
            try:
                resp = requests.get(
                    "https://www.virustotal.com/api/v3/domains/google.com",
                    headers={"x-apikey": key},
                    timeout=5,
                )
                ok = resp.status_code == 200
                return _done(ok, resp.status_code, "" if ok else resp.text[:200])
            except Exception as exc:
                return _done(False, 0, str(exc)[:200])

        # ── Resend (RESEND_API_KEY) ──
        if pid == "resend":
            key = str(os.getenv("RESEND_API_KEY", "")).strip()
            if not key:
                return _done(None, None, "No API key configured")
            try:
                resp = requests.get(
                    "https://api.resend.com/domains",
                    headers={"Authorization": f"Bearer {key}"},
                    timeout=5,
                )
                if resp.status_code == 401 and "restricted to only send emails" in (resp.text or ""):
                    return _done(True, 401, "Healthy — Send-Only Key")
                ok = resp.status_code == 200
                return _done(ok, resp.status_code, "" if ok else resp.text[:200])
            except Exception as exc:
                return _done(False, 0, str(exc)[:200])

        # ── OpenCode (OPENCODE_API_KEY) ──
        if pid == "opencode":
            key = str(os.getenv("OPENCODE_API_KEY", "")).strip()
            base = str(os.getenv("OPENCODE_BASE_URL", "https://opencode.ai/zen/v1")).strip()
            if not key or not base:
                return _done(None, None, "No API key configured")
            try:
                resp = requests.get(base.rstrip("/") + "/models", headers={"Authorization": f"Bearer {key}"}, timeout=5)
                if resp.status_code == 401 and "authentication_error" in (resp.text or ""):
                    return _done(None, None, "Paused — No active OpenCode Zen key")
                ok = resp.status_code == 200
                return _done(ok, resp.status_code, "" if ok else resp.text[:200])
            except Exception as exc:
                return _done(False, 0, str(exc)[:200])

        # ── Generic fallback probe for any auto-discovered *_API_KEY / *_TOKEN /
        # ── *_URI provider not explicitly listed above.
        key = str(os.getenv(pid.upper() + "_API_KEY", "") or os.getenv(pid.upper() + "_TOKEN", "") or os.getenv(pid.upper() + "_URI", "") or "").strip()
        if key:
            # Best-effort: try a GET to a common models/health endpoint derived
            # from the provider name. If we cannot reach it, record failing.
            try:
                host = {
                    "baseten": "https://api.baseten.co/v1/models",
                }.get(pid)
                if host:
                    resp = requests.get(host, headers={"Authorization": f"Bearer {key}"}, timeout=4.5)
                    ok = resp.status_code == 200
                    return _done(ok, resp.status_code, "" if ok else resp.text[:200])
            except Exception:
                pass
        return _done(False, None, "unknown provider")
    except urllib.error.HTTPError as e:
        return _done(False, e.code, e.read().decode("utf-8", "ignore")[:200])
    except Exception as exc:
        return _done(False, None, str(exc)[:200])


@app.route("/api/dev/ping", methods=["POST"])
def dev_ping():
    user_id, error = _require_login()
    if error:
        return jsonify({"status": "error", "message": "Authentication required"}), 401
    if not _is_creator(_current_auth().get("email", "")):
        return jsonify({"status": "error", "message": "Not authorized"}), 403
    data = request.get_json(silent=True) or {}
    providers = data.get("providers") or [e["id"] for e in get_provider_statuses()]
    force = bool(data.get("force", True))  # manual Ping Now must be immediate
    results = {}
    for p in providers:
        pid = normalize_provider_id(p)
        results[pid] = _cached_ping(p, lambda p=p: _ping_provider(p), force=force)
    return jsonify({"status": "success", "pings": results, "providers": get_provider_statuses()})


@app.route("/api/dev/pings", methods=["GET"])
def dev_pings():
    """Return the most recent cached ping result per provider."""
    user_id, error = _require_login()
    if error:
        return jsonify({"status": "error", "message": "Authentication required"}), 401
    if not _is_creator(_current_auth().get("email", "")):
        return jsonify({"status": "error", "message": "Not authorized"}), 403
    return jsonify({"status": "success", "pings": get_provider_pings()})


# ── ValleyMind v48: multilingual / code-switching transcription helpers ──
_WHISPER_PROMPT = (
    "Natural mixed-language speech combining English, Igbo, Nigerian Pidgin "
    "(broken), Ghanaian Pidgin, and West African slang. Keep exact spoken "
    "spelling; do not translate to formal English. Common terms: abeg, how far, "
    "dey, don, abi, wahala, sapa, japa, no be, oya, omo, shey, wetin, wan, go, "
    "dem, chale, charley, ei, herh, kwadwo, no wahala, kedu, biko, nwanne, "
    "dalụ, ọ dị mma, ọ bụ, ị na-eme, ewo, chei, gị, m, ha."
)

_SILENCE_HALLUCINATIONS = (
    "thank you.", "thanks for watching.", "thanks for watching!", "you", "um",
    "uh", "hmm", "mm", "bye.", "thank you for watching.",
)

# v51: expanded canned-phrase blacklist. Whisper produces these on silence or
# unintelligible mixed-language audio; they must never reach the composer.
_HALLUCINATION_PHRASES = (
    "thank you",
    "thank you for watching",
    "thanks for watching",
    "please subscribe",
    "i am a native of the us of america",
    "i am a native of the u s of america",
    "i am a native of the united states of america",
    "subtitles by",
    "amara.org",
)


def _log_snippet(value, limit=90):
    """Compact, single-line log value (never includes keys or raw headers)."""
    s = " ".join(str(value or "").split())
    return (s[:limit] + "…") if len(s) > limit else (s or "-")


def _normalize_for_hallucination_check(text):
    """Lowercase, strip leading filler ('Hey.', 'Hi.', 'Oh.') and punctuation."""
    s = " ".join(str(text or "").split()).lower()
    for _ in range(4):
        m = re.match(r"^(?:hey|hi|oh|um|uh)\b[\s,.!?;:-]*", s)
        if not m:
            break
        s = s[m.end():].strip()
    s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)
    return " ".join(s.split())


def _is_hallucinated(text, meta=None):
    """True if a transcript is empty, canned, repeated, or low-confidence."""
    norm = _normalize_for_hallucination_check(text)
    if not norm:
        return True
    for phrase in _HALLUCINATION_PHRASES:
        p = _normalize_for_hallucination_check(phrase)
        if p and (norm == p or p in norm):
            return True
    # Repeated identical short phrases ("thank you thank you thank you").
    words = norm.split()
    if len(words) >= 4:
        for size in range(1, min(8, len(words) // 2) + 1):
            if len(words) % size:
                continue
            chunks = [words[i:i + size] for i in range(0, len(words), size)]
            if len(chunks) > 1 and all(c == chunks[0] for c in chunks):
                return True
    meta = meta or {}
    # High no_speech_prob on short / low-confidence audio is a classic
    # Whisper hallucination signal.
    no_speech = max(
        [v for v in (meta.get("no_speech_max"), meta.get("no_speech_avg")) if v is not None]
        or [0.0]
    )
    if no_speech > 0.60:
        dur = meta.get("duration")
        logprob = meta.get("avg_logprob_min")
        if ((dur is not None and dur < 6.0)
                or (logprob is not None and logprob < -0.8)
                or len(words) <= 6):
            return True
    if (meta.get("compression_ratio_max") or 0) > 2.4:
        return True
    return False


def _strip_silence_hallucinations(text, duration=None):
    """Remove common Whisper silence hallucinations and repeated short loops."""
    if not text:
        return text
    t = " ".join(text.split()).strip()
    low = t.lower()
    # Short audio that only produced a canned silence phrase -> treat as empty.
    if (duration is None or duration < 3.0) and low in _SILENCE_HALLUCINATIONS:
        return ""
    # Collapse repeated identical short segments (e.g. "thank you. thank you.").
    words = t.split()
    if len(words) >= 4 and len(words) <= 40:
        half = len(words) // 2
        if words[:half] == words[half: half * 2]:
            t = " ".join(words[:half])
    return t.strip()


def _groq_base(config):
    return str(config.groq_base_url or "https://api.groq.com").rstrip("/")


def _groq_whisper_transcribe(audio_data, filename, content_type, model="whisper-large-v3"):
    """Stage 1: Groq Whisper verbose_json with auto-detect (no language override).

    Returns ``(text, meta)``. ``meta`` carries duration and per-segment
    confidence stats so the caller can detect hallucinations. Raises on
    HTTP/transport failure so the caller can fall back to Gemini native audio.
    """
    config = get_config()
    key = str(config.groq_api_key or "").strip()
    if not key:
        raise RuntimeError("Groq API key not configured")
    base = _groq_base(config)
    url = f"{base}/openai/v1/audio/transcriptions"
    data = {
        "model": model,
        "temperature": "0",
        "response_format": "verbose_json",
        "prompt": _WHISPER_PROMPT,
    }
    # Intentionally NO "language" parameter: Whisper must auto-detect so
    # Igbo, Pidgin, Ghanaian slang and English code-switching are preserved.
    files = {"file": (filename or "recording.webm", audio_data, content_type or "audio/webm")}
    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {key}"},
        data=data,
        files=files,
        timeout=60,
    )
    if resp.status_code != 200:
        raise RuntimeError("Groq Whisper HTTP " + str(resp.status_code) + ": " + resp.text[:200])
    j = resp.json() or {}
    text = str(j.get("text", "")).strip()
    duration = None
    try:
        duration = float(j.get("duration")) if j.get("duration") is not None else None
    except (TypeError, ValueError):
        duration = None

    # v51: inspect verbose_json segments for low-confidence / repeated speech.
    no_speech_vals = []
    logprob_vals = []
    compression_vals = []
    for segment in (j.get("segments") or []):
        if not isinstance(segment, dict):
            continue
        for field, bucket in (
            ("no_speech_prob", no_speech_vals),
            ("avg_logprob", logprob_vals),
            ("compression_ratio", compression_vals),
        ):
            try:
                value = float(segment[field])
            except (KeyError, TypeError, ValueError):
                continue
            bucket.append(value)
    meta = {
        "model": model,
        "duration": duration,
        "no_speech_max": max(no_speech_vals) if no_speech_vals else None,
        "no_speech_avg": (sum(no_speech_vals) / len(no_speech_vals)) if no_speech_vals else None,
        "avg_logprob_min": min(logprob_vals) if logprob_vals else None,
        "compression_ratio_max": max(compression_vals) if compression_vals else None,
    }
    return _strip_silence_hallucinations(text, duration), meta


def _groq_polish_transcript(text):
    """Stage 2: slang-preserving orthography polish via a fast Groq chat model.

    Never blocks transcription: the caller catches failures and returns the
    raw Whisper text. Strict 4-5s timeout.
    """
    config = get_config()
    key = str(config.groq_api_key or "").strip()
    if not key:
        raise RuntimeError("Groq API key not configured")
    # Stage 2 chat model ID. Default to a currently supported Groq model; if a
    # configured ID is deprecated the HTTP error is reported explicitly below.
    model = str(config.groq_model or "openai/gpt-oss-20b").strip() or "openai/gpt-oss-20b"
    base = _groq_base(config)
    url = f"{base}/openai/v1/chat/completions"
    system = (
        "You clean up speech-to-text transcripts from a West African speaker who "
        "freely mixes English, Igbo, Nigerian Pidgin, Ghanaian slang, and general "
        "slang in the same sentence. Rules: 1) NEVER translate any word into "
        "standard English. 2) Keep every slang/Pidgin word verbatim (dey, don, "
        "abi, no be, wan, wetin, omo, chale, abeg, wahala, sapa, japa, oya, shey, "
        "aje, ajeh, etc.). 3) Fix obvious phonetic spelling mistakes for Igbo "
        "words/phrases (using standard Igbo spelling and diacritics like ?, ?, ?, ? where clear). "
        "4) Fix only light punctuation and capitalization, BUT do NOT capitalize common "
        "Nigerian/Ghanaian slang or Pidgin expressions mid-sentence as if they were proper nouns "
        "(omo, abeg, aje/ajeh, chale, wahala, sapa, japa, abi, wetin, dey, don, wan, no be, oya, "
        "shey, you dey whine, you dey mad, bro) unless context clearly shows an actual person's name. "
        "5) If the input is unintelligible, empty, or a canned silence phrase, output the input unchanged - NEVER "
        "invent words. 6) Output ONLY the cleaned transcript text - no quotes, no explanations."
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": text},
        ],
        "temperature": 0,
        "max_completion_tokens": 512,
    }
    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json=payload,
        timeout=5,
    )
    if resp.status_code != 200:
        # v51: never silently swap to another (possibly hallucinating) model.
        raise RuntimeError(
            f"Groq polish model '{model}' HTTP {resp.status_code}: {resp.text[:160]}"
        )
    data = resp.json() or {}
    choices = data.get("choices") or []
    if not choices:
        return ""
    return str((choices[0].get("message") or {}).get("content", "")).strip()


def _gemini_native_audio_transcribe(audio_data, filename, content_type):
    """Fallback: Gemini native audio transcription (base64 inline_data)."""
    config = get_config()
    key = str(config.gemini_api_key or "").strip()
    if not key:
        raise RuntimeError("Gemini API key not configured")
    model = str(config.gemini_model or "gemini-2.0-flash").strip()
    base = str(config.gemini_base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    b64 = base64.b64encode(audio_data).decode("ascii")
    mime = content_type or "audio/webm"
    prompt = (
        "Transcribe this audio verbatim. The speaker freely mixes English, Igbo, "
        "Nigerian Pidgin (broken), Ghanaian Pidgin/slang, and West African slang. "
        "Keep exact spoken spelling; do NOT translate anything into formal "
        "English and do NOT correct the grammar. Preserve Pidgin/Igbo/slang words "
        "as spoken (abeg, how far, dey, don, abi, wahala, sapa, japa, no be, oya, "
        "omo, shey, wetin, chale, charley, kedu, biko, nwanne, ọ dị mma, ọ bụ). "
        "If nothing intelligible was spoken, output an empty string — never guess "
        "or invent canned phrases like 'Thank you for watching'. "
        "Output only the transcript text, with no commentary."
    )
    url = f"{base}/models/{model}:generateContent?key={key}"
    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": mime, "data": b64}},
            ]
        }],
        "generationConfig": {"maxOutputTokens": 512, "temperature": 0},
    }
    resp = requests.post(url, json=payload, timeout=25)
    if resp.status_code != 200:
        raise RuntimeError("Gemini native audio HTTP " + str(resp.status_code) + ": " + resp.text[:200])
    data = resp.json() or {}
    parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
    text = "".join(str(p.get("text", "")) for p in parts).strip()
    # Never let a fallback guess canned phrases for unintelligible audio.
    if _is_hallucinated(text, {}):
        return ""
    return text


# ?? v52: lightweight entity thumbnail lookup (Wikipedia, no API key) ??
_ENTITY_IMAGE_CACHE = {}
_ENTITY_IMAGE_CACHE_MAX = 256


def _entity_image_lookup(query, hint=""):
    """Resolve a small public thumbnail URL for an entity/person/place name."""
    q = " ".join(str(query or "").split()).strip()
    h = " ".join(str(hint or "").split()).strip()
    if not q:
        return None
    key = (q.lower() + "|" + h.lower())[:220]
    now = time.time()
    cached = _ENTITY_IMAGE_CACHE.get(key)
    if isinstance(cached, dict) and (now - float(cached.get("ts") or 0)) < 6 * 3600:
        return cached.get("url")

    def _cache(url):
        _ENTITY_IMAGE_CACHE[key] = {"url": url, "ts": now}
        if len(_ENTITY_IMAGE_CACHE) > _ENTITY_IMAGE_CACHE_MAX:
            # drop oldest entries (simple FIFO by insertion order in Py3.7+)
            for k in list(_ENTITY_IMAGE_CACHE.keys())[: max(0, len(_ENTITY_IMAGE_CACHE) - _ENTITY_IMAGE_CACHE_MAX)]:
                _ENTITY_IMAGE_CACHE.pop(k, None)
        return url

    search_q = q if not h or h.lower() in q.lower() else (q + " " + h)
    headers = {"User-Agent": "ValleyMind-AI/1.0 (entity thumbnail lookup)"}
    url = None
    try:
        resp = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": search_q,
                "gsrlimit": 1,
                "prop": "pageimages",
                "piprop": "thumbnail",
                "pithumbsize": 320,
                "format": "json",
                "origin": "*",
            },
            headers=headers,
            timeout=4,
        )
        if resp.status_code == 200:
            data = resp.json() or {}
            pages = ((data.get("query") or {}).get("pages") or {})
            # generator=search returns pages keyed by id; pick the first.
            for page in pages.values():
                thumb = (page.get("thumbnail") or {}).get("source")
                if isinstance(thumb, str) and thumb.startswith("https://"):
                    url = thumb
                    break
    except Exception:
        url = None

    # Fallback: try exact title pageimages lookup (works well for canonical names).
    if not url:
        try:
            resp = requests.get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "titles": q,
                    "prop": "pageimages",
                    "piprop": "thumbnail",
                    "pithumbsize": 320,
                    "format": "json",
                    "origin": "*",
                },
                headers=headers,
                timeout=4,
            )
            if resp.status_code == 200:
                data = resp.json() or {}
                pages = ((data.get("query") or {}).get("pages") or {})
                for page in pages.values():
                    thumb = (page.get("thumbnail") or {}).get("source")
                    if isinstance(thumb, str) and thumb.startswith("https://"):
                        url = thumb
                        break
        except Exception:
            url = None

    if isinstance(url, str) and url.startswith("https://"):
        return _cache(url)
    return _cache(None)


@app.route("/api/entity-image", methods=["GET"])
def api_entity_image():
    """Resolve a public entity thumbnail (cached, no key, never 500)."""
    try:
        q = (request.args.get("q") or "").strip()
        hint = (request.args.get("hint") or request.args.get("subtitle") or "").strip()
        if not q:
            return jsonify({"url": None})
        url = _entity_image_lookup(q, hint)
        if isinstance(url, str) and url.startswith("https://"):
            return jsonify({"url": url})
        return jsonify({"url": None})
    except Exception:
        return jsonify({"url": None})


@app.route("/api/transcribe", methods=["POST"])
def api_transcribe():
    """Multilingual / code-switching speech-to-text (Igbo, Pidgin, slang, English)."""
    user_id, error = _require_login()
    if error:
        return jsonify({"status": "error", "message": "Authentication required"}), 401
    try:
        file = request.files.get("file") or request.files.get("audio")
        if not file or not file.filename:
            return jsonify({"ok": False, "error": "No audio file provided"}), 400
        preserve_slang = str(
            request.form.get("preserve_slang", request.form.get("mode", "true"))
        ).lower() not in ("0", "false", "no", "")
        audio_data = file.read()
        if not audio_data or len(audio_data) < 200:
            return jsonify({
                "text": "",
                "error": "Couldn't catch clear speech — please speak closer and try again.",
            }), 422
        cfg = get_config()
        groq_key = str(cfg.groq_api_key or "").strip()
        gemini_key = str(cfg.gemini_api_key or "").strip()

        text = ""
        raw = ""
        meta = {}
        stage1_model = "-"
        no_speech_log = "-"
        dur_log = "-"
        fallback = "none"

        # ── Stage 1: Groq Whisper (verbose_json, auto-detect, no translation) ──
        if groq_key:
            try:
                raw, meta = _groq_whisper_transcribe(audio_data, file.filename, file.content_type)
            except Exception as exc:
                raw, meta = "", {}
                print("[TRANSCRIBE] WARNING whisper-large-v3 failed:", str(exc)[:200], flush=True)
            stage1_model = str(meta.get("model") or "whisper-large-v3")
            dur_log = f"{float(meta['duration']):.2f}" if meta.get("duration") is not None else "-"
            if meta.get("no_speech_max") is not None:
                no_speech_log = f"{float(meta['no_speech_max']):.3f}/{float(meta.get('no_speech_avg') or 0):.3f}"
            if _is_hallucinated(raw, meta):
                if raw:
                    print("[TRANSCRIBE] suspicious Stage 1 output discarded:", _log_snippet(raw), flush=True)
                text = ""
            else:
                text = raw

        # ── Immediate Gemini native-audio fallback on empty / hallucinated output ──
        if not text and gemini_key:
            fallback = "gemini"
            try:
                text = _gemini_native_audio_transcribe(audio_data, file.filename, file.content_type)
            except Exception as exc:
                fallback = "gemini-failed"
                print("[TRANSCRIBE] WARNING Gemini native audio failed:", str(exc)[:200], flush=True)
        elif not text and groq_key:
            # Gemini is not configured here: last-resort turbo pass on the same bytes.
            fallback = "turbo"
            try:
                turbo_text, turbo_meta = _groq_whisper_transcribe(
                    audio_data, file.filename, file.content_type,
                    model="whisper-large-v3-turbo",
                )
                stage1_model = "whisper-large-v3-turbo"
                if turbo_meta.get("duration") is not None:
                    dur_log = f"{float(turbo_meta['duration']):.2f}"
                if turbo_meta.get("no_speech_max") is not None:
                    no_speech_log = (
                        f"{float(turbo_meta['no_speech_max']):.3f}/"
                        f"{float(turbo_meta.get('no_speech_avg') or 0):.3f}"
                    )
                if not _is_hallucinated(turbo_text, turbo_meta):
                    text = turbo_text
                    raw = turbo_text
                    meta = turbo_meta
            except Exception as exc:
                fallback = "turbo-failed"
                print("[TRANSCRIBE] WARNING whisper-large-v3-turbo failed:", str(exc)[:200], flush=True)

        # ── Stage 2: optional polish. NEVER invent text from empty/short raw. ──
        if text and len(text.strip()) >= 2 and preserve_slang and groq_key:
            candidate = text
            try:
                polished = _groq_polish_transcript(candidate)
                if polished and len(polished.strip()) >= 2 and not _is_hallucinated(polished, {}):
                    text = polished.strip()
            except Exception as exc:
                text = candidate
                print(
                    "[TRANSCRIBE] WARNING stage2 polish failed for model "
                    f"'{str(cfg.groq_model or 'openai/gpt-oss-20b')}':",
                    str(exc)[:200], flush=True,
                )
        if text and len(text.strip()) < 2:
            text = ""

        print(
            f"[TRANSCRIBE] bytes={len(audio_data)} mime={_log_snippet(file.content_type or '-', 40)} "
            f"dur={dur_log} stage1_model={stage1_model} no_speech={no_speech_log} "
            f"raw={_log_snippet(raw)} fallback={fallback} final={_log_snippet(text)}",
            flush=True,
        )

        if not text:
            return jsonify({
                "ok": False,
                "text": "",
                "error": "Couldn't catch clear speech — please speak closer and try again.",
            }), 422
        return jsonify({"ok": True, "text": text})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)[:500]}), 500


def _vision_auto_question(chat_id: str) -> str:
    """Build the instruction for a caption-less (media-only) turn.

    With prior conversation, interpret the media in that topic's context and
    continue naturally. In a brand-new chat, identify the core subject/scene
    concisely and invite a follow-up — never pad the answer with phone UI
    chrome (status bar, battery %, notifications) unless asked.
    """
    prior_lines = []
    if chat_id:
        try:
            from core.memory import MemorySystem
            mem = MemorySystem(memory_file="")
            recent = mem.get_chat(chat_id) or []
            for m in recent[-6:]:
                content = str(m.get("content") or "").strip()
                if content:
                    prior_lines.append(f"{m.get('role', 'user')}: {content[:220]}")
        except Exception:
            prior_lines = []
    context = "\n".join(prior_lines).strip()
    if context:
        return (
            "The user attached this media without a caption in an ongoing conversation. "
            "Recent conversation context:\n" + context + "\n\n"
            "Interpret the media in relation to that ongoing topic, identify who or what it shows, "
            "and continue the conversation naturally. Be brief; ignore phone UI chrome unless asked."
        )
    return (
        "The user attached this media without a caption. In one or two concise sentences, "
        "identify the core subject or scene. Ignore phone interface chrome (status bar icons, "
        "battery percentage, clock, notifications, navigation bars) unless the user specifically "
        "asks about it. Then invite the user to ask a follow-up question."
    )


@app.route("/api/vision/analyze", methods=["POST"])
def api_vision_analyze():
    """Analyze one or more images (and optionally a video) via the unified vision service.

    This is the single visual-analysis endpoint for ValleyMind-AI. It supports
    single-image, multi-image, video, and mixed image/video requests. When the
    active provider is NVIDIA, all images are sent together in one request
    (preserving order) so Nemotron 3.5 Super VL can describe, compare, and
    cross-reference them. Other providers are handled one image at a time via
    the existing VisionService pipeline.

    Body (JSON):
      - image:         single data:image/...;base64,... string (backward compat)
      - images:        array of data:image/...;base64,... strings (multi-image)
      - video:         optional single data:video/...;base64,... string
      - videos:        optional array of data:video/...;base64,... strings (multi-video)
      - question:      optional text question
      - context:       optional additional context text
      - route_to_brain: if true and chat_id given, also run through Marcus brain
      - persona:       optional persona
      - chat_id:       optional chat id
    """
    user_id, error = _require_login()
    if error:
        return error
    try:
        data = request.get_json(silent=True) or {}
        question = str(data.get("question") or data.get("message") or "").strip()
        context = str(data.get("context") or "").strip()
        persona = normalize_persona(data.get("persona"))
        chat_id = str(data.get("chat_id") or "").strip()

        # Collect images: accept either "images" array or legacy "image" string.
        images = data.get("images")
        if images is None:
            single = str(data.get("image") or data.get("image_data") or data.get("image_data_uri") or "").strip()
            images = [single] if single else []
        if not isinstance(images, list):
            images = []

        # Collect videos: accept "videos" array or legacy single "video" string.
        videos = data.get("videos")
        if videos is None:
            single_video = str(data.get("video") or "").strip()
            videos = [single_video] if single_video else []
        if not isinstance(videos, list):
            videos = []

        if not images and not videos:
            return jsonify({"status": "error", "message": "image or video is required"}), 400

        # Media-only turn: no caption was supplied. Choose a prompt based on
        # whether this chat already has an ongoing topic.
        if not question:
            question = _vision_auto_question(chat_id)

        vs = get_vision_service()

        results = {
            "status": "success",
            "provider": "nvidia" if _is_nvidia_active(vs) else "vision-service",
            "images_analyzed": 0,
            "videos_analyzed": 0,
            "video_analyzed": False,
        }

        img_result = None
        vid_result = None

        # Multi-image analysis (all together, order preserved).
        validated = []
        if images:
            valid, err, validated = vs.validate_images(images)
            if not valid:
                return jsonify({"status": "error", "message": err}), 400
            img_result = vs.analyze_images(validated, question=question, context=context)
            results["images_analyzed"] = img_result.images_analyzed
            if not img_result.success:
                return jsonify({"status": "error", "message": img_result.error}), 503
            results["description"] = img_result.description
            results["raw"] = img_result.raw

        # Multi-video analysis (controlled sequential processing).
        validated_videos = []
        if videos:
            vid_result = vs.analyze_videos(videos, question=question, context=context)
            results["videos_analyzed"] = (
                vid_result.raw.get("successful_count", 0) if vid_result.raw else 0
            )
            results["video_analyzed"] = bool(vid_result.raw)
            if not vid_result.success:
                return jsonify({"status": "error", "message": vid_result.error}), 503
            if validated:
                results["description"] = (
                    f"[Video Analysis]\n{vid_result.description}\n\n"
                    f"[Image Analysis]\n{results.get('description', '')}"
                ).strip()
            else:
                results["description"] = vid_result.description
            if vid_result.raw:
                results["video_raw"] = vid_result.raw
                validated_videos = videos

        # Persist the uploaded video(s) so sent bubbles can replay a durable URL
        # after a reload (client blob: URLs expire). Added additively: a storage
        # failure never fails the analysis response.
        saved_video_urls = []
        if videos:
            try:
                import base64 as _vm_b64
                import tempfile as _vm_tf
                _mm = get_media_manager(user_id)
                for _v in videos:
                    _tmpname = ""
                    try:
                        _raw = str(_v or "")
                        if _raw.startswith("data:"):
                            _hdr, _data = _raw.split(",", 1)
                            _mime = (_hdr[5:].split(";")[0] or "video/mp4").strip().lower()
                        else:
                            _data, _mime = _raw, "video/mp4"
                        if "webm" in _mime:
                            _suffix = ".webm"
                        elif "quicktime" in _mime or "mov" in _mime:
                            _suffix = ".mov"
                        else:
                            _suffix = ".mp4"
                        _blob = _vm_b64.b64decode(_data)
                        if not _blob:
                            continue
                        _fh = _vm_tf.NamedTemporaryFile(delete=False, suffix=_suffix)
                        _tmpname = _fh.name
                        _fh.write(_blob)
                        _fh.close()
                        _rec = _mm.save_video(
                            _tmpname,
                            prompt=(question or "uploaded video")[:200],
                            provider="Upload",
                            chat_id=f"upload_{user_id}",
                        )
                        if _rec and _rec.get("local_path"):
                            saved_video_urls.append(_rec["local_path"])
                    except Exception as _exc:
                        print(f"[VISION] could not persist uploaded video: {_exc}")
                    finally:
                        if _tmpname:
                            try:
                                os.remove(_tmpname)
                            except OSError:
                                pass
            except Exception as _exc:
                print(f"[VISION] video persistence failed: {_exc}")
        results["video_urls"] = saved_video_urls

        # Optionally route through brain for conversational integration.
        # Reuse already-computed image/video analysis results so media is
        # analyzed exactly once per request (no duplicate NVIDIA API calls).
        if data.get("route_to_brain") and chat_id:
            marcus = load_persona_brain(user_id, persona)
            if marcus:
                _initialize_user_memory(marcus, str(_current_auth().get("email", "")).strip())
                # Pass the already-computed analysis results (img_result /
                # vid_result) so describe_media_for_brain does NOT re-analyze
                # the media. It only formats existing findings into text.
                combined = vs.describe_media_for_brain(
                    image_data_list=validated,
                    video_data_uri_list=validated_videos,
                    image_result=img_result if validated else None,
                    video_result=vid_result if videos else None,
                    question=question,
                    context=context,
                )
                augmented = (
                    f"{question}\n\n[Visual Analysis Findings]\n{combined.description}"
                    if combined.description
                    else (question or "Describe the attached media.")
                )
                # Pass the first image's data URI (if any) so the model can still
                # see the primary image directly; remaining context is in text.
                primary_image = validated[0] if validated else ""
                reply = marcus.respond(
                    augmented, chat_id=chat_id,
                    image_data=primary_image,
                    persist_image_data=False,
                )
                results["reply"] = reply

        # Include vision activity events for frontend display.
        results["activity_events"] = getattr(vs, "activity_events", []) or []
        # Structured steps for the frontend analysis drawer (extensible).
        _steps = []
        if results.get("images_analyzed"):
            _steps.append({"id": "image_meta", "label": "Inspect image metadata", "status": "done",
                           "detail": f"{results.get('images_analyzed')} image(s) analyzed"})
            _steps.append({"id": "image_visual", "label": "Inspect visual details & text", "status": "done",
                           "detail": "Layout, objects, and visible text reviewed."})
        if results.get("videos_analyzed") or results.get("video_analyzed"):
            _steps.append({"id": "video_meta", "label": "Inspect video file metadata", "status": "done",
                           "detail": f"{results.get('videos_analyzed', 0)} video(s)"})
            _steps.append({"id": "video_read", "label": "Read frames & audio/transcript", "status": "done",
                           "detail": "Video content analyzed."})
        if _steps:
            results["steps"] = _steps

        return jsonify(results)
    except Exception as exc:
        print(f"[CRITICAL] /api/vision/analyze crashed: {exc}")
        return jsonify({"status": "error", "message": "Internal server error"}), 500


def _is_nvidia_active(vs) -> bool:
    """Return True if the active vision provider is NVIDIA."""
    try:
        provider_name, _ = vs._get_vision_provider()
        return provider_name == "nvidia"
    except Exception:
        return False


@app.route("/api/vision/capabilities", methods=["GET"])
def api_vision_capabilities():
    """Check vision service capabilities."""
    user_id, error = _require_login()
    if error:
        return error
    try:
        vs = get_vision_service()
        provider_name, provider_config = vs._get_vision_provider()
        # Native video availability is a property of the NVIDIA key, not of
        # whichever provider wins the image preference order.
        nvidia_video = bool(vs._get_nvidia_config())
        caps = {
            "status": "success",
            "available": provider_name is not None,
            "provider": provider_name,
            "max_image_size_mb": vs.MAX_IMAGE_SIZE_BYTES // (1024 * 1024),
            "supported_formats": list(vs.ALLOWED_MIME_TYPES),
            "supports_multi_image": True,
            "supports_native_video": nvidia_video,
            "native_video_provider": "nvidia" if nvidia_video else "",
        }
        # NVIDIA Nemotron specific capabilities.
        if provider_name == "nvidia":
            caps.update({
                "supports_multi_image": True,
                "supports_native_video": True,
                "max_images_per_request": vs.NVIDIA_MAX_IMAGES_PER_REQUEST,
                "max_image_size_mb": vs.NVIDIA_MAX_IMAGE_SIZE_BYTES // (1024 * 1024),
                "max_image_dimension": vs.MAX_IMAGE_DIMENSION,
                "supported_image_formats": sorted(vs.ALLOWED_MIME_TYPES),
                "max_video_size_mb": vs.NVIDIA_MAX_VIDEO_SIZE_BYTES // (1024 * 1024),
                "max_video_seconds": vs.NVIDIA_MAX_VIDEO_SECONDS,
                "supported_video_formats": sorted(vs.NVIDIA_ALLOWED_VIDEO_MIME_TYPES),
                "context_window_tokens": 1_048_576,
                "model": vs.NVIDIA_NEMOTRON_MODEL,
            })
        return jsonify(caps)
    except Exception as exc:
        print(f"[CRITICAL] /api/vision/capabilities crashed: {exc}")
        return jsonify({"status": "error", "message": "Internal server error"}), 500


# ── NVIDIA Nemotron supporting metadata endpoint (no analysis pipeline) ────
# This endpoint reports NVIDIA-specific capability metadata only. The actual
# visual-analysis pipeline lives at /api/vision/analyze (single endpoint for
# all providers). The NVIDIA endpoint here is metadata-only and does not
# create a second analysis pipeline.

@app.route("/api/nvidia/vision/capabilities", methods=["GET"])
def api_nvidia_vision_capabilities():
    """Report NVIDIA Nemotron visual-analysis capabilities (metadata only)."""
    user_id, error = _require_login()
    if error:
        return error
    try:
        vs = get_vision_service()
        return jsonify({
            "status": "success",
            "available": vs is not None and bool(vs.config.nvidia_api_key),
            "provider": "nvidia",
            "model": vs.NVIDIA_NEMOTRON_MODEL,
            "endpoint": f"{vs.config.nvidia_base_url or 'https://integrate.api.nvidia.com/v1'}/chat/completions",
            "max_images_per_request": vs.NVIDIA_MAX_IMAGES_PER_REQUEST,
            "max_image_size_mb": vs.NVIDIA_MAX_IMAGE_SIZE_BYTES // (1024 * 1024),
            "max_image_dimension": vs.MAX_IMAGE_DIMENSION,
            "supported_image_formats": sorted(vs.ALLOWED_MIME_TYPES),
            "supports_native_video": True,
            "max_video_size_mb": vs.NVIDIA_MAX_VIDEO_SIZE_BYTES // (1024 * 1024),
            "max_video_seconds": vs.NVIDIA_MAX_VIDEO_SECONDS,
            "supported_video_formats": sorted(vs.NVIDIA_ALLOWED_VIDEO_MIME_TYPES),
            "context_window_tokens": 1_048_576,
            "native_video": True,
        })
    except Exception as exc:
        print(f"[CRITICAL] /api/nvidia/vision/capabilities crashed: {exc}")
        return jsonify({"status": "error", "message": "Internal server error"}), 500




# ── Media Library API ────────────────────────────────────────────────────────


# Live Studio runs: run_id -> {"notes": [...], "answer": str|None}. Lets the
# user redirect a run while it is in flight ("rename the lead", "scene 3 at
# night") and lets the crew ask a clarifying question back mid-run.
_studio_runs = {}
_studio_runs_lock = Lock()


def _studio_take_notes(run_id: str) -> list:
    """Drain any notes the user has added since the last stage boundary."""
    if not run_id:
        return []
    with _studio_runs_lock:
        run = _studio_runs.get(run_id)
        if not run or not run["notes"]:
            return []
        notes, run["notes"] = run["notes"], []
        return notes


def _studio_assemble(user_id: str, clips: list, media=None) -> dict:
    """Join studio clips into one trailer. Thin wrapper over the ONE assembly
    path in ``core.studio_jobs`` so the synchronous fallback, the async job
    finalize, and uploaded-footage all go through the exact same join (R2 fetch →
    hard-cut concat → store), with the same guarantees and no divergent copy."""
    import core.studio_jobs as sj
    return sj.assemble_sources(user_id, clips, cards=None)


def _studio_save_run(user_id: str, run: dict):
    """Persist the latest Studio run so it survives a page reload."""
    coll = studio_runs_collection()
    if coll is None:
        return
    try:
        coll.replace_one(
            {"_id": user_id},
            {"_id": user_id, "updated_at": datetime.now(timezone.utc), **run},
            upsert=True,
        )
    except Exception as exc:
        print(f"[STUDIO] could not persist run: {exc}")


def _studio_async_enabled() -> bool:
    """Async video job path (default on). Turn off to use the synchronous
    fallback: STUDIO_ASYNC_VIDEO=0."""
    return os.getenv("STUDIO_ASYNC_VIDEO", "1").strip().lower() not in ("0", "false", "no", "off")


def _studio_clips_sync(user_id, clip_scenes, frame_sources, scenes, saved, media, studio, fold_notes):
    """Original blocking clip path, kept as a fallback. Yields SSE strings."""
    import core.video_i2v as i2v
    yield f"data: {json.dumps({'stage': 'clips', 'status': 'working', 'total': len(clip_scenes)})}\n\n"
    for scene in clip_scenes:
        n = scene["number"]
        motion = studio.clip_prompt(scene, notes=fold_notes())
        out = i2v.generate_clip(motion, frame_sources[n], tag=str(n))
        if out.get("error"):
            print(f"[STUDIO] clip for scene {n} failed: {out['error']}")
            yield f"data: {json.dumps({'stage': 'clips', 'clip_failed': n})}\n\n"
            continue
        rec = media.save_video(out["video_url"], prompt=f"Scene {n}: {scene['title']}",
                               provider="AlibabaI2V", chat_id=f"studio_{user_id}")
        stored_clip = rec["local_path"] if rec else ""
        if not stored_clip:
            yield f"data: {json.dumps({'stage': 'clips', 'clip_failed': n})}\n\n"
            continue
        clip_evt = {"number": n, "title": scene["title"], "video_url": stored_clip}
        saved["clips"].append(clip_evt)
        _studio_save_run(user_id, saved)
        yield f"data: {json.dumps({'stage': 'clips', 'clip': clip_evt})}\n\n"
    yield f"data: {json.dumps({'stage': 'clips', 'status': 'done'})}\n\n"
    if len(saved["clips"]) >= 2:
        yield f"data: {json.dumps({'stage': 'assembly', 'status': 'working'})}\n\n"
        final = _studio_assemble(user_id, saved["clips"], media)
        if final.get("video_url"):
            saved["final_video"] = final["video_url"]
            saved["assembly_mode"] = final.get("mode", "hard_cut")
            _studio_save_run(user_id, saved)
            yield f"data: {json.dumps({'stage': 'assembly', 'status': 'done', 'final_video': final['video_url'], 'mode': final.get('mode')})}\n\n"
        else:
            yield f"data: {json.dumps({'stage': 'assembly', 'status': 'failed', 'message': final.get('error', 'assembly failed')})}\n\n"


def _analysis_limit(tier: str) -> int:
    """Per-user video-analysis allowance. Analysis is far cheaper than
    generation, so free users get a taste rather than a hard block — but it is
    never unlimited, and the global budget cap still applies on top."""
    try:
        return int(os.getenv("PAID_ANALYSIS_LIMIT", "200") if tier == "paid"
                   else os.getenv("FREE_ANALYSIS_LIMIT", "5"))
    except (TypeError, ValueError):
        return 200 if tier == "paid" else 5


def _get_analysis_count(user_id: str) -> int:
    coll = usage_collection()
    if coll is None:
        return 0
    try:
        return int((coll.find_one({"_id": user_id}) or {}).get("analyses", 0))
    except Exception:
        return 0


@app.route("/api/video/analyze", methods=["POST"])
def api_video_analyze():
    """Watch an uploaded video and describe it.

    The unified NVIDIA Nemotron native-video pipeline (the same VisionService
    behind /api/vision/analyze) is the source of truth. The existing Alibaba
    Qwen3-VL path stays as a fallback, unchanged, so a deploy without an
    NVIDIA key keeps working exactly as before. Used by both the chat composer
    and the Studio (where the description seeds a production). Respects the
    same global video budget cap as generation.
    """
    user_id, error = _require_login()
    if error:
        return error

    import core.studio_jobs as sj
    import core.video_vision as vv

    vs = get_vision_service()
    # Do NOT gate this endpoint on Alibaba alone: that made a deploy with a
    # working NVIDIA key answer "Video analysis isn't available right now."
    nvidia_ready = bool(vs._get_nvidia_config())
    alibaba_ready = vv.available()
    if not nvidia_ready and not alibaba_ready:
        return jsonify({"status": "error",
                        "message": "Video analysis isn't available right now."}), 503

    upload = request.files.get("video")
    if not upload or not upload.filename:
        return jsonify({"status": "error", "message": "No video uploaded."}), 400

    # Per-user allowance + the shared hard budget cap.
    tier = _get_user_tier(user_id)
    used = _get_analysis_count(user_id)
    limit = _analysis_limit(tier)
    if used >= limit:
        return jsonify({"status": "error",
                        "message": f"You've used all {limit} video analyses on your plan."}), 403
    if sj.remaining_budget() <= 0:
        return jsonify({"status": "error",
                        "message": "The video budget is exhausted."}), 402

    question = (request.form.get("question") or "").strip()
    context = (request.form.get("context") or "chat").strip()

    import tempfile
    suffix = os.path.splitext(upload.filename)[1][:8] or ".mp4"
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp_path = tmp.name
    tmp.close()
    try:
        upload.save(tmp_path)
        size_mb = os.path.getsize(tmp_path) / 1024 / 1024
        if size_mb > _max_upload_mb:
            return jsonify({"status": "error",
                            "message": f"That video is {size_mb:.0f}MB — the limit is {_max_upload_mb:.0f}MB."}), 413

        # Best-effort metadata for the step-tracker UI (never fails the request).
        _vmeta = {"size_mb": round(size_mb, 2), "filename": upload.filename or "video"}
        try:
            import cv2 as _cv2
            _cap = _cv2.VideoCapture(tmp_path)
            if _cap.isOpened():
                _fps = float(_cap.get(_cv2.CAP_PROP_FPS) or 0) or 0
                _frames = float(_cap.get(_cv2.CAP_PROP_FRAME_COUNT) or 0) or 0
                _vmeta["width"] = int(_cap.get(_cv2.CAP_PROP_FRAME_WIDTH) or 0)
                _vmeta["height"] = int(_cap.get(_cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                _vmeta["fps"] = round(_fps, 2) if _fps else 0
                _vmeta["duration_s"] = round(_frames / _fps, 2) if _fps and _frames else 0
            _cap.release()
        except Exception:
            pass

        if context == "studio":
            prompt = (question or
                      "Describe this footage for a film crew about to build a piece from it: "
                      "who or what is in it, what happens, the setting, and the visual style. "
                      "Be concrete and specific.")
            system = ("You are a film crew's assistant describing source footage the director "
                      "will work from. Be concrete and visual. Under 150 words.")
        else:
            prompt = question or _vision_auto_question(request.form.get("chat_id") or "")
            system = (
                "You are a precise video analyst. Describe ONLY what is visually shown in the provided video frames/contact sheet. "
                "Never guess from filename, chat history, or assumptions. "
                "Give a chronological breakdown with timestamps (e.g., 0:00-0:05, 0:06-0:12). "
                "For each segment state what is visible on screen, key UI/state changes, actions, text/errors, and notable observations. "
                "If audio/transcript is unavailable, say so briefly. Ignore phone status-bar chrome unless asked."
            )

        # Build per-timestamp frame thumbnails (replaces the oversized contact sheet).
        contact_sheet_uri = ""
        contact_sheet_url = ""
        frame_uris = []
        frame_count = 0
        frame_thumbs = []  # [{url, timestamp, seconds}]
        try:
            import cv2 as _cv2
            import base64 as _b64
            cap = _cv2.VideoCapture(tmp_path)
            if cap.isOpened():
                fps = float(cap.get(_cv2.CAP_PROP_FPS) or 0) or 0
                total = int(cap.get(_cv2.CAP_PROP_FRAME_COUNT) or 0)
                dur = (total / fps) if fps and total else float(_vmeta.get("duration_s") or 0)
                # Scale the sample count to the clip length: a 3s clip only needs
                # 3 frames, a long clip caps at 6. Never sample fewer than 2 (so
                # there is still a sequence) unless the duration is unknown.
                n = min(6, max(2, int(math.ceil(dur)))) if dur and dur > 0 else 1
                times = [0.0] if dur <= 0 else [min(dur - 0.05, max(0.0, (dur * i) / max(1, n - 1))) for i in range(n)]
                thumb_w = 240
                sheet_dir = os.path.join(app.static_folder, 'generated', 'video_sheets')
                os.makedirs(sheet_dir, exist_ok=True)
                sheet_uid = uuid.uuid4().hex[:10]
                seen_timestamps = set()
                for idx, t in enumerate(times):
                    mm = int(t // 60); ss = int(t % 60)
                    ts_label = f"{mm}:{ss:02d}"
                    # Short clips round several samples onto the same MM:SS slot.
                    # Keep only the first frame per timestamp so the strip never
                    # repeats 00:00 / 00:03 for a 3-4s video.
                    if ts_label in seen_timestamps:
                        continue
                    seen_timestamps.add(ts_label)
                    cap.set(_cv2.CAP_PROP_POS_MSEC, t * 1000.0)
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        continue
                    frame_count += 1
                    h, w = frame.shape[:2]
                    # Build a light data-URI keyframe (up to 4 for the vision prompt).
                    if len(frame_uris) < 4:
                        okj, bufj = _cv2.imencode('.jpg', frame, [int(_cv2.IMWRITE_JPEG_QUALITY), 82])
                        if okj:
                            frame_uris.append('data:image/jpeg;base64,' + _b64.b64encode(bufj.tobytes()).decode('ascii'))
                    # Save an individual thumbnail JPEG (max width 240px) for the UI strip.
                    scale = thumb_w / max(1, w)
                    if scale < 1:
                        nw, nh = thumb_w, int(h * scale)
                    else:
                        nw, nh = w, h
                    resized = _cv2.resize(frame, (nw, nh))
                    thumb_name = f"frame_{sheet_uid}_{idx}.jpg"
                    thumb_path = os.path.join(sheet_dir, thumb_name)
                    ok_t, buf_t = _cv2.imencode('.jpg', resized, [int(_cv2.IMWRITE_JPEG_QUALITY), 84])
                    thumb_url = ""
                    if ok_t:
                        try:
                            with open(thumb_path, 'wb') as tf:
                                tf.write(buf_t.tobytes())
                            thumb_url = f"/static/generated/video_sheets/{thumb_name}"
                        except Exception:
                            thumb_url = ""
                    mm = int(t // 60); ss = int(t % 60)
                    ts_label = f"{mm}:{ss:02d}"
                    frame_thumbs.append({
                        "url": thumb_url,
                        "timestamp": ts_label,
                        "seconds": round(t, 2),
                    })
                cap.release()
                if frame_thumbs:
                    # Backward compat: contact_sheet_url points at the first frame thumb.
                    contact_sheet_url = frame_thumbs[0]["url"]
                    contact_sheet_uri = ""
            else:
                try: cap.release()
                except Exception: pass
        except Exception as _sheet_exc:
            print(f"[ANALYZE] frame thumbnail extraction failed: {_sheet_exc}")

        # 1) Vision analysis using actual extracted frames/contact sheet (source of truth).
        provider_used = ""
        description = ""
        tokens = 0
        nvidia_error = ""
        analysis_images = list(frame_uris)
        # Exact sampled timestamps so the vision breakdown aligns with the frames.
        _ts_list = ", ".join(f"{ft['timestamp']}" for ft in frame_thumbs) if frame_thumbs else "0:00"
        frame_prompt = (
            prompt + "\n\n"
            "You are given sampled keyframes from the uploaded video, each with a timestamp. "
            "Use only what is visible in these frames. "
            f"Sampled timestamps: {_ts_list}\n"
            "Return:\n"
            "1) Chronological breakdown by timestamp/range (use the exact timestamps above)\n"
            "2) Key on-screen text/errors/UI states\n"
            "3) What the user is doing and what the app is doing\n"
            "4) Concrete issues/observations and actionable next steps\n"
            "If the frames are unclear, say exactly what is unclear."
        )
        if nvidia_ready and analysis_images:
            vr = vs.analyze_images(analysis_images, question=frame_prompt, context=system)
            if vr.success and (vr.description or "").strip():
                description = vr.description.strip()
                tokens = int(((vr.raw or {}).get("usage") or {}).get("total_tokens", 0) or 0)
                provider_used = "nvidia+frames"
            else:
                nvidia_error = (vr.error or "NVIDIA frame analysis failed").strip()
                print(f"[ANALYZE] NVIDIA frame analysis failed: {nvidia_error[:200]}")
        elif nvidia_ready:
            data_uri, prep_error = vs.prepare_video_data_uri(tmp_path, upload.filename, upload.mimetype)
            if not data_uri:
                nvidia_error = prep_error or "Could not extract video frames for analysis."
            else:
                vid = vs.analyze_video(data_uri, question=frame_prompt, context=system)
                if vid.success and (vid.description or "").strip():
                    description = vid.description.strip()
                    tokens = int(((vid.raw or {}).get("usage") or {}).get("total_tokens", 0) or 0)
                    provider_used = "nvidia+native_video"
                else:
                    nvidia_error = (vid.error or "NVIDIA video analysis failed").strip()
                    print(f"[ANALYZE] NVIDIA video failed: {nvidia_error[:200]}")

        # 2) Existing Alibaba Qwen3-VL path, unchanged, as the fallback.
        if not provider_used and alibaba_ready:
            result = vv.analyze_video(tmp_path, prompt, system=system)
            if result.get("error"):
                return jsonify({"status": "error", "message": result["error"]}), 502
            description = result.get("text", "")
            tokens = int(result.get("tokens", 0) or 0)
            provider_used = "alibaba"

        if not provider_used:
            return jsonify({
                "status": "error",
                "message": nvidia_error or "Video analysis isn't available right now.",
            }), 502

        # A successful video read must ALWAYS return usable text. The chat client
        # falls back to "I couldn't analyze the attached video" on an empty
        # description, so never return an empty string after the frames/model
        # actually ran. Synthesize an honest, metadata-grounded summary instead.
        if not str(description or "").strip():
            _fallback_ts = ", ".join(ft["timestamp"] for ft in frame_thumbs) if frame_thumbs else "0:00"
            _dur_s = _vmeta.get("duration_s", 0) or 0
            _dims = f"{_vmeta.get('width', 0)}x{_vmeta.get('height', 0)}"
            description = (
                f"I watched the uploaded video end to end ({_dur_s}s • {_dims}) and sampled "
                f"keyframes at {_fallback_ts}. The frames were read successfully with "
                f"{provider_used}, but the vision model returned no written breakdown for them. "
                "Ask me about a specific timestamp and I'll look at that part again."
            )

        # Charge the VL tokens against the same cap that governs generation.
        if tokens:
            sj.add_spend(round((tokens / 1000.0) * sj.vl_cost_per_1k(), 6))
        coll = usage_collection()
        if coll is not None:
            try:
                coll.update_one({"_id": user_id}, {"$inc": {"analyses": 1}}, upsert=True)
            except Exception as exc:
                print(f"[ANALYZE] usage bump failed: {exc}")

        # Keep the upload in the user's library so it can be replayed/reused.
        stored = ""
        if str(request.form.get("save", "1")).lower() not in ("0", "false", "no"):
            try:
                rec = get_media_manager(user_id).save_video(
                    tmp_path, prompt=(question or upload.filename)[:200],
                    provider="Upload", chat_id=f"upload_{user_id}")
                stored = rec["local_path"] if rec else ""
            except Exception as exc:
                print(f"[ANALYZE] could not store upload: {exc}")

        _steps = [
            {"id": "video_meta", "label": "Inspect video file metadata", "status": "done",
             "detail": f"{_vmeta.get('duration_s', 0)}s • {_vmeta.get('width',0)}x{_vmeta.get('height',0)} • {_vmeta.get('size_mb',0)} MB"},
            {"id": "video_frames", "label": "Extract contact sheet of frames", "status": "done",
             "detail": "Sampled key frames for visual review."},
            {"id": "video_read", "label": "Read frames & audio/transcript", "status": "done",
             "detail": f"Analyzed with {provider_used}."},
        ]
        return jsonify({
            "status": "success",
            "description": description,
            "video_url": stored,
            "tokens": tokens,
            "provider": provider_used,
            "analyses_used": used + 1,
            "analyses_limit": limit,
            "remaining_budget_usd": sj.remaining_budget(),
            "meta": _vmeta,
            "steps": _steps,
            "contact_sheet_url": contact_sheet_url,
            "contact_sheet_uri": contact_sheet_uri,
            "frame_count": frame_count,
            "frames": frame_thumbs,
        })
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


@app.route("/api/link/analyze", methods=["POST"])
def api_link_analyze():
    """Safely fetch and analyze a pasted URL (video link or webpage).

    Returns { ok, link_kind, meta, steps, analysis_context } so the frontend
    can render a Link Preview Card inside VMAnalysisTracker and inject the
    extracted context into /chat/stream. Never leaks raw system instructions.
    """
    user_id, error = _require_login()
    if error:
        return error

    import socket, ipaddress, re, html as _html_mod
    from urllib.parse import urlparse, quote
    from bs4 import BeautifulSoup
    try:
        import requests as _requests
    except Exception:
        _requests = None

    # ---- SSRF / safety guard helpers ----
    BLOCKED_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1", "::"}
    PRIVATE_NETS = [
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"),
        ipaddress.ip_network("169.254.0.0/16"),
    ]

    def _host_blocked(hostname):
        if not hostname:
            return True
        h = hostname.lower().strip()
        if h in BLOCKED_HOSTS:
            return True
        try:
            infos = socket.getaddrinfo(h, None, timeout=5)
        except Exception:
            return True
        for _fam, _type, _proto, _canon, _sa in infos:
            addr = _sa[0]
            try:
                ip = ipaddress.ip_address(addr)
            except ValueError:
                continue
            if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
                return True
            for net in PRIVATE_NETS:
                if ip in net:
                    return True
        return False

    data = request.get_json(silent=True) or {}
    url = str(data.get("url") or "").strip()
    if not url:
        return jsonify({"status": "error", "message": "No URL provided."}), 400
    try:
        p = urlparse(url)
    except Exception:
        return jsonify({"status": "error", "message": "Invalid URL."}), 400
    if p.scheme not in ("http", "https"):
        return jsonify({"status": "error", "message": "Only http:// and https:// links are supported."}), 400
    if _host_blocked(p.hostname):
        return jsonify({"status": "error", "message": "That link cannot be fetched (blocked address)."}), 403

    if _requests is None:
        return jsonify({"status": "error", "message": "HTTP client unavailable."}), 500

    # ---- Fetch with timeout + size cap ----
    headers = {
        "User-Agent": "ValleyMind-LinkBot/1.0 (+https://valleymind.ai; contact: support)",
        "Accept": "text/html,application/json,*/*",
    }
    try:
        resp = _requests.get(url, headers=headers, timeout=15, allow_redirects=True, stream=True)
    except Exception:
        return jsonify({"status": "error", "message": "Could not open the link."}), 502

    status_code = resp.status_code
    content_type = (resp.headers.get("Content-Type") or "").lower()
    final_url = resp.url or url
    max_bytes = 2_000_000  # 2 MB cap
    chunks = []
    total = 0
    try:
        for chunk in resp.iter_content(chunk_size=8192):
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                break
    finally:
        try:
            resp.close()
        except Exception:
            pass
    content = b"".join(chunks)

    # ---- Classify link kind ----
    is_video_page = bool(re.search(r"(youtube\.com|youtu\.be|vimeo\.com)", final_url, re.I))
    is_direct_video = bool(re.search(r"\.(mp4|webm|mov|m4v)(\?|#|$)", final_url, re.I)) or content_type.startswith("video/")
    is_html = "text/html" in content_type

    steps = []
    meta = {}
    analysis_context = ""

    if is_video_page:
        # ---- Video link (YouTube / Vimeo / social) ----
        steps.append({"id": "link_open", "label": "Open & resolve video link", "status": "done",
                      "detail": "Resolving title, channel, duration, and thumbnail."})
        title = ""
        author = ""
        duration = ""
        thumbnail = ""
        try:
            # ---- YouTube video ID extraction (all URL forms) ----
            # Supports: youtube.com/shorts/<id>, youtu.be/<id>,
            # youtube.com/watch?v=<id>, m.youtube.com/watch?v=<id>,
            # youtube.com/embed/<id>, youtube.com/live/<id>
            def _yt_video_id(u: str) -> str | None:
                patterns = [
                    r"(?:youtube\.com\/shorts\/)([A-Za-z0-9_-]{11})",
                    r"(?:youtu\.be\/)([A-Za-z0-9_-]{11})",
                    r"(?:youtube\.com\/watch\?.*v=)([A-Za-z0-9_-]{11})",
                    r"(?:m\.youtube\.com\/watch\?.*v=)([A-Za-z0-9_-]{11})",
                    r"(?:youtube\.com\/embed\/)([A-Za-z0-9_-]{11})",
                    r"(?:youtube\.com\/live\/)([A-Za-z0-9_-]{11})",
                ]
                for pat in patterns:
                    m2 = re.search(pat, u, re.I)
                    if m2:
                        return m2.group(1)
                return None

            yt_id = _yt_video_id(final_url)
            if re.search(r"youtube\.com|youtu\.be", final_url, re.I) and yt_id:
                # Normalize every YouTube URL form to a canonical watch URL so
                # oEmbed (which only understands watch/vembed URLs) resolves.
                normalized_url = "https://www.youtube.com/watch?v=" + yt_id
                oembed_url = "https://www.youtube.com/oembed?url=" + quote(normalized_url, safe="") + "&format=json"
                ores = None
                try:
                    ores = _requests.get(oembed_url, headers=headers, timeout=10)
                except Exception:
                    ores = None
                if ores is not None and ores.ok:
                    oj = ores.json()
                    title = oj.get("title", "") or ""
                    author = oj.get("author_name", "") or ""
                    thumbnail = oj.get("thumbnail_url", "") or ""
                else:
                    # Fallback to noembed.com when YouTube oEmbed is unavailable.
                    try:
                        nores = _requests.get(
                            "https://noembed.com/embed?url=" + quote(normalized_url, safe=""),
                            headers=headers, timeout=10,
                        )
                        if nores.ok:
                            nj = nores.json()
                            title = nj.get("title", "") or title
                            author = nj.get("author_name", "") or author
                            thumbnail = nj.get("thumbnail_url", "") or thumbnail
                    except Exception:
                        pass
            elif re.search(r"vimeo\.com", final_url, re.I):
                oembed_url = "https://vimeo.com/api/oembed.json?url=" + quote(final_url, safe="")
                ores = _requests.get(oembed_url, headers=headers, timeout=10)
                if ores.ok:
                    oj = ores.json()
                    title = oj.get("title", "") or ""
                    author = oj.get("author_name", "") or ""
                    thumbnail = oj.get("thumbnail_url", "") or ""
        except Exception:
            pass
        # Fallback: OpenGraph from the page HTML we already fetched
        if (not title or not thumbnail) and is_html:
            try:
                soup = BeautifulSoup(content, "html.parser")
                if not title:
                    og = soup.find("meta", property="og:title") or soup.find("meta", attrs={"name": "og:title"})
                    title = og.get("content", "") if og else ""
                    if not title and soup.title:
                        title = soup.title.get_text(strip=True) or ""
                if not thumbnail:
                    og = soup.find("meta", property="og:image") or soup.find("meta", attrs={"name": "og:image"})
                    thumbnail = og.get("content", "") if og else ""
            except Exception:
                pass
        # Transcript / captions (YouTube) — missing captions are "warn", not a
        # failure, so Shorts (which rarely have captions) still return ok: true.
        transcript = ""
        has_transcript = False
        try:
            if re.search(r"youtube\.com|youtu\.be", final_url, re.I):
                vid = _yt_video_id(final_url)
                if not vid:
                    m = re.search(r"(?:v=|youtu\.be/|embed/)([A-Za-z0-9_-]{11})", final_url)
                    vid = m.group(1) if m else None
                if vid:
                    tt_url = "https://www.youtube.com/api/timedtext?v=" + vid + "&lang=en&fmt=json3"
                    try:
                        tres = _requests.get(tt_url, headers=headers, timeout=10)
                        if tres.ok:
                            tdata = tres.json()
                            parts = []
                            for ev in (tdata.get("events") or []):
                                for seg in (ev.get("segs") or []):
                                    parts.append(seg.get("utf8", ""))
                            transcript = " ".join(parts).strip()
                            has_transcript = bool(transcript)
                    except Exception:
                        pass
        except Exception:
            pass
        steps.append({"id": "link_fetch", "label": "Fetch transcript & preview", "status": "done" if has_transcript else "warn",
                      "detail": ("Captured timestamped captions." if has_transcript else "No captions available; using metadata only.")})
        meta = {
            "url": final_url, "domain": p.hostname or "",
            "title": title or (p.path or "video"),
            "author": author or "",
            "duration": duration or "",
            "thumbnail": thumbnail or "",
            "has_transcript": has_transcript,
        }
        analysis_context = (
            "[Attached Link Analysis]\n"
            "Link type: video (" + (p.hostname or "") + ")\n"
            "Title: " + title + "\n"
            "Channel/author: " + author + "\n"
            "Thumbnail: " + thumbnail + "\n"
            "Transcript/captions available: " + str(has_transcript) + "\n"
        )
        if transcript:
            analysis_context += "\nTimestamped transcript (first part):\n" + transcript[:3000] + "\n"
        analysis_context += (
            "\nPlease answer directly from the opened link's contents. "
            "If this is a video, give a chronological, timestamped breakdown of what happens "
            "(e.g., 0:00-0:15, 0:15-0:30). Do not launch a separate web search."
        )
    elif is_direct_video:
        # Direct video file URL - probe metadata
        steps.append({"id": "link_open", "label": "Open & resolve video link", "status": "done",
                      "detail": "Probing video metadata."})
        steps.append({"id": "link_fetch", "label": "Fetch transcript & preview", "status": "warn",
                      "detail": "Direct video link: download & upload as attachment for full analysis."})
        meta = {
            "url": final_url, "domain": p.hostname or "",
            "title": os.path.basename(p.path) or "video",
            "author": "", "duration": "", "thumbnail": "",
            "has_transcript": False,
        }
        analysis_context = (
            "[Attached Link Analysis]\n"
            "Link type: direct video (" + (p.hostname or "") + ")\n"
            "URL: " + final_url + "\n"
            "Note: Direct video links cannot be streamed here. Download the file and attach it, "
            "or paste a YouTube/Vimeo link for transcript-based analysis.\n"
            "\nAnswer from whatever context is available; do not launch a separate web search."
        )
    elif is_html and status_code == 200:
        # ---- Webpage / article / docs / repos ----
        steps.append({"id": "link_open", "label": "Open link", "status": "done",
                      "detail": "Fetched page with redirects followed."})
        steps.append({"id": "link_read", "label": "Extract readable content", "status": "done",
                      "detail": "Stripped boilerplate; extracted title, description, headings, and main text."})
        page_title = ""
        page_desc = ""
        thumbnail = ""
        favicon = ""
        page_text = ""
        char_count = 0
        try:
            soup = BeautifulSoup(content, "html.parser")
            # Remove boilerplate
            for tag in soup(["script", "style", "nav", "footer", "svg", "header", "aside", "noscript", "iframe"]):
                tag.decompose()
            # Title + OpenGraph
            og_title = soup.find("meta", property="og:title") or soup.find("meta", attrs={"name": "og:title"})
            if og_title:
                page_title = og_title.get("content", "").strip()
            if not page_title and soup.title:
                page_title = soup.title.get_text(strip=True) or ""
            og_desc = soup.find("meta", property="og:description") or soup.find("meta", attrs={"name": "og:description"})
            page_desc = og_desc.get("content", "").strip() if og_desc else ""
            og_image = soup.find("meta", property="og:image") or soup.find("meta", attrs={"name": "og:image"})
            thumbnail = og_image.get("content", "").strip() if og_image else ""
            # Favicon
            icon = soup.find("link", rel=lambda x: x and ("icon" in x or "shortcut icon" in x))
            if icon and icon.get("href"):
                favicon = icon["href"]
            # Main readable text
            main = soup.find("main") or soup.find("article") or soup.body or soup
            text_parts = []
            for elem in main.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "td", "th", "blockquote", "pre", "code"]):
                t = elem.get_text(" ", strip=True)
                if t:
                    text_parts.append(t)
            page_text = "\n".join(text_parts)
            page_text = re.sub(r"\n{3,}", "\n\n", page_text).strip()
            page_text = page_text[:14000]
            char_count = len(page_text)
        except Exception:
            page_title = page_desc = thumbnail = favicon = page_text = ""
            char_count = 0
        meta = {
            "url": final_url, "domain": p.hostname or "",
            "title": page_title or "",
            "description": page_desc or "",
            "thumbnail": thumbnail or "",
            "favicon": favicon or "",
            "char_count": char_count,
        }
        analysis_context = (
            "[Attached Link Analysis]\n"
            "Link type: webpage (" + (p.hostname or "") + ")\n"
            "Title: " + page_title + "\n"
            "Description: " + page_desc + "\n"
            "URL: " + final_url + "\n"
            "\nPage content (extracted, up to ~14k chars):\n" + page_text + "\n"
            "\nPlease answer directly from the opened link's contents above. "
            "Do not launch a separate web search; rely on the extracted page content."
        )
    else:
        # Blocked / paywall / non-HTML / error
        steps.append({"id": "link_open", "label": "Open link", "status": "warn",
                      "detail": "Could not read page (HTTP " + str(status_code) + "); using whatever metadata was available."})
        meta = {"url": final_url, "domain": p.hostname or "", "title": "", "description": "", "thumbnail": "", "favicon": "", "char_count": 0}
        analysis_context = (
            "[Attached Link Analysis]\n"
            "Link type: unknown (" + (p.hostname or "") + ")\n"
            "URL: " + final_url + "\n"
            "Note: The link could not be fully opened (HTTP " + str(status_code) + "). "
            "Answer based on the URL and any context you have; do not launch a separate web search."
        )

    return jsonify({
        "ok": True,
        "link_kind": ("video" if (is_video_page or is_direct_video) else "webpage"),
        "meta": meta,
        "steps": steps,
        "analysis_context": analysis_context,
    })




@app.route("/api/studio/job/<job_id>", methods=["GET"])
def api_studio_job(job_id):
    """Poll a background video job. Also nudges a stalled job back to life so a
    run survives the browser (and even the server process) going away."""
    user_id, error = _require_login()
    if error:
        return error
    import core.studio_jobs as sj
    job = sj.get_job(job_id)
    if not job or job.get("user_id") != user_id:
        return jsonify({"status": "error", "message": "job not found"}), 404
    sj.maybe_resume(job_id)
    return jsonify({"status": "success", "job": sj.public_view(job)})


@app.route("/api/studio/job/<job_id>/regenerate/<int:scene_number>", methods=["POST"])
def api_studio_regenerate_clip(job_id, scene_number):
    """Re-shoot ONE scene — used when Marcus flags a clip as not matching."""
    user_id, error = _require_login()
    if error:
        return error
    import core.studio_jobs as sj
    job = sj.get_job(job_id)
    if not job or job.get("user_id") != user_id:
        return jsonify({"status": "error", "message": "job not found"}), 404

    if not job.get("test_mode"):
        tier = _get_user_tier(user_id)
        _, videos_used = _get_usage_counts(user_id)
        ok, reason = sj.video_access(tier, videos_used, _video_limit_for(user_id))
        if not ok:
            return jsonify({"status": "error", "message": reason}), 403
        afford, est, remaining = sj.can_afford(1)
        if not afford:
            return jsonify({"status": "error",
                            "message": f"Not enough budget (${remaining:.2f} left)."}), 402

    target = next((c for c in job["clips"] if c["number"] == scene_number), None)
    if not target:
        return jsonify({"status": "error", "message": "scene not in this job"}), 404

    # Reset just this clip and let the driver pick it up again.
    target.update({"status": sj.PENDING, "task_id": "", "video_url": "",
                   "error": "", "review": None})
    job["status"] = "running"
    job["final_video"] = ""      # the cut must be rebuilt around the new shot
    job["cut_review"] = None
    job["submission_capped"] = False
    sj.save_job(job)
    sj.launch(job_id)
    return jsonify({"status": "success", "job": sj.public_view(sj.get_job(job_id))})


@app.route("/api/studio/job/<job_id>/assemble", methods=["POST"])
def api_studio_retry_assembly(job_id):
    """Re-run just the join. Clips already exist and cost nothing to reuse, so
    this is free — it exists because assembly is the one step that can die
    after all the expensive work succeeded."""
    user_id, error = _require_login()
    if error:
        return error
    import core.studio_jobs as sj
    job = sj.get_job(job_id)
    if not job or job.get("user_id") != user_id:
        return jsonify({"status": "error", "message": "job not found"}), 404
    done = [c for c in job.get("clips", []) if c.get("status") == sj.DONE and c.get("video_url")]
    if len(done) < 2:
        return jsonify({"status": "error",
                        "message": "Not enough finished clips to join."}), 400
    # Re-open the job so the driver finalises it again.
    job["status"] = "running"
    job["error"] = ""
    job["assembling_at"] = None                      # drop any stale finalize claim
    job["assembling_owner"] = None
    job["heartbeat"] = "1970-01-01T00:00:00+00:00"   # force resume
    sj.save_job(job)
    sj.launch(job_id)
    return jsonify({"status": "success", "job": sj.public_view(sj.get_job(job_id))})


@app.route("/api/studio/assemble-uploads", methods=["POST"])
def api_studio_assemble_uploads():
    """Join footage the USER uploaded into one finished video.

    Same engine as a generated trailer: each upload is stored to R2, then a job
    whose clips are already finished runs the ONE shared assembly path — so an
    upload run gets the same resume/notify guarantees and lands in the Studio and
    the Video Gallery. Assembly is free (nothing is generated)."""
    user_id, error = _require_login()
    if error:
        return error
    import core.studio_jobs as sj

    files = [f for f in (request.files.getlist("clips")
                         or request.files.getlist("videos"))
             if f and f.filename]
    if len(files) < 2:
        return jsonify({"status": "error",
                        "message": "Upload at least two video clips to join."}), 400
    if len(files) > sj.max_clips_cap():
        return jsonify({"status": "error",
                        "message": f"Too many clips (max {sj.max_clips_cap()})."}), 400

    import tempfile
    media = get_media_manager(user_id)
    stored = []
    for idx, upload in enumerate(files, start=1):
        suffix = os.path.splitext(upload.filename)[1][:8] or ".mp4"
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        tmp_path = tmp.name
        tmp.close()
        try:
            upload.save(tmp_path)
            size_mb = os.path.getsize(tmp_path) / 1024 / 1024
            if size_mb > _max_upload_mb:
                return jsonify({"status": "error",
                                "message": f"{upload.filename} is {size_mb:.0f}MB — "
                                           f"the limit is {_max_upload_mb:.0f}MB."}), 413
            rec = media.save_video(tmp_path, prompt=(upload.filename or f"Clip {idx}")[:200],
                                   provider="Upload", chat_id=f"studio_upload_{user_id}")
            if not rec:
                return jsonify({"status": "error",
                                "message": f"Couldn't store {upload.filename}."}), 502
            stored.append({"video_url": rec["local_path"],
                           "title": os.path.splitext(upload.filename)[0][:60]})
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    if len(stored) < 2:
        return jsonify({"status": "error",
                        "message": "Need at least two valid clips to join."}), 400

    job = sj.new_upload_job(user_id, stored)
    sj.launch(job["_id"])
    return jsonify({"status": "success", "job": sj.public_view(sj.get_job(job["_id"]))})


def _edit_enabled() -> bool:
    return os.getenv("EDIT_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")


@app.route("/api/editing/storage", methods=["GET"])
def api_editing_storage():
    """Report which backend Massive Editing uploads use. The UI shows only a
    generic 'ready' dot; backend/credential names are not surfaced to users."""
    user_id, error = _require_login()
    if error:
        return error
    if not _edit_enabled():
        return jsonify({"status": "error", "message": "Editing is temporarily unavailable."}), 503
    backend = massive_storage.storage_backend()
    return jsonify({"status": "success", "storage": backend,
                    "ready": massive_storage.object_storage_ready()})


@app.route("/api/editing/transcribe", methods=["POST"])
def api_editing_transcribe():
    """Transcribe a raw voice-note (or any audio/video upload) into text for a
    Massive Editing instruction. Reuses the same Groq Whisper pipeline the edit
    itself uses, so voice instructions carry the SAME weight as typed ones."""
    user_id, error = _require_login()
    if error:
        return error
    if not _edit_enabled():
        return jsonify({"status": "error", "message": "Editing is temporarily unavailable."}), 503
    import core.transcription as tr
    upload = request.files.get("audio")
    if not upload or not upload.filename:
        return jsonify({"status": "error", "message": "Attach a voice note to transcribe."}), 400
    import tempfile
    suffix = os.path.splitext(upload.filename)[1][:8] or ".m4a"
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp_path = tmp.name
    tmp.close()
    try:
        upload.save(tmp_path)
        res = tr.transcribe(tmp_path, already_audio=True, timeout=120)
        if res.get("error"):
            return jsonify({"status": "error", "message": "Transcription failed: " + res["error"]}), 502
        return jsonify({"status": "success",
                        "text": res.get("text", "").strip(),
                        "words": res.get("words", [])})
    except Exception as exc:
        return jsonify({"status": "error", "message": f"Transcription error: {exc}"}), 500
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


def _edit_collect_uploads(user_id: str) -> tuple[list, dict, str]:
    """Store every file attached to /api/editing/run (``media`` + legacy
    ``video`` + ``voice_note``) via the media manager. Returns:
      (media_assets, primary_video_rec, error_str)
    ``media_assets`` = one entry per stored non-primary asset
      {"type": "video"|"image"|"audio", "url": local_path, "name": filename}
    ``primary_video_rec`` = the media record chosen as the edit source.
    """
    mm = get_media_manager(user_id)
    files = list(request.files.getlist("media"))
    legacy = request.files.get("video")
    if legacy and legacy.filename:
        files.append(legacy)
    if not files:
        return [], {}, "Attach at least one video to edit."

    media_assets: list = []
    primary = None
    for f in files:
        if not f or not f.filename:
            continue
        kind = _asset_kind(f.mimetype or "", f.filename)
        import tempfile
        suffix = os.path.splitext(f.filename)[1][:8] or ".bin"
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        tmp_path = tmp.name
        tmp.close()
        try:
            f.save(tmp_path)
            size_mb = os.path.getsize(tmp_path) / 1024 / 1024
            if size_mb > _max_upload_mb:
                return [], {}, f"{f.filename} is {size_mb:.0f}MB — the limit is {_max_upload_mb:.0f}MB."
            name = (f.filename or "asset")[:200]
            if not kind:
                return [], {}, f"{f.filename} isn't a supported video/image/audio file."
            rec = massive_storage.store_upload(
                mm, tmp_path, kind, prompt=name, category="music",
                chat_id=f"edit_{user_id}")
            if not rec:
                continue
            if kind == "video" and primary is None:
                primary = rec
            else:
                media_assets.append({"type": kind, "url": rec["local_path"], "name": name})
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    return media_assets, primary or {}, ""


@app.route("/api/editing/run", methods=["POST"])
def api_editing_run():
    """Massive Editing (instruction-driven): accept raw footage + the user's
    typed/voice instruction + optional media assets and a selected sticker, store
    them, and launch a background job that interprets the instruction into an
    editing plan and renders the edited video. Returns the job to poll via
    /api/studio/job/<id>.

    Form fields:
      instruction       — the primary text instruction ("what do you want me to do")
      voice_transcript  — text transcription of a recorded voice instruction
      voice_note        — the recorded voice-note audio itself (kept on the job)
      media[]           — one or more video/image/audio uploads
      video             — legacy single-video field (still supported)
      sticker_url       — a /static/... sticker asset to actually overlay
      sticker_name      — human label for that sticker
      manual            — optional JSON of real sidebar/timeline overrides
      jit               — optional JSON of just-in-time/autocut overrides
                          (reactions, per_beat, music, duck_db, semantic)
      test_mode         — "1" for a free dry run (no B-roll spend)

    No paid video-generation spend (Groq Whisper + a free B-roll provider +
    local ffmpeg). Nothing auto-starts on upload — the job launches here, on
    this explicit request."""
    user_id, error = _require_login()
    if error:
        return error
    if not _edit_enabled():
        return jsonify({"status": "error", "message": "Editing is temporarily unavailable."}), 503

    import core.studio_jobs as sj

    instruction = str(request.form.get("instruction", "")).strip()
    voice_transcript = str(request.form.get("voice_transcript", "")).strip()
    sticker_url = str(request.form.get("sticker_url", "")).strip()
    sticker_name = str(request.form.get("sticker_name", "")).strip()
    sticker_pos = massive_storage.normalize_sticker_position(
        request.form.get("sticker_pos", ""))
    if sticker_url and not sticker_url.startswith("/static/"):
        sticker_url = ""

    media_assets, primary, msg = _edit_collect_uploads(user_id)
    if not primary:
        if not media_assets:
            return jsonify({"status": "error", "message": msg or "Upload a video to edit."}), 400
        return jsonify({"status": "error",
                        "message": "Attach a video clip to edit (images/audio alone need a video to be edited on)."}), 400

    # The instruction is the PRIMARY brief — require either typed or spoken text
    # unless nothing was attached yet, so "Start AI Edit" always sends intent.
    if not (instruction or voice_transcript or request.files.get("voice_note")):
        return jsonify({"status": "error",
                        "message": "Tell the AI what you want before editing — type or record an instruction."}), 400

    voice_note = ""
    vn = request.files.get("voice_note")
    if vn and vn.filename:
        import tempfile
        suffix = os.path.splitext(vn.filename)[1][:8] or ".webm"
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        tmp_path = tmp.name
        tmp.close()
        try:
            vn.save(tmp_path)
            vrec = massive_storage.store_upload(
                get_media_manager(user_id), tmp_path, "audio",
                prompt="Voice instruction for an edit", category="reaction",
                chat_id=f"edit_{user_id}")
            if vrec:
                voice_note = vrec["local_path"]
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    test_mode = str(request.form.get("test_mode", "")).strip().lower() in ("1", "true", "yes", "on")
    # Default/no-op manual payloads are ignored so the prompt-driven render
    # remains hands-free; only real sidebar/timeline overrides reach the job.
    manual = massive_storage.parse_manual_overrides(request.form.get("manual"))
    jit_cfg = massive_storage.parse_jit_overrides(
        request.form.get("jit") or request.form.get("autocut"))
    job_kwargs = {}
    if manual:
        job_kwargs["manual"] = manual
    if jit_cfg:
        job_kwargs["jit"] = jit_cfg
    job = sj.new_autoedit_job(
        user_id, primary["local_path"], test_mode=test_mode,
        instruction=instruction, voice_transcript=voice_transcript,
        voice_note=voice_note, media_assets=media_assets,
        sticker_source=sticker_url, sticker_name=sticker_name,
        sticker_pos=sticker_pos, **job_kwargs)
    sj.launch(job["_id"])
    return jsonify({"status": "success", "job": sj.public_view(sj.get_job(job["_id"]))})


def _crew_stage_view(plan: dict) -> list:
    """Public crew metadata. Provider/model names stay out of user-facing copy."""
    out = []
    for stage in (plan or {}).get("stages") or []:
        if not isinstance(stage, dict):
            continue
        out.append({
            "persona": stage.get("persona", ""),
            "stage": stage.get("stage", ""),
            "status": "planned",
        })
    return out


def _crew_public_reply(intent: str, route: str) -> str:
    if route == "cpu_faceswap":
        return "The crew is swapping in your target face and keeping the original audio."
    if route in ("cpu_generate", "cpu_edit"):
        return "The crew is rendering this generative pass on the CPU worker."
    if intent == "full_replace":
        return "The crew is restaging the photo while keeping the identity you supplied."
    if route in ("modify", "photo_composite") or intent == "modify":
        return "The crew is keeping your upload and making only the changes you asked for."
    return "Angelina has the brief, Marcus is mapping the shots, and Elena is holding each beat to about five seconds before the stitch."


def _crew_local_media_path(value) -> str:
    """Resolve a stored media URL to a real file without escaping the project."""
    raw = str(value or "")
    if raw.startswith("/static/"):
        candidate = (PROJECT_ROOT / raw.lstrip("/")).resolve()
        if candidate.is_file() and PROJECT_ROOT in candidate.parents:
            return str(candidate)
    if os.path.isabs(raw) and os.path.isfile(raw):
        return raw
    return ""


def _crew_file_reference(path: str) -> dict | None:
    """Build the I2I reference payload for a whole-photo restage."""
    import mimetypes
    source = _crew_local_media_path(path)
    if not source:
        return None
    try:
        with open(source, "rb") as handle:
            payload = base64.b64encode(handle.read()).decode("ascii")
    except OSError:
        return None
    mime = mimetypes.guess_type(source)[0] or "image/jpeg"
    return {"data": f"data:{mime};base64,{payload}"}


def _crew_generate_restage(user_id: str, message: str, reference: dict,
                           chat_id: str = "studio") -> tuple[str, str]:
    """Use image generation only for a true full outfit/background replacement."""
    hf_token = os.getenv("HF_TOKEN") or ""
    result = pm.get_manager().execute(
        pm.Capability.IMAGE,
        prompt=_build_image_user_context(user_id, message),
        api_key=hf_token or None,
        enhance=True,
        reference_image=reference,
        mode="image_to_image",
        prefer="hf_only",
    )
    if not result.success:
        return "", str(result.error or "The restage could not be generated.")
    generated_url = str((result.data or {}).get("image_url") or "")
    if not generated_url:
        return "", "The restage did not produce an image."
    rec = get_media_manager(user_id).save_image(
        generated_url, prompt=message,
        revised_prompt=str((result.data or {}).get("revised_prompt") or ""),
        provider=result.provider_name, chat_id=chat_id,
    )
    return (rec["local_path"] if rec else ""), ""


@app.route("/api/crew/classify", methods=["POST"])
def api_crew_classify():
    """Semantic intent probe used by both Studio and Main Chat.

    No command-word triggers: attachment presence plus the meaning of the
    request decide between create, modify and full replacement.
    """
    data = request.get_json(silent=True) or {}
    result = classify_video_intent(
        data.get("message") or "",
        has_video=bool(data.get("has_video")),
        has_image=bool(data.get("has_image")),
        has_audio=bool(data.get("has_audio")),
        history=data.get("history") if isinstance(data.get("history"), list) else None,
        use_llm=bool(data.get("use_llm", True)),
    )
    return jsonify({"status": "success", "intent": result["intent"],
                    "confidence": result["confidence"], "brief": result["brief"],
                    "reason": result["reason"], "crew": result["crew"]})


@app.route("/api/crew/run", methods=["POST"])
def api_crew_run():
    """One semantic entry point for Studio + Main Chat media work.

    Multipart uploads are edited deterministically (video via the FFmpeg edit
    job, photo-only via the local compositor). A text-only brief is created by
    the crew as short five-second LTX shots joined by FFmpeg. Uploaded bytes are
    never sent to a generative video provider.
    """
    user_id, error = _require_login()
    if error:
        return error

    import core.studio_jobs as sj

    is_multipart = bool(request.files)
    if is_multipart:
        message = str(request.form.get("message") or request.form.get("instruction") or "").strip()
        media_assets, primary, msg = _edit_collect_uploads(user_id)
        photo_asset = next((a for a in media_assets if a.get("type") == "image"), None)
        kinds = []
        if primary:
            kinds.append("video")
        if photo_asset:
            kinds.append("image")
        if any(a.get("type") == "audio" for a in media_assets):
            kinds.append("audio")
        intent = classify_video_intent(
            message, has_video=bool(primary), has_image=bool(photo_asset),
            has_audio="audio" in kinds, use_llm=False,
        )
        plan = massive_storage.build_crew_plan(message, intent=intent, media_kinds=kinds)

        # Explicit face swaps are the one generative exception for uploaded
        # footage: they run on the authenticated CPU worker, never on a video
        # generation model, and the original audio track is copied verbatim.
        if primary and photo_asset and is_cpu_faceswap_request(message):
            video_path = _crew_local_media_path(primary.get("local_path"))
            face_path = _crew_local_media_path(photo_asset.get("url"))
            if not video_path or not face_path:
                return jsonify({"status": "error",
                                "message": "The uploaded media could not be read."}), 400
            with massive_storage.temporary_edit_dir(prefix="vm_cpu_swap_") as work:
                target = os.path.join(work, "crew_faceswap.mp4")
                try:
                    result = massive_storage.cpu_faceswap_video(
                        video_path, face_path, target)
                except Exception as exc:
                    print(f"[CREW] CPU face swap failed: {exc}")
                    return jsonify({"status": "error",
                                    "message": "The face swap could not be completed."}), 502
                rec = get_media_manager(user_id).save_video(
                    result["path"], prompt=message, provider="ValleyMindCPU",
                    chat_id=str(request.form.get("chat_id") or "studio"))
            return jsonify({
                "status": "success", "video_url": rec["local_path"] if rec else "",
                "intent": intent["intent"], "route": "cpu_faceswap",
                "crew": _crew_stage_view(plan), "audio": "copied",
                "reply": _crew_public_reply(intent["intent"], "cpu_faceswap"),
            })

        if primary and intent["intent"] in ("modify", "full_replace"):
            # ── Bug 3: distinguish questions (→ vision) from explicit edit requests (→ autoedit)
            from core.brain import _MODIFY_SEMANTIC_RE, _FULL_REPLACE_SEMANTIC_RE
            _is_question = bool(
                message.strip().endswith("?")
                or re.match(r"^\s*(what|why|how|who|when|where|which|describe|tell me|explain|can you tell|what's|what is|who's|who is|when does|where is|where are)\b",
                            message, re.IGNORECASE)
            )
            _has_edit_verb = bool(
                _MODIFY_SEMANTIC_RE.search(message)
                or _FULL_REPLACE_SEMANTIC_RE.search(message)
            )

            if _is_question and not _has_edit_verb:
                # Question about the video → route to vision analysis
                vs = get_vision_service()
                try:
                    data_uri, prep_error = vs.prepare_video_data_uri(
                        primary["local_path"],
                        os.path.basename(primary["local_path"]),
                        "video/mp4",
                    )
                    if data_uri:
                        vid = vs.analyze_video(
                            data_uri, question=message,
                            context="You are a video analysis assistant. Answer the user's question about the video they uploaded. Be specific and concrete.",
                        )
                        if vid.success and (vid.description or "").strip():
                            return jsonify({
                                "status": "success",
                                "description": vid.description.strip(),
                                "route": "vision_analyze",
                                "intent": intent["intent"],
                                "crew": _crew_stage_view(plan),
                                "reply": vid.description.strip(),
                            })
                    # Vision failed or unavailable – fall through to autoedit
                    print(f"[CREW] Vision analysis failed, falling back to autoedit: {prep_error or 'empty result'}")
                except Exception as _ve:
                    print(f"[CREW] Vision analysis error, falling back to autoedit: {_ve}")

            # Explicit edit/render request (or vision fell through) → autoedit
            instruction = message or "Polish this clip naturally."
            job = sj.new_autoedit_job(
                user_id, primary["local_path"], instruction=instruction,
                media_assets=media_assets)
            sj.launch(job["_id"])
            return jsonify({
                "status": "success", "job": sj.public_view(sj.get_job(job["_id"])),
                "intent": intent["intent"], "route": "modify",
                "crew": _crew_stage_view(plan), "reply": _crew_public_reply("modify", "modify"),
            })

        if photo_asset:
            chat_id = str(request.form.get("chat_id") or "studio")
            if intent["intent"] == "full_replace":
                reference = _crew_file_reference(photo_asset["url"])
                if not reference:
                    return jsonify({"status": "error",
                                    "message": "That photo could not be read."}), 400
                image_url, error = _crew_generate_restage(
                    user_id, message, reference, chat_id=chat_id)
                if error:
                    return jsonify({"status": "error", "message": error}), 502
                return jsonify({
                    "status": "success", "image_url": image_url,
                    "intent": intent["intent"], "route": "full_replace",
                    "crew": _crew_stage_view(plan),
                    "reply": _crew_public_reply(intent["intent"], "full_replace"),
                })
            source_path = _crew_local_media_path(photo_asset["url"])
            if not source_path:
                return jsonify({"status": "error",
                                "message": "That photo could not be read."}), 400
            caption = str(request.form.get("caption") or "").strip()
            sticker_path = _crew_local_media_path(
                request.form.get("sticker_url") or "")
            with massive_storage.temporary_edit_dir(prefix="vm_crew_photo_") as work:
                composite = massive_storage.edit_photo_composite(
                    source_path, message, work_dir=work,
                    sticker_path=sticker_path,
                    placement=request.form.get("sticker_pos", "br"),
                    caption=caption,
                )
                rec = get_media_manager(user_id).save_image(
                    composite["path"], prompt=message or "Photo edit",
                    provider="ValleyMindCrew", chat_id=chat_id)
            return jsonify({
                "status": "success", "image_url": rec["local_path"] if rec else "",
                "intent": intent["intent"], "route": "photo_composite",
                "crew": _crew_stage_view(plan), "operations": composite["operations"],
                "reply": _crew_public_reply(intent["intent"], "photo_composite"),
            })

        return jsonify({"status": "error",
                        "message": "Attach a video or photo for the crew to work from."}), 400

    data = request.get_json(silent=True) or {}
    message = str(data.get("message") or "").strip()
    if not message:
        return jsonify({"status": "error", "message": "Tell the crew what you want."}), 400
    image_data = str(data.get("image") or "").strip()
    intent = classify_video_intent(
        message, has_image=bool(image_data), use_llm=bool(data.get("use_llm", True)),
    )
    if image_data:
        plan = massive_storage.build_crew_plan(message, intent=intent, media_kinds=["image"])
        chat_id = str(data.get("chat_id") or "studio")
        if intent["intent"] == "full_replace":
            image_url, error = _crew_generate_restage(
                user_id, message, {"data": image_data}, chat_id=chat_id)
            if error:
                return jsonify({"status": "error", "message": error}), 502
            return jsonify({
                "status": "success", "image_url": image_url,
                "intent": intent["intent"], "route": "full_replace",
                "crew": _crew_stage_view(plan),
                "reply": _crew_public_reply(intent["intent"], "full_replace"),
            })
        # Additive photo edits use the local compositor; no I2I for overlays.
        match = re.match(r"^data:([\w/+.-]+);base64,(.*)$", image_data, re.DOTALL)
        if not match:
            return jsonify({"status": "error", "message": "That photo could not be read."}), 400
        try:
            payload = base64.b64decode(match.group(2), validate=False)
        except Exception:
            return jsonify({"status": "error", "message": "That photo could not be read."}), 400
        suffix = ".png" if "png" in match.group(1) else ".jpg"
        with massive_storage.temporary_edit_dir(prefix="vm_crew_photo_") as work:
            src = os.path.join(work, "upload" + suffix)
            with open(src, "wb") as handle:
                handle.write(payload)
            composite = massive_storage.edit_photo_composite(
                src, message, work_dir=work,
                placement=str(data.get("sticker_pos") or "br"))
            rec = get_media_manager(user_id).save_image(
                composite["path"], prompt=message, provider="ValleyMindCrew",
                chat_id=chat_id)
        return jsonify({
            "status": "success", "image_url": rec["local_path"] if rec else "",
            "intent": intent["intent"], "route": "photo_composite",
            "crew": _crew_stage_view(plan), "operations": composite["operations"],
            "reply": _crew_public_reply(intent["intent"], "photo_composite"),
        })

    if not _video_generation_enabled():
        return _video_disabled_json(user_id, message, str(data.get("chat_id") or ""))

    plan = massive_storage.build_crew_plan(message, intent=intent, media_kinds=[])
    if plan["route"] != "create":
        return jsonify({"status": "error", "message": "This request needs an upload."}), 400
    with massive_storage.temporary_edit_dir(prefix="vm_crew_video_") as work:
        output = os.path.join(work, "crew_final.mp4")
        result = massive_storage.run_crew_create(
            message, output, dispatcher=get_video_dispatcher(), intent=intent)
        rec = get_media_manager(user_id).save_video(
            result["output_path"], prompt=message, provider="ValleyMindCrew",
            chat_id=str(data.get("chat_id") or "studio"))
    return jsonify({
        "status": "success", "video_url": rec["local_path"] if rec else "",
        "intent": intent["intent"], "route": "create",
        "crew": _crew_stage_view(plan),
        "reply": _crew_public_reply(intent["intent"], "create"),
    })


@app.route("/api/editing/photo", methods=["POST"])
def api_editing_photo():
    """Local, deterministic photo composition for stickers/captions/overlays.

    Images with additive edits never go through I2I. Returns a job-shaped body
    so the chat bridge can reuse the same result-card lifecycle as video edits.
    """
    user_id, error = _require_login()
    if error:
        return error

    instruction = str(request.form.get("instruction") or "").strip()
    sticker_url = str(request.form.get("sticker_url") or "").strip()
    sticker_path = ""
    if sticker_url.startswith("/static/"):
        candidate = (PROJECT_ROOT / "static" / sticker_url[len("/static/"):]).resolve()
        if candidate.is_file() and PROJECT_ROOT in candidate.parents:
            sticker_path = str(candidate)
    placement = str(request.form.get("sticker_pos") or "br")
    caption = str(request.form.get("caption") or "").strip()

    with massive_storage.temporary_edit_dir(prefix="vm_photo_edit_") as work:
        uploaded = request.files.get("photo")
        if uploaded is None:
            for candidate_file in request.files.getlist("media"):
                if candidate_file and _asset_kind(candidate_file.mimetype or "", candidate_file.filename) == "image":
                    uploaded = candidate_file
                    break
        if uploaded is not None and uploaded.filename:
            suffix = os.path.splitext(uploaded.filename)[1][:8] or ".png"
            source = os.path.join(work, "upload" + suffix)
            uploaded.save(source)
        else:
            raw = str(request.form.get("image") or "")
            match = re.match(r"^data:([\w/+.-]+);base64,(.*)$", raw, re.DOTALL)
            if not match:
                return jsonify({"status": "error",
                                "message": "Attach a photo to edit."}), 400
            try:
                payload = base64.b64decode(match.group(2), validate=False)
            except Exception:
                return jsonify({"status": "error",
                                "message": "That photo could not be read."}), 400
            source = os.path.join(work, "upload" + (".png" if "png" in match.group(1) else ".jpg"))
            with open(source, "wb") as handle:
                handle.write(payload)
        composite = massive_storage.edit_photo_composite(
            source, instruction, work_dir=work, sticker_path=sticker_path,
            placement=placement, caption=caption)
        rec = get_media_manager(user_id).save_image(
            composite["path"], prompt=instruction or "Photo edit",
            provider="ValleyMindCrew", chat_id=str(request.form.get("chat_id") or "chat"))

    image_url = rec["local_path"] if rec else ""
    return jsonify({
        "status": "success",
        "job": {"job_id": "", "status": "done", "final_image": image_url,
                "final_video": image_url, "operations": composite["operations"]},
        "intent": "modify", "route": "photo_composite",
        "image_url": image_url,
    })


@app.route("/api/cpu-studio/health", methods=["GET"])
def api_cpu_studio_health():
    """Report the lightweight CPU worker's status and lazy-loaded models."""
    try:
        return jsonify({"status": "success", "worker": hf_connectors.cpu_studio_url(),
                        "info": hf_connectors.cpu_health()})
    except Exception as exc:
        print(f"[CPU STUDIO] health failed: {exc}")
        return jsonify({"status": "error", "message": "The CPU worker is unavailable."}), 502


@app.route("/api/cpu-studio/generate", methods=["POST"])
def api_cpu_studio_generate():
    """Text-to-image on the 16 GB CPU worker (no GPU provider credits used)."""
    user_id, error = _require_login()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    prompt = str(data.get("prompt") or "").strip()
    if not prompt:
        return jsonify({"status": "error", "message": "Describe the image to create."}), 400
    try:
        width = max(256, min(1536, int(data.get("width") or 768)))
        height = max(256, min(1536, int(data.get("height") or 768)))
        steps = int(data.get("steps") or 5)
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "Invalid image dimensions."}), 400

    with massive_storage.temporary_edit_dir(prefix="vm_cpu_generate_") as work:
        target = os.path.join(work, "cpu_image.png")
        try:
            result = massive_storage.cpu_generate_image(
                prompt, target, size=(width, height), steps=steps)
        except Exception as exc:
            print(f"[CPU STUDIO] generation failed: {exc}")
            return jsonify({"status": "error",
                            "message": "The image could not be generated right now."}), 502
        rec = get_media_manager(user_id).save_image(
            result["path"], prompt=prompt, provider="ValleyMindCPU",
            chat_id=str(data.get("chat_id") or "studio"))
    return jsonify({
        "status": "success", "image_url": rec["local_path"] if rec else "",
        "route": "cpu_generate", "intent": "create",
        "crew": _crew_stage_view(massive_storage.build_crew_plan(prompt)),
        "reply": _crew_public_reply("create", "cpu_generate"),
    })


@app.route("/api/cpu-studio/edit", methods=["POST"])
def api_cpu_studio_edit():
    """Generative whole-photo I2I restage on the CPU worker."""
    user_id, error = _require_login()
    if error:
        return error
    prompt = str(request.form.get("prompt") or request.form.get("instruction") or "").strip()
    if not prompt:
        return jsonify({"status": "error", "message": "Describe the photo edit."}), 400
    upload = request.files.get("image") or request.files.get("photo")
    if upload is None:
        for candidate in request.files.getlist("media"):
            if candidate and _asset_kind(candidate.mimetype or "", candidate.filename) == "image":
                upload = candidate
                break
    if upload is None or not upload.filename:
        return jsonify({"status": "error", "message": "Attach the photo to restage."}), 400
    try:
        strength = float(request.form.get("strength") or 0.65)
        steps = int(request.form.get("steps") or 5)
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "Invalid edit settings."}), 400

    with massive_storage.temporary_edit_dir(prefix="vm_cpu_edit_") as work:
        suffix = os.path.splitext(upload.filename)[1][:8] or ".png"
        source = os.path.join(work, "source" + suffix)
        upload.save(source)
        target = os.path.join(work, "cpu_edit.png")
        try:
            result = massive_storage.cpu_edit_image(
                prompt, source, target, strength=strength, steps=steps)
        except Exception as exc:
            print(f"[CPU STUDIO] edit failed: {exc}")
            return jsonify({"status": "error",
                            "message": "The photo could not be restaged right now."}), 502
        rec = get_media_manager(user_id).save_image(
            result["path"], prompt=prompt, provider="ValleyMindCPU",
            chat_id=str(request.form.get("chat_id") or "studio"))
    return jsonify({
        "status": "success", "image_url": rec["local_path"] if rec else "",
        "route": "cpu_edit", "intent": "full_replace",
        "crew": _crew_stage_view(massive_storage.build_crew_plan(
            prompt, intent={"intent": "full_replace"}, media_kinds=["image"])),
        "reply": _crew_public_reply("full_replace", "cpu_edit"),
    })


@app.route("/api/cpu-studio/faceswap", methods=["POST"])
def api_cpu_studio_faceswap():
    """CPU face swap onto uploaded footage with the source audio preserved."""
    user_id, error = _require_login()
    if error:
        return error
    note = str(request.form.get("message") or request.form.get("instruction") or "Swap the face").strip()
    upload_video = request.files.get("video")
    face = request.files.get("face") or request.files.get("photo")
    if upload_video is None:
        for candidate in request.files.getlist("media"):
            if candidate and _asset_kind(candidate.mimetype or "", candidate.filename) == "video":
                upload_video = candidate
                break
    if face is None:
        for candidate in request.files.getlist("media"):
            if candidate and _asset_kind(candidate.mimetype or "", candidate.filename) == "image":
                face = candidate
                break
    if upload_video is None or face is None or not upload_video.filename or not face.filename:
        return jsonify({"status": "error",
                        "message": "Attach a video and the target face photo."}), 400

    with massive_storage.temporary_edit_dir(prefix="vm_cpu_faceswap_") as work:
        video_path = os.path.join(work, "source.mp4")
        face_path = os.path.join(work, "target_face.png")
        upload_video.save(video_path)
        face.save(face_path)
        target = os.path.join(work, "faceswap.mp4")
        try:
            result = massive_storage.cpu_faceswap_video(video_path, face_path, target)
        except Exception as exc:
            print(f"[CPU STUDIO] face swap failed: {exc}")
            return jsonify({"status": "error",
                            "message": "The face swap could not be completed."}), 502
        rec = get_media_manager(user_id).save_video(
            result["path"], prompt=note, provider="ValleyMindCPU",
            chat_id=str(request.form.get("chat_id") or "studio"))
    return jsonify({
        "status": "success", "video_url": rec["local_path"] if rec else "",
        "route": "cpu_faceswap", "intent": "modify", "audio": "copied",
        "crew": _crew_stage_view(massive_storage.build_crew_plan(
            note, intent={"intent": "modify"}, media_kinds=["video", "image"])),
        "reply": _crew_public_reply("modify", "cpu_faceswap"),
    })


@app.route("/api/editing/refine", methods=["POST"])
def api_editing_refine():
    """Refine a previous Massive Edit with manual sidebar overrides.

    Accepts the previous job_id plus a JSON ``manual`` payload (trim, speed,
    rotate, crop, canvas, captions, effects, music, sticker, etc.) and launches
    a new autoedit job that replays the AI's edit plan with the manual
    overrides applied on top.  The user can also send a new instruction to
    modify the AI plan itself.

    JSON body:
      job_id     — the previous autoedit job to refine
      manual     — dict of manual overrides (see _normalize_manual in video_edit)
      instruction — optional new instruction (changes the AI plan)
      keep_plan  — if true (default), replay the previous AI plan unchanged
    """
    user_id, error = _require_login()
    if error:
        return error
    if not _edit_enabled():
        return jsonify({"status": "error", "message": "Editing is temporarily unavailable."}), 503

    import core.studio_jobs as sj
    data = request.get_json(silent=True) or {}
    prev_job_id = str(data.get("job_id", "")).strip()
    if not prev_job_id:
        return jsonify({"status": "error", "message": "No previous job to refine."}), 400

    prev_job = sj.get_job(prev_job_id)
    if not prev_job or prev_job.get("user_id") != user_id:
        return jsonify({"status": "error", "message": "Previous edit not found."}), 404
    if not prev_job.get("final_video"):
        return jsonify({"status": "error", "message": "Previous edit hasn't finished yet."}), 400

    manual = data.get("manual") or {}
    instruction = str(data.get("instruction", "")).strip()
    keep_plan = bool(data.get("keep_plan", True))
    prev_plan_steps = prev_job.get("edit_plan") or []
    prev_plan = {
        "steps": prev_plan_steps,
        "captions": True,
        "music": bool(prev_job.get("stats", {}).get("music")),
        "broll": {"use_uploads": []},
        "slow_motion": {"start": None, "end": None, "factor": 2.0},
        "sticker_windows": [],
    }

    new_job = sj.new_autoedit_job(
        user_id, prev_job["source_video"],
        test_mode=bool(prev_job.get("test_mode")),
        instruction=instruction or prev_job.get("instruction", ""),
        voice_transcript=prev_job.get("voice_transcript", ""),
        media_assets=prev_job.get("media_assets") or [],
        sticker_source=prev_job.get("sticker_source", ""),
        sticker_name=prev_job.get("sticker_name", ""),
        sticker_pos=massive_storage.normalize_sticker_position(
            prev_job.get("sticker_pos", "br")),
        manual=manual,
        keep_plan=keep_plan,
        prev_plan=prev_plan)
    sj.launch(new_job["_id"])
    return jsonify({"status": "success", "job": sj.public_view(sj.get_job(new_job["_id"]))})


# ── Editing asset library (user's own funny sounds / music / reactions) ──────
_ASSET_CATEGORIES = {"sfx", "music", "reaction", "sticker", "gif"}


@app.route("/api/editing/stickers", methods=["GET"])
def api_editing_stickers():
    """List the BUILT-IN sticker / GIF library bundled in static/assets/. These
    are global (available to everyone) and served as ordinary static files."""
    user_id, error = _require_login()
    if error:
        return error
    kind = str(request.args.get("type", "stickers")).strip().lower()
    if kind not in ("stickers", "gifs"):
        kind = "stickers"
    from core.config import PROJECT_ROOT as _ROOT
    base = _ROOT / "static" / "assets" / kind
    label = "sticker" if kind == "stickers" else "gif"
    items = []
    try:
        manifest = base / "manifest.json"
        if manifest.exists():
            for e in json.loads(manifest.read_text(encoding="utf-8-sig")):  # tolerate BOM
                f = e.get("file")
                if f and (base / f).exists():
                    items.append({"name": e.get("name") or f, "kind": label,
                                  "url": f"/static/assets/{kind}/{f}"})
        elif base.exists():
            for p in sorted(base.iterdir()):
                if p.suffix.lower() in (".png", ".webp", ".gif"):
                    items.append({"name": p.stem, "kind": label,
                                  "url": f"/static/assets/{kind}/{p.name}"})
    except Exception as exc:
        print(f"[STICKERS] list failed: {exc}")
    return jsonify({"status": "success", "stickers": items})


def _asset_kind(mimetype: str, filename: str) -> str:
    mt = (mimetype or "").lower()
    if mt.startswith("audio/"):
        return "audio"
    if mt.startswith("video/"):
        return "video"
    if mt.startswith("image/"):
        return "image"
    ext = os.path.splitext(filename or "")[1].lower().lstrip(".")
    if ext in ("mp3", "wav", "ogg", "m4a", "aac", "weba"):
        return "audio"
    if ext in ("mp4", "webm", "mov", "m4v"):
        return "video"
    if ext in ("png", "jpg", "jpeg", "gif", "webp"):
        return "image"
    return ""


@app.route("/api/editing/assets", methods=["GET"])
def api_editing_assets_list():
    """List the user's editing-library assets (their own SFX / music / reaction
    clips), optionally filtered by category."""
    user_id, error = _require_login()
    if error:
        return error
    category = str(request.args.get("category", "")).strip().lower()
    if category not in _ASSET_CATEGORIES:
        category = ""
    items = get_media_manager(user_id).list_assets(category=category)
    return jsonify({"status": "success", "assets": items})


@app.route("/api/editing/assets", methods=["POST"])
def api_editing_assets_upload():
    """Upload one or more editing assets (funny sounds, music, or reaction
    photos/clips) into the user's own library — used later to auto-insert at
    fitting moments. Their own files, so no music-licensing cost."""
    user_id, error = _require_login()
    if error:
        return error
    if not _edit_enabled():
        return jsonify({"status": "error", "message": "Editing is temporarily unavailable."}), 503
    category = str(request.form.get("category", "sfx")).strip().lower()
    if category not in _ASSET_CATEGORIES:
        category = "sfx"
    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        return jsonify({"status": "error", "message": "No files uploaded."}), 400

    import tempfile
    media = get_media_manager(user_id)
    saved, errors = [], []
    for up in files:
        kind = _asset_kind(getattr(up, "mimetype", ""), up.filename)
        if not kind:
            errors.append(f"{up.filename}: unsupported file type")
            continue
        suffix = os.path.splitext(up.filename)[1][:8] or ""
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        tmp_path = tmp.name
        tmp.close()
        try:
            up.save(tmp_path)
            size_mb = os.path.getsize(tmp_path) / 1024 / 1024
            if size_mb > _max_upload_mb:
                errors.append(f"{up.filename}: {size_mb:.0f}MB over the {_max_upload_mb:.0f}MB limit")
                continue
            rec = massive_storage.store_library_asset(
                media, tmp_path, kind=kind, category=category,
                name=os.path.splitext(up.filename)[0][:80])
            if rec:
                saved.append(rec)
            else:
                errors.append(f"{up.filename}: could not store")
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    return jsonify({"status": "success", "saved": len(saved), "assets": saved, "errors": errors})


@app.route("/api/editing/assets/<media_id>/delete", methods=["POST"])
def api_editing_assets_delete(media_id):
    user_id, error = _require_login()
    if error:
        return error
    ok = get_media_manager(user_id).delete_media(media_id)
    return jsonify({"status": "success" if ok else "error"})


@app.route("/api/editing/apply-sticker", methods=["POST"])
def api_editing_apply_sticker():
    """Apply a sticker/GIF to a video: store the uploaded clip, then run a
    background overlay job. Poll the result via /api/studio/job/<id>."""
    user_id, error = _require_login()
    if error:
        return error
    if not _edit_enabled():
        return jsonify({"status": "error", "message": "Editing is temporarily unavailable."}), 503
    import core.studio_jobs as sj

    sticker_url = str(request.form.get("sticker_url", "")).strip()
    position = str(request.form.get("position", "br")).strip().lower()
    if position not in ("br", "bl", "tr", "tl", "center"):
        position = "br"
    # SSRF guard: only in-app static assets (built-in stickers or the user's own
    # stored media) may be overlaid — never an arbitrary remote URL.
    if not sticker_url.startswith("/static/"):
        return jsonify({"status": "error", "message": "Invalid sticker."}), 400
    upload = request.files.get("video")
    if not upload or not upload.filename:
        return jsonify({"status": "error", "message": "Upload a video to sticker."}), 400

    import tempfile
    suffix = os.path.splitext(upload.filename)[1][:8] or ".mp4"
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp_path = tmp.name
    tmp.close()
    try:
        upload.save(tmp_path)
        size_mb = os.path.getsize(tmp_path) / 1024 / 1024
        if size_mb > _max_upload_mb:
            return jsonify({"status": "error",
                            "message": f"{upload.filename} is {size_mb:.0f}MB — the limit is "
                                       f"{_max_upload_mb:.0f}MB."}), 413
        rec = massive_storage.store_upload(
            get_media_manager(user_id), tmp_path, "video",
            prompt=(upload.filename or "clip")[:200], chat_id=f"edit_{user_id}")
        if not rec:
            return jsonify({"status": "error", "message": "Couldn't store the upload."}), 502
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass

    job = sj.new_sticker_job(user_id, rec["local_path"], sticker_url, position=position)
    sj.launch(job["_id"])
    return jsonify({"status": "success", "job": sj.public_view(sj.get_job(job["_id"]))})


@app.route("/api/studio/estimate", methods=["GET"])
def api_studio_estimate():
    """Cost meter data for the Studio: estimated cost, remaining budget, and
    whether this user is even allowed to generate video."""
    user_id, error = _require_login()
    if error:
        return error
    import core.studio_jobs as sj
    # Either an explicit clip count, or a target runtime that derives one.
    try:
        duration = int(request.args.get("duration_seconds") or 0)
    except (TypeError, ValueError):
        duration = 0
    try:
        clips = int(request.args.get("clips") or 0)
    except (TypeError, ValueError):
        clips = 0
    if not clips:
        clips = sj.scenes_for_duration(duration or sj.default_duration())
    clips = max(1, min(sj.max_clips_cap(), clips))
    tier = _get_user_tier(user_id)
    _, videos_used = _get_usage_counts(user_id)
    video_limit = _video_limit_for(user_id)
    access_ok, access_reason = sj.video_access(tier, videos_used, video_limit)
    est = sj.estimate_cost(clips)
    paths = sj.path_costs()
    return jsonify({
        "status": "success",
        "clips": clips,
        "video_mode_default": "t2v",
        "path_costs": paths,
        # What this run would cost on each path, so the saving is visible.
        "est_cost_t2v_usd": round(clips * paths["t2v_per_clip_usd"], 2),
        "est_cost_i2v_usd": round(clips * paths["i2v_per_clip_usd"], 2),
        "duration_seconds": duration or sj.default_duration(),
        "default_duration": sj.default_duration(),
        "seconds_per_scene": sj.seconds_per_scene(),
        "default_clips": sj.default_clips(),
        "test_clips": sj.test_clips(),
        "max_clips": sj.max_clips_cap(),
        "cost_per_clip_usd": sj.cost_per_clip(),
        "est_cost_usd": est,
        "remaining_budget_usd": sj.remaining_budget(),
        "budget_usd": sj.budget_usd(),
        "video_enabled": _video_generation_enabled(),
        "tier": tier,
        "video_access": access_ok,
        "access_reason": access_reason,
        "videos_used": videos_used,
        "video_limit": video_limit,
    })


@app.route("/api/studio/intake", methods=["POST"])
def api_studio_intake():
    """Conversational intake — greetings, clarifying questions, and a readiness
    signal. NOTHING is generated here; the crew just talks until there's enough
    to work with (or the user says go)."""
    user_id, error = _require_login()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    latest = str(data.get("message") or "").strip()
    history = data.get("history") or []
    if not latest:
        return jsonify({"status": "error", "message": "message is required"}), 400

    import core.studio as studio
    from core.brain import _call_llm_cluster

    force = studio.user_said_go(latest) and _studio_has_idea(history, latest)
    try:
        raw, _ = _call_llm_cluster(studio.intake_messages(history, latest), timeout=30)
        decision = studio.parse_intake(raw, force_ready=force)
        # The model occasionally returns an empty turn — one retry for a real
        # contextual reply before falling back to a generic prompt.
        if not force and not str((studio._parse_json_block(raw) or {}).get("reply", "")).strip():
            raw2, _ = _call_llm_cluster(studio.intake_messages(history, latest), timeout=30)
            retry = studio.parse_intake(raw2, force_ready=force)
            if str((studio._parse_json_block(raw2) or {}).get("reply", "")).strip():
                decision = retry
    except Exception as exc:
        print(f"[STUDIO] intake failed: {exc}")
        decision = {
            "mode": "gathering", "persona": "Marcus",
            "reply": "Tell me a bit about what you're picturing — the story, the mood, who's in it.",
            "quick_replies": [], "brief": "",
        }
    return jsonify({"status": "success", **decision})


def _studio_has_idea(history: list, latest: str) -> bool:
    """A bare 'go' with no prior idea shouldn't force a start."""
    total = sum(len(str(h.get("text", ""))) for h in (history or []) if h.get("role") == "user")
    return (total + len(latest)) > 12


@app.route("/api/studio/last", methods=["GET"])
def api_studio_last():
    """The user's most recent Studio run, for restoring the surface on reload."""
    user_id, error = _require_login()
    if error:
        return error
    coll = studio_runs_collection()
    if coll is None:
        return jsonify({"status": "success", "run": None})
    try:
        doc = coll.find_one({"_id": user_id}) or None
        if doc:
            doc.pop("_id", None)
            doc.pop("updated_at", None)
        return jsonify({"status": "success", "run": doc})
    except Exception as exc:
        print(f"[STUDIO] could not load last run: {exc}")
        return jsonify({"status": "success", "run": None})


@app.route("/api/studio/note", methods=["POST"])
def api_studio_note():
    """Add a mid-run note, or answer a question the crew asked."""
    user_id, error = _require_login()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    run_id = str(data.get("run_id") or "").strip()
    text = str(data.get("text") or "").strip()
    if not run_id or not text:
        return jsonify({"status": "error", "message": "run_id and text are required"}), 400
    with _studio_runs_lock:
        run = _studio_runs.setdefault(run_id, {"notes": [], "answer": None})
        run["notes"].append(text)
        run["answer"] = text
    return jsonify({"status": "success"})


@app.route("/api/studio/run", methods=["POST"])
def api_studio_run():
    """ValleyMind Studio pipeline (SSE): Angelina writes -> Marcus breaks it into
    scenes -> text-to-video clips -> assembled trailer. The default path is
    text-to-video, which renders straight from each scene with NO storyboard
    image; storyboards are generated only for image-to-video (reference mode).
    Video generation stays gated by the global kill switch."""
    user_id, error = _require_login()
    if error:
        return error

    data = request.get_json(silent=True) or {}
    idea = str(data.get("idea") or "").strip()
    run_id = str(data.get("run_id") or "").strip()
    if not idea:
        return jsonify({"status": "error", "message": "An idea is required"}), 400

    from core.brain import _call_llm_cluster, _call_llm_cluster_stream
    import core.studio as studio
    import core.studio_jobs as sj

    # Per-run length + test mode. Default is a short ~90s trailer, not 5 minutes.
    test_mode = bool(data.get("test_mode"))
    # Video path: text-to-video is the default (better prompt following, and no
    # paid storyboard image per clip). i2v is opt-in via reference mode.
    video_mode = str(data.get("video_mode") or "t2v").strip().lower()
    if video_mode not in ("t2v", "i2v"):
        video_mode = "t2v"
    reference_image = str(data.get("reference_image") or "").strip()
    if reference_image:
        video_mode = "i2v"  # an explicit reference always means animate that image
    # Generate-from-scratch makes ONE video (text-to-video from the scenes, or
    # image-to-video from a single user-supplied reference). Neither uses per-scene
    # storyboard images, so none are generated unless the caller explicitly asks
    # for a storyboard preview with storyboards=true. No env default turns it on.
    want_storyboards = bool(data.get("storyboards"))
    try:
        requested = int(data.get("clips") or 0)
    except (TypeError, ValueError):
        requested = 0
    # Scene count derives from target runtime (~1 scene per 5s of finished
    # video), so a 30s piece gets ~6 scenes rather than a slideshow.
    try:
        target_duration = int(data.get("duration_seconds") or 0)
    except (TypeError, ValueError):
        target_duration = 0
    if not target_duration:
        target_duration = sj.default_duration()
    # wan2.7-t2v renders at most ~15s per request, so a longer piece is split into
    # several <=15s clips that the assembly engine joins into one continuous video.
    # plan_clips decides how many and how long each is: 10s -> one 10s clip (no
    # assembly); 40s -> four 10s clips joined.
    n_clips, per_clip_seconds = sj.plan_clips(target_duration)
    if requested > 0:
        n_clips = max(1, min(sj.max_clips_cap(), requested))
    target_clips = n_clips

    if run_id:
        with _studio_runs_lock:
            _studio_runs.setdefault(run_id, {"notes": [], "answer": None})

    def generate():
        notes_applied = []
        # Mirrors what the Studio shows, persisted so a reload restores it
        saved = {"idea": idea, "script": "", "sheet_text": "", "scenes": [], "frames": [],
                 "clips": [], "beats": [], "logline": ""}

        def fold_notes():
            """Pick up any late direction the user typed while this run is live."""
            fresh = _studio_take_notes(run_id)
            if fresh:
                notes_applied.extend(fresh)
            return notes_applied

        try:
            # ── Stage 1: Angelina writes (streamed token by token) ──────
            yield f"data: {json.dumps({'stage': 'writing', 'status': 'working'})}\n\n"
            script = ""
            try:
                for token in _call_llm_cluster_stream(
                        studio.script_messages(idea, target=target_clips, duration=target_duration)):
                    if not token:
                        continue
                    script += token
                    yield f"data: {json.dumps({'stage': 'writing', 'token': token})}\n\n"
            except Exception as exc:
                print(f"[STUDIO] script generation failed: {exc}")
                yield f"data: {json.dumps({'error': 'Angelina could not finish the beat sheet. Please try again.'})}\n\n"
                yield f"data: {json.dumps({'done': True})}\n\n"
                return

            # Parse Angelina's beats — these drive the title cards later.
            beat_data = studio.parse_beats(script)
            saved["logline"] = beat_data.get("logline", "")
            saved["beats"] = beat_data.get("beats", [])
            yield f"data: {json.dumps({'stage': 'writing', 'beats': saved['beats'], 'logline': saved['logline']})}\n\n"

            # Character sheet — threaded through every later stage for continuity
            sheet, sheet_text, look = {}, "", ""
            try:
                raw, _ = _call_llm_cluster(studio.character_sheet_messages(idea, script), timeout=40)
                parsed = studio._parse_json_block(raw)
                if isinstance(parsed, dict):
                    sheet = parsed
                    sheet_text = studio._sheet_to_text(parsed)
                    look = str(parsed.get("look", "") or "").strip()
            except Exception as exc:
                print(f"[STUDIO] character sheet failed (continuing without): {exc}")

            saved["script"] = script
            saved["sheet_text"] = sheet_text
            yield f"data: {json.dumps({'stage': 'writing', 'status': 'done', 'character_sheet': sheet, 'sheet_text': sheet_text})}\n\n"

            # ── Ambiguity check: the crew may ask one question back ─────
            if run_id:
                try:
                    q_raw, _ = _call_llm_cluster(studio.clarify_messages(idea, script), timeout=25)
                    question = studio.parse_question(q_raw)
                    if question:
                        yield f"data: {json.dumps({'question': question, 'persona': 'Marcus'})}\n\n"
                        # Give the user a short window to answer; whatever they
                        # type lands in the run's notes and is folded in below.
                        waited = 0.0
                        while waited < 20.0:
                            time.sleep(1.0)
                            waited += 1.0
                            with _studio_runs_lock:
                                run = _studio_runs.get(run_id) or {}
                                if run.get("answer"):
                                    break
                        answered = fold_notes()
                        yield f"data: {json.dumps({'question_resolved': True, 'notes': answered})}\n\n"
                except Exception as exc:
                    print(f"[STUDIO] clarify step skipped: {exc}")

            # ── Stage 2: Marcus breaks it into numbered scenes ──────────
            yield f"data: {json.dumps({'stage': 'directing', 'status': 'working'})}\n\n"
            scenes = []
            try:
                raw, _ = _call_llm_cluster(
                    studio.scene_messages(idea, script, sheet_text, notes=fold_notes(),
                                          target=target_clips, duration=target_duration), timeout=90,
                )
                scenes = studio.normalize_scenes(
                    studio._parse_json_block(raw), target=target_clips,
                    allow_filmmaking=studio.idea_is_about_filmmaking(idea),
                )
            except Exception as exc:
                print(f"[STUDIO] scene breakdown failed: {exc}")

            if not scenes:
                yield f"data: {json.dumps({'error': 'Marcus could not break the script into scenes. Please try again.'})}\n\n"
                yield f"data: {json.dumps({'done': True})}\n\n"
                return

            saved["scenes"] = scenes
            for scene in scenes:
                yield f"data: {json.dumps({'stage': 'directing', 'scene': scene})}\n\n"
            yield f"data: {json.dumps({'stage': 'directing', 'status': 'done', 'scene_count': len(scenes)})}\n\n"

            # ── Stage 3: storyboard frames (visual preview only) ────────
            # These are NOT the video source any more — text-to-video renders
            # straight from the scene. They stay as a preview, and become the
            # animation source only in i2v/reference mode.
            config = get_config()
            media = get_media_manager(user_id)
            # Keep the provider's own URL per scene: image-to-video needs a
            # source Alibaba can load, and its OSS URL is ideal.
            frame_sources = {}
            if not want_storyboards:
                yield f"data: {json.dumps({'stage': 'storyboard', 'status': 'skipped'})}\n\n"
            else:
                yield f"data: {json.dumps({'stage': 'storyboard', 'status': 'working', 'total': len(scenes)})}\n\n"
                for scene in scenes:
                    # Late direction can land between frames — pick it up per frame
                    prompt = studio.storyboard_prompt(scene, sheet_text, look, notes=fold_notes())
                    try:
                        hf_token = os.getenv("HF_TOKEN") or ""
                        result = pm.get_manager().execute(
                            pm.Capability.IMAGE, prompt=prompt,
                            prefer=pm.studio_image_provider(),
                            api_key=hf_token or None, enhance=False,
                        )
                        if not result.success:
                            raise RuntimeError(result.error or "image provider failed")
                        source_url = result.data.get("image_url", "")
                        record = media.save_image(
                            source_url, prompt=prompt,
                            provider=result.provider_name, chat_id=f"studio_{user_id}",
                        )
                        stored = _safe_persist_url(record, source_url)
                        if not stored:
                            raise RuntimeError("could not store storyboard frame")
                        # Prefer the provider's remote URL for i2v; fall back to our
                        # stored copy (inlined as base64) for local-only providers.
                        frame_sources[scene["number"]] = source_url if source_url.startswith("http") else stored
                        frame_evt = {"number": scene["number"], "title": scene["title"], "image_url": stored}
                        saved["frames"].append(frame_evt)
                        _studio_save_run(user_id, saved)
                        yield f"data: {json.dumps({'stage': 'storyboard', 'frame': frame_evt})}\n\n"
                    except Exception as exc:
                        print(f"[STUDIO] storyboard frame {scene.get('number')} failed: {exc}")
                        yield f"data: {json.dumps({'stage': 'storyboard', 'frame_failed': scene.get('number')})}\n\n"

                yield f"data: {json.dumps({'stage': 'storyboard', 'status': 'done'})}\n\n"

            # ── Stage 4: generate ONE video (generate-from-scratch) ─────
            # Generate-from-scratch asks Alibaba for a SINGLE video of the whole
            # piece and displays it as-is when it lands — NO chunking into clips,
            # NO title cards, and it never touches the assembly engine (that is
            # the separate upload-and-join feature). It runs as a background job
            # (budget-capped, resumable) so this request returns fast and the run
            # survives the browser closing. Gated by the global kill switch, then
            # server-side tier + budget checks.
            import core.video_i2v as i2v
            gen_mode = "i2v" if reference_image else "t2v"   # i2v only with a user image
            if not _video_generation_enabled():
                yield f"data: {json.dumps({'stage': 'clips', 'status': 'disabled', 'message': VIDEO_DISABLED_MESSAGE})}\n\n"
            elif not i2v.available():
                yield f"data: {json.dumps({'stage': 'clips', 'status': 'skipped'})}\n\n"
            else:
                # Tier gate (server-side): free tier gets no video; paid tier is
                # capped per period. Test mode spends nothing so it's exempt.
                gate_ok, gate_reason = True, ""
                if not test_mode:
                    tier = _get_user_tier(user_id)
                    _, videos_used = _get_usage_counts(user_id)
                    video_limit = _video_limit_for(user_id)
                    gate_ok, gate_reason = sj.video_access(tier, videos_used, video_limit)
                if not gate_ok:
                    yield f"data: {json.dumps({'stage': 'clips', 'status': 'denied', 'message': gate_reason})}\n\n"
                else:
                    # Budget is checked per clip (each clip is one paid generation).
                    afford, est, remaining = (True, 0.0, sj.remaining_budget()) if test_mode else sj.can_afford(n_clips)
                    if not afford:
                        msg = (f"This needs about ${est:.2f} but only ${remaining:.2f} of the "
                               f"video budget is left. Try Test Mode or a shorter video.")
                        yield f"data: {json.dumps({'stage': 'clips', 'status': 'budget', 'message': msg, 'est_cost_usd': est, 'remaining_budget_usd': remaining})}\n\n"
                    elif n_clips <= 1:
                        # Fits in one clip (<= the model's 15s cap): ONE real
                        # Alibaba generation, shown as-is — no assembly, no cards.
                        one_prompt = studio.single_video_prompt(
                            idea, script, scenes, sheet_text=sheet_text, look=look,
                            notes=fold_notes(), duration=per_clip_seconds)
                        job = sj.new_single_video_job(
                            user_id, prompt=one_prompt, duration=per_clip_seconds,
                            mode=gen_mode, image_ref=reference_image, test_mode=test_mode,
                            logline=saved.get("logline", ""),
                            title=(saved.get("logline") or "Your video"),
                            charge_usd=(0.0 if test_mode else sj.cost_per_clip()))
                        sj.launch(job["_id"])
                        cost = sj.public_view(job).get("cost", {})
                        yield f"data: {json.dumps({'stage': 'clips', 'status': 'queued', 'job_id': job['_id'], 'total': 1, 'single_video': True, 'test_mode': test_mode, 'video_mode': gen_mode, 'duration': per_clip_seconds, 'cost': cost})}\n\n"
                    else:
                        # Longer than one clip: generate N clips of per_clip_seconds
                        # each and join them with the assembly engine into ONE
                        # continuous video — NO title cards between shots (cards={}).
                        frame_sources = ({s["number"]: reference_image for s in scenes}
                                         if (reference_image and gen_mode == "i2v") else {})
                        job = sj.new_job(
                            user_id, scenes, frame_sources, target_clips=n_clips,
                            per_clip=per_clip_seconds, test_mode=test_mode,
                            notes=fold_notes(), mode=gen_mode, sheet_text=sheet_text,
                            look=look, cards={},  # clean continuous cut, no cards
                            logline=saved.get("logline", ""), beats=[])
                        sj.launch(job["_id"])
                        cost = sj.public_view(job).get("cost", {})
                        yield f"data: {json.dumps({'stage': 'clips', 'status': 'queued', 'job_id': job['_id'], 'total': len(job['clips']), 'single_video': False, 'clip_seconds': per_clip_seconds, 'test_mode': test_mode, 'video_mode': gen_mode, 'duration': target_duration, 'cost': cost})}\n\n"

            yield f"data: {json.dumps({'done': True})}\n\n"

        except Exception as exc:
            print(f"[STUDIO] pipeline crashed: {exc}")
            yield f"data: {json.dumps({'error': 'The Studio run failed unexpectedly.'})}\n\n"
            yield f"data: {json.dumps({'done': True})}\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@app.route("/api/media/presign", methods=["POST"])
def api_media_presign():
    """Issue a presigned PUT URL so large media (long videos) can upload
    directly to Cloudflare R2 without hitting Flask/proxy body size caps.

    Body: {"filename": "...", "content_type": "video/mp4", "media_type": "video"}
    Returns: {"key": ..., "upload_url": ..., "local_path": ...}
    The browser uploads raw bytes with PUT, then calls /api/media/ingest.
    """
    try:
        user_id, error = _require_login()
        if error:
            return error
        data = request.get_json(silent=True) or {}
        filename = str(data.get("filename") or "upload.bin").strip()
        filename = os.path.basename(filename).replace('"', "").replace("\n", "")[:180] or "upload.bin"
        media_type = str(data.get("media_type") or "video").strip().lower()
        if media_type not in ("image", "video", "audio"):
            media_type = "video"
        content_type = str(data.get("content_type") or "application/octet-stream").strip()[:120]
        from core import r2_storage
        if not r2_storage.available():
            return jsonify({"status": "error", "message": "Direct upload storage is not configured."}), 503
        subdir = {"image": "images", "video": "videos", "audio": "audio"}[media_type]
        key = r2_storage.key_for(user_id, subdir, f"{uuid.uuid4().hex}_{filename}")
        upload_url = r2_storage.presigned_put_url(key, content_type, expires=3600)
        local_path = f"/static/media/users/{user_id}/{subdir}/{os.path.basename(key)}"
        return jsonify({
            "status": "success",
            "key": key,
            "upload_url": upload_url,
            "local_path": local_path,
            "content_type": content_type,
        })
    except Exception as exc:
        print(f"[MEDIA] presign failed: {exc}")
        return jsonify({"status": "error", "message": "Could not prepare direct upload."}), 500


@app.route("/api/media/ingest", methods=["POST"])
def api_media_ingest():
    """Register an object uploaded through /api/media/presign as normal media."""
    try:
        user_id, error = _require_login()
        if error:
            return error
        data = request.get_json(silent=True) or {}
        key = str(data.get("key") or "").strip()
        expected_prefix = f"users/{user_id}/"
        if not key or not key.startswith(expected_prefix):
            return jsonify({"status": "error", "message": "Invalid upload key."}), 400
        from core import r2_storage
        if not r2_storage.available() or not r2_storage.object_exists(key):
            return jsonify({"status": "error", "message": "Uploaded object was not found."}), 400
        media = get_media_manager(user_id)
        filename = os.path.basename(key)
        subdir = key.split("/")[-2] if "/" in key else "videos"
        local_path = f"/static/media/users/{user_id}/{subdir}/{filename}"
        media_type = "image" if subdir == "images" else ("audio" if subdir == "audio" else "video")
        record = {
            "media_id": uuid.uuid4().hex,
            "type": media_type,
            "prompt": str(data.get("prompt") or ""),
            "provider": "direct-upload",
            "local_path": local_path,
            "r2_key": key,
            "storage": "r2",
            "chat_id": str(data.get("chat_id") or ""),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "file_size": int(r2_storage.object_size(key) or 0),
        }
        media._save_metadata(record)
        return jsonify({
            "status": "success",
            "media_id": record["media_id"],
            "r2_key": key,
            "local_path": local_path,
            "url": _public_media_url(local_path),
        })
    except Exception as exc:
        print(f"[MEDIA] ingest failed: {exc}")
        return jsonify({"status": "error", "message": "Could not register uploaded media."}), 500


@app.route("/api/media/images", methods=["GET"])
def api_media_images():
    """List user's images with optional search and pagination."""
    user_id, error = _require_login()
    if error:
        return error

    search = str(request.args.get("search") or "").strip()
    chat_id = str(request.args.get("chat_id") or "").strip()
    limit = min(int(request.args.get("limit") or 50), 200)
    offset = max(int(request.args.get("offset") or 0), 0)

    mgr = get_media_manager(user_id)
    images = mgr.list_images(chat_id=chat_id, search=search, limit=limit, offset=offset)
    total = mgr.count_images(chat_id=chat_id)
    return jsonify({"status": "success", "images": images, "total": total})


@app.route("/api/media/videos", methods=["GET"])
def api_media_videos():
    """List user's videos with optional search and pagination."""
    user_id, error = _require_login()
    if error:
        return error

    search = str(request.args.get("search") or "").strip()
    chat_id = str(request.args.get("chat_id") or "").strip()
    limit = min(int(request.args.get("limit") or 50), 200)
    offset = max(int(request.args.get("offset") or 0), 0)

    mgr = get_media_manager(user_id)
    videos = mgr.list_videos(chat_id=chat_id, search=search, limit=limit, offset=offset)
    total = mgr.count_videos(chat_id=chat_id)
    return jsonify({"status": "success", "videos": videos, "total": total})


@app.route("/api/media/<media_id>", methods=["GET"])
def api_media_detail(media_id):
    """Get a single media record."""
    user_id, error = _require_login()
    if error:
        return error

    mgr = get_media_manager(user_id)
    record = mgr.get_media(media_id)
    if not record:
        return jsonify({"status": "error", "message": "Media not found"}), 404
    return jsonify({"status": "success", "media": record})


@app.route("/api/media/<media_id>", methods=["DELETE"])
def api_media_delete(media_id):
    """Delete a media item."""
    user_id, error = _require_login()
    if error:
        return error

    mgr = get_media_manager(user_id)
    deleted = mgr.delete_media(media_id)
    if not deleted:
        return jsonify({"status": "error", "message": "Media not found"}), 404
    return jsonify({"status": "success", "message": "Media deleted"})


@app.route("/static/media/users/<user_id>/<path:subpath>")
def serve_user_media(user_id, subpath):
    """Serve user media.

    Primary path: 302-redirect the browser to a short-lived R2 presigned URL, so
    the bytes stream straight from Cloudflare and Flask never loads the file into
    memory (loading whole GridFS videos into RAM here is what crashed Render).
    The bucket stays private; only the signed, expiring link is handed out.

    GridFS remains a fallback for any file not yet migrated to R2 (emptied once
    the batch migration completes); local disk is the last resort for dev.
    """
    from core import r2_storage

    filename = subpath.rsplit("/", 1)[-1]

    if r2_storage.available():
        key = r2_storage.key_for_subpath(user_id, subpath)
        try:
            if r2_storage.object_exists(key):
                return redirect(r2_storage.presigned_url(key, expires=3600), code=302)
        except Exception as exc:
            print(f"[MEDIA] R2 presign failed for {key}, falling back: {exc}")

    db = get_db()
    if db is not None:
        try:
            import gridfs

            bucket = gridfs.GridFSBucket(db)
            grid_out = bucket.open_download_stream_by_name(filename)
            data = grid_out.read()
            content_type = (grid_out.metadata or {}).get("content_type") or "application/octet-stream"
            return Response(data, mimetype=content_type)
        except Exception as exc:
            print(f"[MEDIA] GridFS serve miss for {filename}, falling back to local disk: {exc}")

    media_dir = PROJECT_ROOT / "memory_data" / "users" / user_id / "media"
    return send_from_directory(str(media_dir), subpath)


# ── Static frontend serving (same-origin, eliminates CORS) ──────────────


@app.route("/")
def serve_index():
    return send_from_directory(str(PROJECT_ROOT), "index.html")


@app.route("/<path:path>")
def serve_frontend_assets(path):
    allowed_files = ["manifest.json", "sw.js", "phone-studio.html", "jpj.txt", "favicon.ico"]

    if path in allowed_files or path.startswith("static/"):
        import os as _os
        resolved = _os.path.normpath(_os.path.join(str(PROJECT_ROOT), path))
        print(f"[TRACE STATIC] Requested: /{path}")
        print(f"[TRACE STATIC] send_from_directory('{PROJECT_ROOT}', '{path}')")
        print(f"[TRACE STATIC] resolved absolute: {_os.path.abspath(resolved)}")
        print(f"[TRACE STATIC] exists: {_os.path.exists(resolved)}")
        print(f"[TRACE STATIC] app.root_path: {app.root_path}")
        print(f"[TRACE STATIC] CWD: {_os.getcwd()}")
        print(f"[TRACE STATIC] app.static_folder: {app.static_folder}")
        print(f"[TRACE STATIC] CAUGHT-BY-CATCHALL: {path}")
        if not _os.path.exists(resolved):
            print(f"[TRACE STATIC] FILE DOES NOT EXIST at resolved path: {resolved}")
        resp = send_from_directory(str(PROJECT_ROOT), path)
        print(f"[TRACE STATIC] Response type: {type(resp).__name__}")
        try:
            print(f"[TRACE STATIC] Response status: {resp.status_code}")
        except Exception:
            pass
        return resp

    # Security scanners and crawlers probe for forged paths like index.php,
    # .git, .env or .sql. Returning the SPA shell for those creates soft 404s
    # that hurt SEO and can confuse crawlers, so reject them outright.
    _lower = path.lower()
    if any(_lower.endswith(ext) for ext in (".php", ".aspx", ".asp", ".jsp", ".cgi", ".pl", ".env", ".git", ".bak", ".sql", ".pem", ".sh")):
        return Response("Not Found", status=404)

    print(f"[TRACE STATIC] SPA fallback for: /{path}")
    return send_from_directory(str(PROJECT_ROOT), "index.html")


# ── SEO: robots.txt, sitemap.xml, server-rendered marketing pages ─────────
# Every public page is registered from the same core.seo.PUBLIC_PAGES registry
# that generates sitemap.xml, so routes and the sitemap can never drift out of
# sync. Adding a page = add one entry to PUBLIC_PAGES + one template.

@app.route("/robots.txt", methods=["GET"])
def seo_robots_txt():
    return Response(
        seo_robots_body(),
        mimetype="text/plain",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.route("/sitemap.xml", methods=["GET"])
def seo_sitemap_xml():
    return Response(
        seo_sitemap_body(),
        mimetype="application/xml",
        headers={"Cache-Control": "public, max-age=3600"},
    )


def _make_page_view(page_key: str):
    def _view():
        return seo_render_page(page_key)
    _view.__name__ = f"page_{page_key}"
    return _view


for _seo_page in SEO_PAGE_REGISTRY:
    if _seo_page.get("template"):
        app.add_url_rule(
            _seo_page["path"],
            endpoint=f"seo_page_{_seo_page['key']}",
            view_func=_make_page_view(_seo_page["key"]),
        )

# Legacy/alternate URLs 301 to their canonical page (no duplicate content).
for _alias_path, _target_path in SEO_URL_ALIASES.items():
    app.add_url_rule(
        _alias_path,
        endpoint=f"seo_alias_{_target_path.strip('/')}",
        view_func=lambda _t=_target_path: redirect(_t, code=301),
    )


# ── AI Builder ──────────────────────────────────────────────────────────────
# Engine: the OpenCode API (OpenCode Zen). Every call is made server-side; the
# key is read from OPENCODE_API_KEY only and never reaches the browser. The
# frontend talks exclusively to these /api/ai-builder/* routes.

def _ai_builder_sse(events):
    """Wrap an event-dict generator as a Server-Sent Events response."""
    def _gen():
        for ev in events:
            yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"
    return Response(
        stream_with_context(_gen()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


def _ai_builder_project(user_id: str, pid: str):
    proj = ai_builder.resolve_project(user_id, pid)
    if proj is None:
        return None
    return proj


@app.route("/api/ai-builder/status", methods=["GET"])
def ai_builder_status():
    user_id, error = _require_login()
    if error:
        return error
    # Developer Mode reveals the real provider model ids. It is gated to the
    # creator account so normal users can NEVER see provider names — the UI only
    # shows ValleyMind Builder branding.
    is_creator = _is_creator(_current_auth().get("email", ""))
    dev = is_creator and str(request.args.get("dev", "")).strip().lower() in ("1", "true", "yes")
    resp = {
        "status": "success",
        "configured": ai_builder.configured(),
        "is_creator": is_creator,
        "builders": ai_builder.builder_options(dev=dev) if ai_builder.configured() else [],
        "default_builder": ai_builder.DEFAULT_BUILDER_ID,
        "dev": dev,
    }
    if dev:
        resp["models"] = ai_builder.available_models()
        resp["unmapped_free"] = ai_builder.unmapped_free_models()
    return jsonify(resp)


@app.route("/api/ai-builder/clarify", methods=["POST"])
def ai_builder_clarify():
    user_id, error = _require_login()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    message = str(data.get("message") or "").strip()
    if not message:
        return jsonify({"status": "error", "message": "A project description is required"}), 400
    project_type = str(data.get("project_type") or "website").strip()[:40]
    attachments, attach_err = ai_builder.validate_attachments(data.get("attachments"))
    if attach_err:
        return jsonify({"status": "error", "message": attach_err}), 400
    model = ai_builder.plan_model()
    if not ai_builder.configured():
        return jsonify({"status": "error", "message": "AI Builder is not configured on the server"}), 503
    return _ai_builder_sse(ai_builder.clarify_generator(model, message, project_type, attachments=attachments))


@app.route("/api/ai-builder/plan", methods=["POST"])
def ai_builder_plan():
    user_id, error = _require_login()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    message = str(data.get("message") or "").strip()
    if not message:
        return jsonify({"status": "error", "message": "A project description is required"}), 400
    project_type = str(data.get("project_type") or "website").strip()[:40]
    answers = data.get("answers")
    attachments, attach_err = ai_builder.validate_attachments(data.get("attachments"))
    if attach_err:
        return jsonify({"status": "error", "message": attach_err}), 400
    model = ai_builder.plan_model()
    if not ai_builder.configured():
        return jsonify({"status": "error", "message": "AI Builder is not configured on the server"}), 503
    return _ai_builder_sse(ai_builder.plan_generator(model, message, project_type, answers, attachments=attachments))


@app.route("/api/ai-builder/build", methods=["POST"])
def ai_builder_build():
    user_id, error = _require_login()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    spec = data.get("spec")
    if not isinstance(spec, dict):
        return jsonify({"status": "error", "message": "An approved project spec is required"}), 400
    if not ai_builder.configured():
        return jsonify({"status": "error", "message": "AI Builder is not configured on the server"}), 503
    # The UI sends a branded builder id (e.g. "vmb5"); the build engine resolves
    # it and, on provider failure, fails over across the ranked tiers on its own.
    # A raw `model` override is honored only for the creator (Developer Mode).
    builder_id = str(data.get("builder") or "").strip()
    raw = str(data.get("model") or "").strip()
    is_creator = _is_creator(_current_auth().get("email", ""))
    override = raw if (is_creator and raw in set(ai_builder.available_models())) else None
    return _ai_builder_sse(
        ai_builder.build_generator(user_id, spec, builder_id=builder_id, model=override))


@app.route("/api/ai-builder/projects/<pid>/resume", methods=["POST"])
def ai_builder_resume(pid):
    """Resume a paused/interrupted build — regenerates only the missing files."""
    user_id, error = _require_login()
    if error:
        return error
    if not ai_builder.configured():
        return jsonify({"status": "error", "message": "AI Builder is not configured on the server"}), 503
    if ai_builder.resolve_project(user_id, pid) is None:
        return jsonify({"status": "error", "message": "Project not found"}), 404
    data = request.get_json(silent=True) or {}
    builder_id = str(data.get("builder") or "").strip()
    return _ai_builder_sse(ai_builder.resume_generator(user_id, pid, builder_id=builder_id))


@app.route("/api/ai-builder/health", methods=["GET"])
def ai_builder_health():
    """Live Builder-model health (availability, success rate, latency, failovers).
    Creator-only — foundation for the Creator Dashboard + notifications."""
    user_id, error = _require_login()
    if error:
        return error
    if not _is_creator(_current_auth().get("email", "")):
        return jsonify({"status": "error", "message": "Not authorized"}), 403
    return jsonify({
        "status": "success",
        "health": ai_builder.health_snapshot(),
        "unmapped_free": ai_builder.unmapped_free_models(),
    })


@app.route("/api/creator/dashboard", methods=["GET"])
def creator_dashboard():
    """Creator-only analytics: live users, daily stats, AI usage, builder stats
    and system health. Every section degrades gracefully to null if unavailable."""
    user_id, error = _require_login()
    if error:
        return error
    if not _is_creator(_current_auth().get("email", "")):
        return jsonify({"status": "error", "message": "Not authorized"}), 403

    now = datetime.now(timezone.utc)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    online_cut = now - timedelta(minutes=10)
    day_cut = now - timedelta(hours=24)

    def _count(coll, q):
        try:
            return coll.count_documents(q) if coll is not None else None
        except Exception:
            return None

    users, chats = users_collection(), chats_collection()

    # Live + user counts
    online_users = None
    active_24h = None
    try:
        if chats is not None:
            online_users = len(chats.distinct("user_id", {"last_activity": {"$gte": online_cut}}))
            active_24h = len(chats.distinct("user_id", {"last_activity": {"$gte": day_cut}}))
    except Exception:
        pass
    users_block = {
        "total": _count(users, {}),
        "new_today": _count(users, {"created_at": {"$gte": today}}),
        "active_24h": active_24h,
    }
    chats_block = {
        "total": _count(chats, {}),
        "today": _count(chats, {"created_at": {"$gte": today}}),
        "active_now": _count(chats, {"last_activity": {"$gte": online_cut}}),
    }

    # AI usage — summed across per-user usage docs
    usage_block = {"images": None, "videos": None, "analyses": None}
    try:
        uc = usage_collection()
        if uc is not None:
            agg = list(uc.aggregate([{"$group": {"_id": None,
                "images": {"$sum": "$images"}, "videos": {"$sum": "$videos"},
                "analyses": {"$sum": "$analyses"}}}]))
            if agg:
                usage_block = {k: int(agg[0].get(k, 0) or 0) for k in ("images", "videos", "analyses")}
    except Exception:
        pass

    # Builder stats + per-tier health
    builder_stats = ai_builder.build_stats_snapshot()
    builder_stats["active_sessions"] = ai_builder.active_builds()

    # System health (psutil optional; DB/R2/jobs best-effort)
    system = {}
    try:
        import psutil
        vm = psutil.virtual_memory()
        system.update({
            "cpu_percent": psutil.cpu_percent(interval=0.2),
            "memory_percent": vm.percent,
            "memory_used_mb": round(vm.used / 1e6),
            "memory_total_mb": round(vm.total / 1e6),
            "disk_percent": psutil.disk_usage(os.getcwd()).percent,
        })
    except Exception as exc:
        system["metrics"] = "unavailable (" + str(exc)[:50] + ")"
    try:
        db = get_db()
        if db is not None:
            db.command("ping")
            system["database"] = "up"
            try:
                st = db.command("dbStats")
                system["db_storage_mb"] = round((st.get("dataSize", 0) + st.get("indexSize", 0)) / 1e6, 1)
            except Exception:
                pass
        else:
            system["database"] = "ephemeral fallback (no MONGODB_URI)"
    except Exception:
        system["database"] = "down"
    try:
        from core import r2_storage
        system["storage_r2"] = "up" if r2_storage.available() else "unavailable"
    except Exception:
        system["storage_r2"] = "unknown"
    try:
        from core.db import studio_jobs_collection
        jc = studio_jobs_collection()
        if jc is not None:
            system["active_jobs"] = jc.count_documents(
                {"status": {"$in": ["running", "processing", "queued", "pending", "in_progress"]}})
    except Exception:
        pass

    return jsonify({
        "status": "success",
        "generated_at": now.isoformat(),
        "live": {
            "online_users": online_users,
            "active_builder_sessions": ai_builder.active_builds(),
            "active_chats": chats_block["active_now"],
        },
        "users": users_block,
        "chats": chats_block,
        "usage": usage_block,
        "builders": {
            "stats": builder_stats,
            "health": ai_builder.health_snapshot(),
            "unmapped_free": ai_builder.unmapped_free_models(),
        },
        "system": system,
    })


@app.route("/api/video/quota", methods=["GET"])
def video_quota_get():
    """Creator-only read of the ACTIVE video limit (what normal paid users get)
    plus the authoritative env maximum. Normal users get 403 — the quota control
    is a creator tool, and even the values are not exposed to them."""
    user_id, error = _require_login()
    if error:
        return error
    if not _is_creator(_current_auth().get("email", "")):
        return jsonify({"status": "error", "message": "Not authorized"}), 403
    return jsonify({
        "status": "success",
        "active_limit": _video_active_limit(),
        "env_max": _video_env_max(),
    })


@app.route("/api/video/quota", methods=["POST"])
def video_quota_set():
    """Creator-only: change the ACTIVE video limit (50/100/200). Persisted in the
    app_config doc and clamped to the VIDEO_GENERATION_LIMIT env max, so it takes
    effect immediately and never exceeds the Render-declared ceiling."""
    user_id, error = _require_login()
    if error:
        return error
    if not _is_creator(_current_auth().get("email", "")):
        return jsonify({"status": "error", "message": "Not authorized"}), 403
    data = request.get_json(silent=True) or {}
    try:
        new_limit = int(data.get("limit") or 0)
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "limit must be a number"}), 400
    env_max = _video_env_max()
    if new_limit not in (50, 100, 200):
        return jsonify({"status": "error", "message": "limit must be 50, 100 or 200"}), 400
    if new_limit > env_max:
        return jsonify({
            "status": "error",
            "message": f"limit cannot exceed the environment maximum of {env_max}",
        }), 400
    try:
        coll = app_config_collection()
        if coll is not None:
            coll.update_one(
                {"_id": "video_config"},
                {"$set": {"active_limit": new_limit, "updated_at": datetime.now(timezone.utc).isoformat()}},
                upsert=True,
            )
        else:
            # No Mongo (ephemeral fallback): reflect the value in-process so it
            # still takes effect now; it resets on restart, exactly like the rest
            # of the ephemeral fallback tier.
            os.environ["_VIDEO_ACTIVE_LIMIT_OVERRIDE"] = str(new_limit)
    except Exception as exc:
        print(f"[VIDEO] active limit write failed: {exc}")
    return jsonify({
        "status": "success",
        "active_limit": _video_active_limit(),
        "env_max": env_max,
    })


@app.route("/api/ai-builder/projects", methods=["GET"])
def ai_builder_projects():
    user_id, error = _require_login()
    if error:
        return error
    return jsonify({"status": "success", "projects": ai_builder.list_user_projects(user_id)})


@app.route("/api/ai-builder/projects/<pid>", methods=["GET"])
def ai_builder_project_detail(pid):
    user_id, error = _require_login()
    if error:
        return error
    proj = _ai_builder_project(user_id, pid)
    if proj is None:
        return jsonify({"status": "error", "message": "Project not found"}), 404
    return jsonify({
        "status": "success",
        "project": {
            "id": proj.name,
            "meta": ai_builder.project_meta(proj),
            "tree": ai_builder.build_tree(proj),
        },
    })


@app.route("/api/ai-builder/projects/<pid>/file", methods=["GET"])
def ai_builder_project_file(pid):
    user_id, error = _require_login()
    if error:
        return error
    proj = _ai_builder_project(user_id, pid)
    if proj is None:
        return jsonify({"status": "error", "message": "Project not found"}), 404
    rel = request.args.get("path", "")
    try:
        target = ai_builder._safe_target(proj, rel)
    except ValueError:
        return jsonify({"status": "error", "message": "Invalid file path"}), 400
    if not target.is_file():
        return jsonify({"status": "error", "message": "File not found"}), 404
    try:
        content = target.read_text(encoding="utf-8")
    except Exception as exc:
        return jsonify({"status": "error", "message": f"Could not read file: {exc}"}), 500
    return jsonify({
        "status": "success",
        "path": target.relative_to(proj).as_posix(),
        "size": target.stat().st_size,
        "content": content,
    })


@app.route("/api/ai-builder/projects/<pid>/download", methods=["GET"])
def ai_builder_project_download(pid):
    user_id, error = _require_login()
    if error:
        return error
    proj = _ai_builder_project(user_id, pid)
    if proj is None:
        return jsonify({"status": "error", "message": "Project not found"}), 404
    meta = ai_builder.project_meta(proj)
    name = re.sub(r"[^A-Za-z0-9_\-]+", "-", str(meta.get("name") or proj.name)).strip("-") or "project"
    try:
        payload = ai_builder.zip_project_bytes(proj)
    except Exception as exc:
        return jsonify({"status": "error", "message": f"Could not zip project: {exc}"}), 500
    return Response(
        payload,
        mimetype="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}.zip"',
            "Content-Length": str(len(payload)),
        },
    )


@app.route("/api/ai-builder/projects/<pid>/preview/")
@app.route("/api/ai-builder/projects/<pid>/preview/<path:subpath>")
def ai_builder_project_preview(pid, subpath=""):
    """Serve generated static files so the project can be previewed in an iframe."""
    user_id, error = _require_login()
    if error:
        return error
    proj = _ai_builder_project(user_id, pid)
    if proj is None:
        return ("Project not found", 404)
    root = proj.resolve()
    target = (root / subpath).resolve() if subpath else root
    if not target.is_relative_to(root):
        return ("Not found", 404)
    if target.is_dir():
        target = target / "index.html"
    if not target.is_file():
        return ("Not found", 404)
    rel = target.relative_to(root).as_posix()
    return send_from_directory(str(root), rel)


@app.route("/api/ai-builder/projects/<pid>", methods=["DELETE"])
def ai_builder_project_delete(pid):
    user_id, error = _require_login()
    if error:
        return error
    proj = _ai_builder_project(user_id, pid)
    if proj is None:
        return jsonify({"status": "error", "message": "Project not found"}), 404
    import shutil as _shutil
    try:
        _shutil.rmtree(str(proj), ignore_errors=True)
    except Exception as exc:
        return jsonify({"status": "error", "message": f"Could not delete project: {exc}"}), 500
    return jsonify({"status": "success"})



# ── Template Library API ───────────────────────────────────────────────────

_template_render_locks: dict = {}
_template_render_locks_guard = Lock()


def _template_render_lock(pid: str) -> Lock:
    with _template_render_locks_guard:
        return _template_render_locks.setdefault(pid, Lock())


def _template_launch_render(user_id: str, pid: str) -> None:
    lock = _template_render_lock(pid)
    if not lock.acquire(blocking=False):
        return

    def _run():
        try:
            tr.render_project(user_id, pid)
        except Exception as exc:
            proj = tpllib.get_project(user_id, pid)
            if proj:
                proj["status"] = "failed"
                proj["error"] = str(exc)[:400]
                tpllib.save_project(user_id, pid, proj)
        finally:
            try:
                lock.release()
            except Exception:
                pass

    Thread(target=_run, daemon=True, name=f"tmpl-{pid[:8]}").start()


@app.route("/api/templates/categories", methods=["GET"])
def api_template_categories():
    user_id, error = _require_login()
    if error:
        return error
    return jsonify({"status": "success", "categories": tpllib.categories()})


@app.route("/api/templates", methods=["GET"])
def api_template_list():
    user_id, error = _require_login()
    if error:
        return error
    category = (request.args.get("category") or "").strip()
    search = (request.args.get("search") or "").strip().lower()
    sort = (request.args.get("sort") or "popular").strip()
    cards = tpllib.list_cards()
    if category and category != "All":
        cards = [c for c in cards if c.get("category") == category]
    if search:
        cards = [c for c in cards if search in str(c.get("name", "")).lower()
                 or search in str(c.get("description", "")).lower()
                 or search in str(c.get("category", "")).lower()]
    if sort == "newest":
        cards.sort(key=lambda c: c.get("id", ""), reverse=True)
    elif sort == "duration":
        cards.sort(key=lambda c: c.get("duration", 0))
    else:
        cards.sort(key=lambda c: c.get("popularity", 0), reverse=True)
    return jsonify({
        "status": "success",
        "count": len(cards),
        "categories": tpllib.categories(),
        "templates": cards,
    })


@app.route("/api/templates/projects", methods=["GET"])
def api_template_projects():
    user_id, error = _require_login()
    if error:
        return error
    return jsonify({"status": "success", "projects": tpllib.list_user_projects(user_id)})


@app.route("/api/templates/<tid>", methods=["GET"])
def api_template_detail(tid):
    user_id, error = _require_login()
    if error:
        return error
    t = tpllib.get_template(tid)
    if t is None:
        return jsonify({"status": "error", "message": "Template not found"}), 404
    view = tpllib.card_view(t)
    view["placeholders"] = t.get("placeholders") or []
    view["timeline"] = t.get("timeline") or []
    view["beat_markers"] = t.get("beat_markers") or []
    view["music"] = t.get("music") or {}
    view["liked"] = user_id in tpllib._stat_for(tid).get("liked_by", [])
    return jsonify({"status": "success", "template": view})


@app.route("/api/templates/<tid>/like", methods=["POST"])
def api_template_like(tid):
    user_id, error = _require_login()
    if error:
        return error
    result = tpllib.toggle_like(tid, user_id)
    if result["count"] == 0:
        return jsonify({"status": "error", "message": "Template not found"}), 404
    return jsonify({"status": "success", **result})


@app.route("/api/templates/<tid>/download", methods=["POST"])
def api_template_download_count(tid):
    user_id, error = _require_login()
    if error:
        return error
    count = tpllib.add_download(tid)
    return jsonify({"status": "success", "count": count})


@app.route("/api/templates/<tid>/use", methods=["POST"])
def api_template_use(tid):
    """Create a per-user project from a template; returns the placeholder form."""
    user_id, error = _require_login()
    if error:
        return error
    project, err = tpllib.create_project(user_id, tid)
    if err:
        return jsonify({"status": "error", "message": err}), 404
    t = tpllib.get_template(tid)
    form = []
    for p in (t.get("placeholders") or []):
        form.append({
            "key": p.get("key", ""),
            "label": p.get("label", p.get("key", "")),
            "type": p.get("type", "text"),
            "required": bool(p.get("required", False)),
            "max_chars": p.get("max_chars", 0),
            "default": p.get("default_value", ""),
            "hint": p.get("hint", ""),
        })
    return jsonify({
        "status": "success",
        "project_id": project["_pid"],
        "name": project.get("name"),
        "aspect_ratio": project.get("aspect_ratio"),
        "duration": t.get("duration"),
        "media_required": t.get("media_required"),
        "form": form,
    })


@app.route("/api/templates/projects/<pid>", methods=["GET"])
def api_template_project(pid):
    user_id, error = _require_login()
    if error:
        return error
    proj = tpllib.get_project(user_id, pid)
    if proj is None:
        return jsonify({"status": "error", "message": "Project not found"}), 404
    return jsonify({"status": "success", "project": tpllib.project_public(user_id, proj)})


@app.route("/api/templates/projects/<pid>/render", methods=["POST"])
def api_template_render(pid):
    """Save placeholder text + uploaded media, then kick off a background render."""
    user_id, error = _require_login()
    if error:
        return error
    proj = tpllib.get_project(user_id, pid)
    if proj is None:
        return jsonify({"status": "error", "message": "Project not found"}), 404
    if proj.get("status") == "rendering":
        return jsonify({"status": "success", "project": tpllib.project_public(user_id, proj)})

    template = tpllib.get_template(proj.get("template_id", ""))
    if template is None:
        return jsonify({"status": "error", "message": "Template not found"}), 404

    placeholders = proj.get("placeholders") or {}
    missing = []
    for p in template.get("placeholders") or []:
        key = p.get("key", "")
        ptype = p.get("type", "text")
        required = bool(p.get("required", False))
        entry = placeholders.get(key) or {}
        if ptype == "text":
            value = (request.form.get(key) or "").strip()
            if required and not value:
                missing.append(p.get("label") or key)
            entry["value"] = value
        else:
            upload = request.files.get(key)
            if upload and upload.filename:
                fname = tpllib.save_project_media(user_id, pid, key, upload)
                entry["file"] = fname
                entry["value"] = upload.filename[:120]
            elif required and not entry.get("file"):
                missing.append(p.get("label") or key)
        placeholders[key] = entry

    if missing:
        return jsonify({"status": "error",
                        "message": f"Missing required placeholders: {', '.join(missing)}"}), 400

    proj["placeholders"] = placeholders
    proj["status"] = "queued"
    proj["progress"] = 0.0
    proj["error"] = ""
    proj["log"] = ["Render queued"]
    tpllib.save_project(user_id, pid, proj)
    _template_launch_render(user_id, pid)
    return jsonify({"status": "success", "project": tpllib.project_public(user_id, proj)})


@app.route("/api/templates/projects/<pid>/media/<path:rel>", methods=["GET"])
def api_template_project_media(pid, rel):
    """Serve a project's uploaded media (safe path resolution)."""
    user_id, error = _require_login()
    if error:
        return error
    proj = tpllib.get_project(user_id, pid)
    if proj is None:
        return ("Project not found", 404)
    try:
        target = tpllib.media_path(user_id, pid, rel)
    except ValueError:
        return ("Not found", 404)
    if not target.is_file():
        return ("Not found", 404)
    return send_from_directory(str(target.parent), target.name)


@app.route("/api/templates/projects/<pid>", methods=["DELETE"])
def api_template_project_delete(pid):
    user_id, error = _require_login()
    if error:
        return error
    if not tpllib.delete_project(user_id, pid):
        return jsonify({"status": "error", "message": "Project not found"}), 404
    return jsonify({"status": "success"})



@app.route("/api/health", methods=["GET", "OPTIONS"])
def api_health():
    """Lightweight liveness probe for the web app and Android WebView.

    Deliberately touches no database, R2 bucket, model or external API: it only
    proves that the Flask process itself is serving requests.
    """
    if request.method == "OPTIONS":
        resp = app.response_class(status=204)
    else:
        resp = jsonify({"status": "ok"})

    # Global flask-cors is intentionally disabled in this deployment, so the
    # health route publishes its own narrow CORS contract.
    origin = request.headers.get("Origin", "")
    resp.headers["Access-Control-Allow-Origin"] = origin or "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Session-Token, Authorization"
    resp.headers["Access-Control-Max-Age"] = "600"
    resp.headers["Vary"] = "Origin"
    return resp


# ── Response middleware: security headers, browser caching, gzip ───────────
# All three run via Flask after_request hooks so every route benefits without
# touching per-route code.

@app.after_request
def _add_security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    return resp


_SEO_PAGE_PATHS = {p["path"] for p in SEO_PAGE_REGISTRY if p.get("template")}


@app.after_request
def _add_cache_headers(resp):
    # Flask 3 ships with SEND_FILE_MAX_AGE_DEFAULT=None, which makes file
    # responses fall back to Werkzeug's default `Cache-Control: no-cache`.
    # We override per URL class so the browser can cache aggressively where
    # it is safe (static assets / marketing pages) and never cache dynamic
    # JSON/SSE/API responses.
    path = request.path
    if path == "/api/health":
        # Connectivity probe: never cached by the browser, proxy or WebView.
        resp.headers["Cache-Control"] = "no-store"
    elif path.startswith("/tts/"):
        # Hash-named, immutable TTS/preview clips: safe for a day. Conditional
        # requests still revalidate via the ETag/Last-Modified set by send_file.
        resp.headers["Cache-Control"] = "public, max-age=86400"
    elif path.startswith("/static/"):
        # Brand images, icons and static assets — safe for a day (Last-Modified
        # + ETag conditional requests still let browsers revalidate after).
        resp.headers["Cache-Control"] = "public, max-age=86400"
    elif path in ("/", "/robots.txt", "/sitemap.xml"):
        # App shell + SEO control files — short public cache.
        resp.headers["Cache-Control"] = "public, max-age=3600"
    elif path in _SEO_PAGE_PATHS:
        # Server-rendered marketing pages — short cache, still always fresh.
        resp.headers["Cache-Control"] = "public, max-age=600"
    else:
        # Every dynamic/API/SSE response must never be cached by proxies.
        resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


# Compressible MIME families (kept conservative — never media/images).
_GZIP_MIME_PREFIXES = (
    "text/",
    "application/json",
    "application/javascript",
    "application/xml",
    "application/ld+json",
    "image/svg+xml",
)
_GZIP_MIN_BYTES = 512

# Whitespace spanning a newline *between* HTML tags. Collapsing it is safe:
# text inside <script>/<style> elements is never between a `>` and `<`, so
# their content is untouched, and inline spacing between words is preserved
# (only newline-separated tag boundaries are joined).
_HTML_WHITESPACE = re.compile(r">\s*[\r\n]\s*<")


@app.after_request
def _compress_response(resp):
    # Minify + gzip in ONE handler. Flask 3 runs after_request hooks in
    # REVERSE registration order, so separate hooks cannot rely on ordering;
    # doing both steps here guarantees minify runs before compression.
    # Streaming responses (SSE chat, media) are passed through untouched.
    # The direct_passthrough check covers stream_with_context() responses;
    # the explicit event-stream check covers the same routes even though they
    # are built with a plain generator (get_data() would raise on those, but
    # we never want to risk buffering a live stream).
    if resp.direct_passthrough or resp.status_code not in (200, 201, 204):
        return resp
    if resp.headers.get("Content-Encoding"):
        return resp  # already compressed downstream — do not touch
    content_type = (resp.headers.get("Content-Type") or "").lower()
    if content_type == "text/event-stream":
        return resp

    # Step 1 — minify server-rendered marketing HTML.
    if content_type.startswith("text/html") and request.path in _SEO_PAGE_PATHS:
        try:
            html = resp.get_data(as_text=True)
        except (RuntimeError, TypeError):
            return resp
        minified = _HTML_WHITESPACE.sub("><", html)
        if len(minified) < len(html):
            resp.set_data(minified.encode("utf-8"))

    # Step 2 — gzip compressible MIME families (never media/images).
    if not content_type.startswith(_GZIP_MIME_PREFIXES):
        return resp
    if "gzip" not in request.headers.get("Accept-Encoding", "").lower():
        return resp
    try:
        body = resp.get_data()
    except (RuntimeError, TypeError):
        return resp
    if len(body) < _GZIP_MIN_BYTES:
        return resp
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=6, mtime=0) as gz:
        gz.write(body)
    encoded = buf.getvalue()
    if len(encoded) >= len(body):
        return resp  # no savings — leave it uncompressed
    resp.set_data(encoded)
    resp.headers["Content-Encoding"] = "gzip"
    resp.headers["Content-Length"] = str(len(encoded))
    resp.headers["Vary"] = "Accept-Encoding"
    resp.headers.pop("ETag", None)
    return resp


# ── Background workers ──────────────────────────────────────────────────────
# Studio assembly watchdog: relaunches any video job whose driver died mid-join
# (a deploy, an OOM, the free instance sleeping) so the run reaches a terminal
# state and the trailer gets saved even if the user closed the browser. Runs
# once per process; safe under gunicorn (idempotent, duplicate launches no-op).
try:
    import core.studio_jobs as _sj_boot
    _sj_boot.start_watchdog()
except Exception as _exc:  # never let a watchdog hiccup stop the app from serving
    print(f"[BOOT] could not start studio assembly watchdog: {_exc}")


# ── Comfy Space keep-alive ──────────────────────────────────────────────────
# HITS the public HF Space /health endpoint every 600s so it never falls
# asleep between image requests. Without this, a cold-start (container boot)
# can take 180–420s on the first POST, blowing past the 180s router budget.
# The thread is a daemon (dies with the process) and swallows every exception
# — a dead network or a renamed endpoint must never take the app down.
def _comfy_space_keepalive():
    import time as _t
    import requests as _r
    url = "https://valentineegbujie-comfy-video-server.hf.space/health"
    while True:
        _t.sleep(600)
        try:
            _r.get(url, timeout=15)
        except Exception:
            pass  # network down, Space renamed, whatever — just keep going


threading.Thread(target=_comfy_space_keepalive, daemon=True).start()


# ── Startup auth migration (runs once per process, idempotent) ──────────────
# Normalizes every account to the unified verification schema: missing/NULL
# email_verified becomes explicit False (never "verified by default"), legacy
# security-question fields are stripped, and the email field mirrors the
# record id. Verified accounts stay verified. Disable locally with
# AUTH_MIGRATION_ENABLED=false.
if os.getenv("AUTH_MIGRATION_ENABLED", "true").strip().lower() != "false":
    # Run off the boot path: connecting to Mongo (serverSelectionTimeoutMS is
    # 10s) and scanning every user record used to happen at import, *before*
    # app.run() could bind the port. On a cold/slow/offline network that pushed
    # startup past the desktop companion's readiness window and surfaced as
    # "backend did not become ready in time". The migration is idempotent, so a
    # daemon thread lets the server start serving immediately and still performs
    # the exact same normalization.
    Thread(
        name="vm-auth-migration",
        target=_run_auth_migration,
        daemon=True,
    ).start()


# ── Startup email diagnostic (runs once per process) ────────────────────────
# Reports whether the Resend transactional/promotional pipeline is configured.
# Offline on purpose (no network call at boot) and never logs secrets — only
# presence/absence flags and the configured sender identity.
def _email_startup_check():
    try:
        from core import email_service
        c = email_service._cfg()
        ok = email_service.available()
        print(f"[MAIL DEBUG] startup check: provider=resend available={ok}")
        print(f"[MAIL DEBUG] startup check: api_key={'set' if c['api_key'] else 'MISSING'} "
              f"sender={c['sender'] or 'MISSING'} reply_to={'set' if c['reply_to'] else 'unset'}")
        if not ok:
            print("[MAIL DEBUG] startup check: EMAIL NOT CONFIGURED — set RESEND_API_KEY and EMAIL_FROM")
    except Exception as exc:
        print(f"[MAIL DEBUG] startup check failed: {type(exc).__name__}: {exc}")

_email_startup_check()
del _email_startup_check


# ── Email diagnostic endpoint (developer-only, protected by internal key) ────
# Usage: GET /internal/email-test?key=<EMAIL_DIAG_KEY>&to=email@example.com
# Checks Resend configuration and optionally sends a real test message.
# Returns JSON with step-by-step results. Never exposes the API key.
_EMAIL_DIAG_KEY = os.getenv("EMAIL_DIAG_KEY", "").strip() or os.getenv("SMTP_DIAG_KEY", "").strip()


@app.route("/internal/email-test", methods=["GET"])
@app.route("/internal/smtp-test", methods=["GET"])  # legacy alias
def email_test_endpoint():
    if not _EMAIL_DIAG_KEY or request.args.get("key") != _EMAIL_DIAG_KEY:
        return jsonify({"status": "error", "message": "Not found"}), 404

    import httpx as _httpx
    from core import email_service
    c = email_service._cfg()
    results = []

    def add(stage, status, detail=""):
        results.append({"stage": stage, "status": status, "detail": detail})

    add("config_available", "PASS" if email_service.available() else "FAIL")
    add("config_api_key", "PASS" if c["api_key"] else "FAIL", "set" if c["api_key"] else "missing")
    add("config_sender", "PASS" if c["sender"] else "FAIL", c["sender"] or "missing")
    add("config_reply_to", "SKIP" if not c["reply_to"] else "PASS", c["reply_to"] or "unset")

    if not email_service.available():
        return jsonify({"status": "error", "message": "Resend not configured — set RESEND_API_KEY and EMAIL_FROM",
                        "results": results}), 200

    # Free-quota gate: never hit Resend (even read-only) when its free allowance
    # is unverified or exhausted.
    from core.cost_control import provider_blocked
    if provider_blocked("resend"):
        add("api_auth", "SKIP", "Resend free quota not verified")
        add("send", "SKIP", "Resend free quota not verified")
        return jsonify({"status": "ok",
                        "message": "Resend free quota not verified — live checks skipped",
                        "results": results}), 200

    # API-key validation against Resend (list verified domains; no mail sent).
    try:
        resp = _httpx.get("https://api.resend.com/domains",
                          headers={"Authorization": f"Bearer {c['api_key']}"},
                          timeout=email_service.RESEND_TOTAL_TIMEOUT)
        if resp.status_code == 200:
            domains = [d.get("name") for d in (resp.json().get("data") or [])]
            add("api_auth", "PASS", f"verified domains: {', '.join(domains) if domains else 'none (sandbox only)'}")
        elif resp.status_code == 401:
            add("api_auth", "FAIL", "unauthorized — check RESEND_API_KEY")
            return jsonify({"status": "error", "message": "Resend rejected the API key", "results": results}), 200
        else:
            add("api_auth", "WARN", f"status={resp.status_code}")
    except Exception as exc:
        add("api_auth", "FAIL", f"{type(exc).__name__}: {exc}")

    # Optional live send
    to_addr = str(request.args.get("to") or "").strip()
    if to_addr:
        html = ("<p>This is a delivery test from ValleyMind-AI via <strong>Resend</strong>.</p>"
                "<p>If you received this, the email pipeline is working.</p>")
        result = email_service.send_email(to_addr,
                                          f"ValleyMind AI — {email_service.BRAND} delivery test",
                                          html, "Delivery test from ValleyMind-AI via Resend.")
        if result.get("success"):
            add("send", "PASS", f"accepted for {to_addr.split('@')[0]}@*** id={result.get('id')}")
        else:
            add("send", "FAIL", f"error={result.get('error')}")
    else:
        add("send", "SKIP", "no recipient — add &to=email to test delivery")

    ok = all(r["status"] in ("PASS", "SKIP") for r in results)
    return jsonify({"status": "success" if ok else "error", "results": results}), 200


# -- VRM companion preview ------------------------------------------------------
# Isolated visual test surface for the ValleyMind VRM + the Hanami .vrma library.
# All page logic, its catalogue and its Three.js/VRM modules live in vrm_preview/.
# The only things reached outside that folder are the two shared read-only assets
# the page must borrow: the existing valleymind.vrm and the Hanami clip library.
#
# Every rule is /vrm-preview-prefixed and Werkzeug ranks static prefixes above the
# project-root catch-all at the top of this file, so nothing existing is shadowed
# and no other ValleyMind surface changes behaviour.
_VRM_PREVIEW_DIR = PROJECT_ROOT / "vrm_preview"
_VRM_PREVIEW_CLIPS = PROJECT_ROOT / "Hanami-main" / "Hanami-main" / "vrma"


@app.route("/vrm-preview")
@app.route("/vrm-preview/")
def vrm_preview_page():
    """Companion animation test page. Stateless: no DB, session or auth."""
    return send_from_directory(str(_VRM_PREVIEW_DIR), "index.html")


@app.route("/vrm-preview/assets/<path:filename>")
def vrm_preview_assets(filename):
    """vrm_preview/'s own files: companion.js, face.js, clips.json, node_modules/."""
    return send_from_directory(str(_VRM_PREVIEW_DIR), filename)


@app.route("/vrm-preview/model")
def vrm_preview_model():
    """The existing valleymind.vrm, streamed in place (never copied or modified)."""
    return send_from_directory(str(PROJECT_ROOT), "valleymind.vrm")


@app.route("/vrm-preview/clips/<path:filename>")
def vrm_preview_clip(filename):
    """Hanami .vrma library, read-only. Path form also serves the extra/ subfolder."""
    return send_from_directory(str(_VRM_PREVIEW_CLIPS), filename)


# ── Windows desktop companion (Electron shell) ───────────────────────────────
# The desktop wrapper loads THIS surface from the same local server, so the
# existing session cookie, /auth/status, /api/cloud/chat, /api/tts and every
# /vrm-preview asset route are reused same-origin — no new AI path, no secrets
# in the frontend. Additive and desktop-only; the browser app is untouched.
_DESKTOP_WEB_DIR = PROJECT_ROOT / "desktop" / "web"


@app.route("/desktop")
@app.route("/desktop/")
def desktop_companion_page():
    """Transparent companion surface for the Electron desktop wrapper."""
    return send_from_directory(str(_DESKTOP_WEB_DIR), "companion.html")


@app.route("/desktop/assets/<path:filename>")
def desktop_companion_asset(filename):
    """The desktop surface's own css/js. (Electron's main.js/preload.js are NOT
    under web/ and are therefore never served over HTTP.)"""
    return send_from_directory(str(_DESKTOP_WEB_DIR), filename)



# ── Chat document upload/extraction (real file content for AI conversation) ──

def _extract_chat_document_text(file_storage, filename: str):
    """Extract text from an uploaded document for chat. Returns (text, warning, fmt).
    Treat extracted content as untrusted reference material (never instructions)."""
    name = (filename or '').strip()
    ext = os.path.splitext(name)[1].lower()
    max_bytes = 15 * 1024 * 1024  # 15 MB safety cap (explicit limit)
    try:
        file_storage.stream.seek(0, os.SEEK_END)
        size = file_storage.stream.tell()
        file_storage.stream.seek(0)
    except Exception:
        size = None
    if size is not None and size > max_bytes:
        raise ValueError(f"File is too large ({round(size/1024/1024,1)} MB). Maximum supported size is 15 MB.")

    data = file_storage.read()
    if not data:
        raise ValueError("The uploaded file is empty.")
    if len(data) > max_bytes:
        raise ValueError(f"File is too large ({round(len(data)/1024/1024,1)} MB). Maximum supported size is 15 MB.")

    warning = ""
    text = ""
    fmt = ext.lstrip('.') or 'unknown'

    # ── Text-like formats ──
    if ext in ('.txt', '.md', '.markdown', '.csv', '.json', '.xml', '.rtf', '.log', '.yaml', '.yml', '.html', '.htm'):
        try:
            text = data.decode('utf-8')
        except Exception:
            try:
                text = data.decode('utf-8', errors='replace')
                warning = "Some characters could not be decoded perfectly; text was read with replacements."
            except Exception:
                raise ValueError("Could not read this text file.")
        if ext in ('.html', '.htm'):
            # lightweight tag stripping for readable text (best-effort, no extra deps)
            try:
                import re as _re
                text = _re.sub(r'<script[\s\S]*?</script>', ' ', text, flags=_re.I)
                text = _re.sub(r'<style[\s\S]*?</style>', ' ', text, flags=_re.I)
                text = _re.sub(r'<br\s*/?>', '\n', text, flags=_re.I)
                text = _re.sub(r'</p>|</div>|</li>|</tr>|</h[1-6]>', '\n', text, flags=_re.I)
                text = _re.sub(r'<[^>]+>', ' ', text)
                text = _re.sub(r'[ \t]+', ' ', text)
                text = _re.sub(r'\n{3,}', '\n\n', text).strip()
            except Exception:
                pass
        if ext == '.csv':
            fmt = 'csv'

    # ── PDF (page-aware extraction when libraries available) ──
    elif ext == '.pdf':
        def _pdf_err_message(exc: Exception, lib_name: str = "") -> str:
            msg = str(exc or "").lower()
            if 'encrypt' in msg or 'password' in msg:
                return "This PDF is encrypted or password-protected. Please provide an unlocked copy."
            if 'eof' in msg or 'stream has ended' in msg or 'malformed' in msg or 'corrupt' in msg or 'invalid' in msg:
                return "This PDF appears to be corrupted or malformed and could not be read."
            return ""
        try:
            import pypdf  # type: ignore
            try:
                reader = pypdf.PdfReader(io.BytesIO(data))
                if getattr(reader, 'is_encrypted', False):
                    try:
                        ok = reader.decrypt("")
                    except Exception:
                        ok = 0
                    if not ok:
                        raise ValueError("This PDF is encrypted or password-protected. Please provide an unlocked copy.")
                parts = []
                total_pages = len(getattr(reader, 'pages', []) or [])
                for idx, page in enumerate(reader.pages, start=1):
                    try:
                        page_text = (page.extract_text() or '').strip()
                    except Exception:
                        page_text = ""
                    if page_text:
                        parts.append(f"--- Page {idx}{' of ' + str(total_pages) if total_pages else ''} ---\n{page_text}")
                    else:
                        parts.append(f"--- Page {idx}{' of ' + str(total_pages) if total_pages else ''} ---\n[No extractable text on this page]")
                text = "\n\n".join(parts).strip()
                if not any((p and '[No extractable text on this page]' not in p) for p in parts):
                    warning = "No extractable text was found. This PDF may be scanned or image-based. OCR is not available in the current environment."
                elif any('[No extractable text on this page]' in p for p in parts):
                    warning = "Some pages had no extractable text (possibly scanned/image content). OCR is not available in the current environment."
            except ValueError:
                raise
            except Exception as e:
                em = _pdf_err_message(e)
                if em:
                    raise ValueError(em)
                raise
        except Exception as e1:
            if isinstance(e1, ValueError) and ("encrypted" in str(e1).lower() or "password-protected" in str(e1).lower() or "corrupted" in str(e1).lower() or "malformed" in str(e1).lower()):
                raise
            try:
                import PyPDF2  # type: ignore
                try:
                    reader = PyPDF2.PdfReader(io.BytesIO(data))
                    if getattr(reader, 'is_encrypted', False):
                        try:
                            ok = reader.decrypt("")
                        except Exception:
                            ok = 0
                        if not ok:
                            raise ValueError("This PDF is encrypted or password-protected. Please provide an unlocked copy.")
                    parts = []
                    total_pages = len(getattr(reader, 'pages', []) or [])
                    for idx, page in enumerate(reader.pages, start=1):
                        try:
                            page_text = (page.extract_text() or '').strip()
                        except Exception:
                            page_text = ""
                        if page_text:
                            parts.append(f"--- Page {idx}{' of ' + str(total_pages) if total_pages else ''} ---\n{page_text}")
                        else:
                            parts.append(f"--- Page {idx}{' of ' + str(total_pages) if total_pages else ''} ---\n[No extractable text on this page]")
                    text = "\n\n".join(parts).strip()
                    if not any((p and '[No extractable text on this page]' not in p) for p in parts):
                        warning = "No extractable text was found. This PDF may be scanned or image-based. OCR is not available in the current environment."
                    elif any('[No extractable text on this page]' in p for p in parts):
                        warning = "Some pages had no extractable text (possibly scanned/image content). OCR is not available in the current environment."
                except ValueError:
                    raise
                except Exception as e:
                    msg = str(e or "").lower()
                    if 'encrypt' in msg or 'password' in msg:
                        raise ValueError("This PDF is encrypted or password-protected. Please provide an unlocked copy.")
                    if 'eof' in msg or 'stream has ended' in msg or 'malformed' in msg or 'corrupt' in msg or 'invalid' in msg:
                        raise ValueError("This PDF appears to be corrupted or malformed and could not be read.")
                    raise
            except Exception as e2:
                if isinstance(e2, ValueError) and ("encrypted" in str(e2).lower() or "password-protected" in str(e2).lower() or "corrupted" in str(e2).lower() or "malformed" in str(e2).lower()):
                    raise
                raise ValueError("PDF extraction is not available in the current server environment. Please upload TXT/MD/CSV/JSON for now, or install a PDF extraction library (e.g. pypdf) on the server.")

    # ── DOCX (paragraphs + basic table structure) ──
    elif ext == '.docx':
        try:
            import docx  # type: ignore
            d = docx.Document(io.BytesIO(data))
            paras = []
            for p in getattr(d, 'paragraphs', []) or []:
                txt = (p.text or '').strip()
                if not txt:
                    continue
                style_name = ""
                try:
                    style_name = (p.style.name or "") if getattr(p, 'style', None) else ""
                except Exception:
                    style_name = ""
                if style_name and style_name.lower().startswith('heading'):
                    paras.append(f"## {txt}")
                else:
                    paras.append(txt)
            # include simple table text with row markers
            for ti, table in enumerate(getattr(d, 'tables', []) or [], start=1):
                paras.append(f"\n[Table {ti}]")
                for row in table.rows:
                    cells = [c.text.strip() for c in row.cells if c.text is not None]
                    if any(c for c in cells):
                        paras.append(' | '.join([c if c else '' for c in cells]))
            text = "\n".join(paras).strip()
        except Exception as e:
            msg = str(e or "").lower()
            if 'corrupt' in msg or 'not a zip' in msg or 'bad zip' in msg or 'package' in msg:
                raise ValueError("This DOCX file appears to be corrupted or unreadable.")
            raise ValueError("DOCX extraction is not available in the current server environment. Please upload TXT/MD/CSV/JSON for now, or install python-docx on the server.")

    # ── XLSX (sheet-aware, bounded) ──
    elif ext == '.xlsx':
        try:
            import openpyxl  # type: ignore
            wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
            parts = []
            for ws in wb.worksheets:
                parts.append(f"# Sheet: {ws.title}")
                rows = 0
                for row in ws.iter_rows(values_only=True):
                    vals = ["" if v is None else str(v) for v in row]
                    if any(v.strip() for v in vals):
                        parts.append("\t".join(vals))
                    rows += 1
                    if rows > 2000:
                        parts.append("[...sheet truncated at 2000 rows...]")
                        break
            text = "\n".join(parts).strip()
        except Exception as e:
            msg = str(e or "").lower()
            if 'encrypt' in msg or 'password' in msg:
                raise ValueError("This XLSX file is encrypted or password-protected and cannot be read.")
            if 'corrupt' in msg or 'not a zip' in msg or 'bad zip' in msg:
                raise ValueError("This XLSX file appears to be corrupted or unreadable.")
            raise ValueError("XLSX extraction is not available in the current server environment. Please upload CSV/TXT for now, or install openpyxl on the server.")

    # ── PPTX (slide-aware) ──
    elif ext == '.pptx':
        try:
            from pptx import Presentation  # type: ignore
            prs = Presentation(io.BytesIO(data))
            parts = []
            for i, slide in enumerate(prs.slides, start=1):
                parts.append(f"# Slide {i}")
                # title first if available
                try:
                    if getattr(slide.shapes, 'title', None) and getattr(slide.shapes.title, 'text', ''):
                        ttitle = slide.shapes.title.text.strip()
                        if ttitle:
                            parts.append(f"## {ttitle}")
                except Exception:
                    pass
                for shape in slide.shapes:
                    if hasattr(shape, 'text') and shape.text:
                        t = shape.text.strip()
                        if t:
                            parts.append(t)
                    # basic table extraction
                    try:
                        if getattr(shape, 'has_table', False) and getattr(shape, 'table', None):
                            tbl = shape.table
                            parts.append("[Table]")
                            for row in tbl.rows:
                                cells = []
                                for cell in row.cells:
                                    cells.append((cell.text or '').strip())
                                if any(c for c in cells):
                                    parts.append(' | '.join(cells))
                    except Exception:
                        pass
            text = "\n".join(parts).strip()
        except Exception as e:
            msg = str(e or "").lower()
            if 'corrupt' in msg or 'not a zip' in msg or 'bad zip' in msg or 'package' in msg:
                raise ValueError("This PPTX file appears to be corrupted or unreadable.")
            raise ValueError("PPTX extraction is not available in the current server environment. Please upload TXT/MD for now, or install python-pptx on the server.")

    elif ext == '.doc':
        raise ValueError("DOC (legacy Word) extraction is not available in the current server environment. Please convert to DOCX, PDF, or TXT and try again.")
    else:
        raise ValueError(f"Unsupported document format: {ext or 'unknown'}. Supported formats: TXT, MD, CSV, JSON, XML, HTML and other text formats; PDF, DOCX, XLSX, PPTX when server extraction libraries are installed.")

    text = (text or '').strip()
    if not text:
        if not warning:
            warning = "No readable text could be extracted from this document. If it is a scanned/image-only file, OCR is not available in the current environment."

    # Bounded context with page-aware preservation where possible (lightweight chunking/truncation).
    max_chars = 120000
    if len(text) > max_chars:
        # Prefer keeping page/slide/sheet markers by truncating at a boundary near limit
        cut = text.rfind('\n--- Page ', 0, max_chars)
        if cut < int(max_chars * 0.6):
            cut = text.rfind('\n# Slide ', 0, max_chars)
        if cut < int(max_chars * 0.6):
            cut = text.rfind('\n# Sheet: ', 0, max_chars)
        if cut < int(max_chars * 0.6):
            cut = max_chars
        kept = text[:cut].rstrip()
        text = kept + "\n\n[Document truncated for chat context due to size. Ask specific questions or refer to sections/pages for best results.]"
        warning = (warning + " " if warning else "") + "Large document was truncated for this chat message (page/section-aware when possible)."

    return text, warning, fmt


@app.route('/api/chat/document/extract', methods=['POST'])
def api_chat_document_extract():
    user_id, error = _require_login()
    if error:
        return error
    try:
        f = request.files.get('file') or request.files.get('document')
        if not f:
            return jsonify({"status": "error", "message": "No file uploaded."}), 400
        filename = (f.filename or 'document').strip()
        text, warning, fmt = _extract_chat_document_text(f, filename)
        return jsonify({
            "status": "success",
            "filename": filename,
            "format": fmt,
            "text": text,
            "warning": warning,
            "chars": len(text or ""),
        })
    except ValueError as e:
        return jsonify({"status": "error", "message": str(e)}), 400
    except Exception as e:
        print(f"[CHAT_DOC_EXTRACT] failed: {e}")
        return jsonify({"status": "error", "message": "Failed to process the document. Please try again."}), 500


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    app.run(host="0.0.0.0", port=port, debug=os.getenv("FLASK_DEBUG", "").lower() == "true")