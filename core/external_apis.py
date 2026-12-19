import json
import os
import re
import threading
from datetime import datetime
from urllib.parse import urljoin, urlparse
import requests

from core.auto_model import get_latest_groq_model
from core.config import get_config
from core.cost_control import (
    BLOCKED_MESSAGE,
    provider_blocked,
    record_error,
    record_success,
)


LIVE_DATA_UNAVAILABLE = "__LIVE_DATA_UNAVAILABLE__"


def _groq_client(api_key, base_url):
    """Build a Groq client on first use.

    ``groq`` pulls in a large pydantic model tree that costs several seconds to
    parse at import time. Importing it lazily keeps that cost out of backend
    boot, which is exactly what the desktop companion's readiness check waits
    on. Behaviour is unchanged: the client is constructed the first time it is
    used.
    """
    from groq import Groq

    return Groq(api_key=api_key, base_url=base_url)

# Per-thread capture of the sources behind the most recent search, so the chat
# layer can surface them in the UI without threading a return value through the
# entire string-based search pipeline. gunicorn runs threaded, so thread-local
# keeps concurrent requests from clobbering each other.
_search_ctx = threading.local()


def _reset_search_sources():
    _search_ctx.sources = []
    _search_ctx.structured_results = []


def _normalized_meta_key(key) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(key or "").lower()).strip("_")


def _safe_metadata_url(value, base_url: str = "") -> str:
    """Normalize a metadata value into an http(s) URL without trusting schemes."""
    text = str(value or "").strip()
    if not text:
        return ""
    if text.startswith("//"):
        text = "https:" + text
    if not re.match(r"^https?://", text, re.IGNORECASE):
        if not base_url:
            return ""
        text = urljoin(base_url, text)
    if not re.match(r"^https?://", text, re.IGNORECASE):
        return ""
    return text


def _extract_result_metadata(result, base_url: str = "") -> dict:
    """Extract logo/icon/image URLs from TinyFish results.

    TinyFish has changed response shapes before, so this looks through the
    result and common metadata containers instead of assuming one fixed key.
    Dedicated logo/icon fields stay separate from the research `image` field.
    """
    meta = {"logo": "", "icon": "", "image": ""}
    if not isinstance(result, dict):
        return meta

    root_url = str(base_url or result.get("final_url") or result.get("url") or "")
    containers = [result]
    for key in ("metadata", "meta", "open_graph", "og", "links", "images"):
        nested = result.get(key)
        if isinstance(nested, dict):
            containers.append(nested)
        elif isinstance(nested, list):
            for item in nested[:5]:
                if isinstance(item, dict):
                    containers.append(item)

    for container in containers:
        for key, value in container.items():
            nk = _normalized_meta_key(key)
            url = _safe_metadata_url(value, root_url)
            if not url:
                continue
            is_iconish = any(token in nk for token in ("favicon", "icon", "logo"))
            if not meta["logo"] and is_iconish:
                meta["logo"] = url
            if not meta["icon"] and any(token in nk for token in ("favicon", "icon")):
                meta["icon"] = url
            is_image = any(token in nk for token in ("image", "thumbnail", "og_image", "twitter_image"))
            if not meta["image"] and is_image and not is_iconish:
                meta["image"] = url

    meta["logo"] = meta["logo"] or meta["icon"]
    return meta


def _record_search_sources(items: list):
    existing = getattr(_search_ctx, "sources", None)
    if existing is None:
        existing = []
        _search_ctx.sources = existing
    seen = {s.get("url") for s in existing}
    for it in items:
        url = it.get("url") or ""
        if not url or url in seen:
            continue
        seen.add(url)
        domain = ""
        try:
            domain = urlparse(url).netloc.replace("www.", "")
        except Exception:
            domain = ""
        meta = _extract_result_metadata(it, url)
        existing.append({
            "title": it.get("title", ""),
            "url": url,
            "domain": domain,
            "site_name": it.get("site_name", ""),
            "snippet": it.get("summary", "")[:400],
            "published": it.get("published", ""),
            "logo": it.get("logo") or meta["logo"],
            "icon": it.get("icon") or meta["icon"] or meta["logo"],
            "image": it.get("image") or meta["image"],
        })


def _record_structured_results(results: list[dict]):
    """Store structured search results alongside the basic source list."""
    existing = getattr(_search_ctx, "structured_results", None)
    if existing is None:
        existing = []
        _search_ctx.structured_results = existing
    existing.extend(results)


def get_last_search_sources() -> list:
    return list(getattr(_search_ctx, "sources", []) or [])


def get_last_structured_results() -> list:
    """Return structured results from the most recent search."""
    return list(getattr(_search_ctx, "structured_results", []) or [])


# "search X for Y" / "check X for Z" / "look on X for W" — directed site search.
_DIRECTED_SEARCH_RE = re.compile(
    r"\b(?:search|check|look(?:\s+(?:on|at|in))?|find(?:\s+on)?)\s+"
    r"(?:on\s+)?([a-z0-9][a-z0-9.\-]*\.[a-z]{2,}|[A-Z][a-zA-Z]+)\s+"
    r"(?:for|about)\s+(.+)",
    re.IGNORECASE,
)

# Bare domain words we can map to real hosts when the user names a site casually.
_KNOWN_SITE_DOMAINS = {
    "wikipedia": "wikipedia.org", "reddit": "reddit.com", "youtube": "youtube.com",
    "bbc": "bbc.com", "cnn": "cnn.com", "github": "github.com",
    "stackoverflow": "stackoverflow.com", "espn": "espn.com", "twitter": "twitter.com",
    "x": "x.com", "amazon": "amazon.com", "imdb": "imdb.com",
}


def parse_directed_search(message: str):
    """Return (site_domain, cleaned_query) if the user targeted a site, else (None, message)."""
    m = _DIRECTED_SEARCH_RE.search(str(message or "").strip())
    if not m:
        return None, message
    site_raw = m.group(1).strip().lower()
    query = m.group(2).strip().rstrip("?.!")
    if "." in site_raw:
        site = site_raw
    else:
        site = _KNOWN_SITE_DOMAINS.get(site_raw)
    if not site:
        return None, message
    return site, query
CURRENT_SEASON = datetime.now().year
PREMIER_LEAGUE_ID = 39

TEAM_ALIASES = {
    "liverpool": {"name": "Liverpool", "id": 40},
    "liverpool fc": {"name": "Liverpool", "id": 40},
    "arsenal": {"name": "Arsenal", "id": 42},
    "chelsea": {"name": "Chelsea", "id": 49},
    "man city": {"name": "Manchester City", "id": 50},
    "manchester city": {"name": "Manchester City", "id": 50},
    "man united": {"name": "Manchester United", "id": 33},
    "manchester united": {"name": "Manchester United", "id": 33},
    "tottenham": {"name": "Tottenham", "id": 47},
    "spurs": {"name": "Tottenham", "id": 47},
}

PLAYER_ALIASES = {
    "salah": "Mohamed Salah",
    "mo salah": "Mohamed Salah",
    "mohamed salah": "Mohamed Salah",
    "chiesa": "Federico Chiesa",
    "federico chiesa": "Federico Chiesa",
}


def _log(message: str):
    print(f"[API] {_safe_error(message)}")


def _safe_error(error) -> str:
    text = str(error)
    text = re.sub(r"([?&](?:apiKey|apikey|key|token)=)[^&\s)]+", r"\1***", text, flags=re.IGNORECASE)
    text = re.sub(r"(x-api-key['\"]?\s*:\s*['\"]?)[^,'\"\s)]+", r"\1***", text, flags=re.IGNORECASE)
    text = re.sub(r"(Authorization['\"]?\s*:\s*['\"]?Bearer\s+)[^,'\"\s)]+", r"\1***", text, flags=re.IGNORECASE)
    return text


def _summarize_with_groq(query: str, context: str, intent: str) -> str:
    config = get_config()
    model = get_latest_groq_model()
    api_key = config.groq_api_key
    if not api_key or not model:
        _log(f"Groq summarization skipped: API key or model missing for intent '{intent}'")
        return ""

    try:
        client = _groq_client(api_key, config.groq_base_url)
        chat_completion = client.chat.completions.create(
            messages=[
                {
                    "role": "system",
                    "content": (
                        """You are Marcus, the ValleyMind-AI character. "
                                                "Summarize the provided context in your natural, warm, and direct voice. "
                                                "NEVER mention any news source names, URLs, or dates. "
                                                "NEVER say "reputable sources" or "you can find". "
                                                "NEVER suggest checking other websites. NEVER say "I recommend checking". NEVER say "for more information". "
                                                "Strictly 3-4 sentences maximum. "
                                                "Speak as Marcus who already knows this information, with confidence, as if he knows everything. "
                                                "Do not suggest where to find more info. "
                                                "If the context is insufficient, state that the information is not currently available or confirmed. "
                                                "End your summary with a natural sentence: 'Want me to go deeper on any of these?'"""                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Original user query: {query}\n"
                        f"Context intent: {intent}\n"
                        f"Information to summarize:\n{context}\n\n"
                        "Summarize this in 3-4 sentences, in Marcus' voice, without mentioning any APIs, backend, URLs, or dates."
                    ),
                },
            ],
            model=model,
            temperature=0.3,
            max_tokens=256,
        )
        summary = chat_completion.choices[0].message.content
        _log(f"Groq summarization successful for intent '{intent}'")
        return summary
    except Exception as exc:
        _log(f"Groq summarization failed for intent '{intent}': {_safe_error(exc)}")
        return ""


def _configured_news_key() -> str:
    config = get_config()
    return (
        os.getenv("NEWS_API_1", "").strip()
        or os.getenv("NEWS_API_KEY", "").strip()
        or os.getenv("API_KEY", "").strip()
        or config.news_api_1
        or config.news_api_key
        or config.api_key
    )


def _configured_news_key_2() -> str:
    config = get_config()
    return (
        os.getenv("NEWS_API_2", "").strip()
        or os.getenv("NEWSCATCHER_API_KEY", "").strip()
        or os.getenv("CURRENTS_API_KEY", "").strip()
        or config.news_api_2
        or config.newscatcher_api_key
        or config.currents_api_key
    )


def _configured_currents_key() -> str:
    config = get_config()
    return (
        os.getenv("CURRENTS_API_KEY", "").strip()
        or config.currents_api_key
        or os.getenv("API_KEY", "").strip()
        or config.api_key
    )


def _configured_newscatcher_key() -> str:
    config = get_config()
    return (
        os.getenv("NEWSCATCHER_API_KEY", "").strip()
        or config.newscatcher_api_key
        or os.getenv("API_KEY", "").strip()
        or config.api_key
    )


def _configured_sports_key() -> str:
    config = get_config()
    return (
        os.getenv("SPORTS_API_KEY", "").strip()
        or os.getenv("API_SPORTS_KEY", "").strip()
        or os.getenv("API_KEY", "").strip()
        or config.sports_api_key
        or config.api_sports_key
        or config.api_key
    )


def _require_sports_key() -> str:
    api_key = _configured_sports_key()
    if not api_key:
        raise RuntimeError("SPORTS_API_KEY is not configured")
    if len(api_key) < 12:
        raise RuntimeError("SPORTS_API_KEY appears invalid")
    return api_key


def _log_sports_response(response=None, data=None):
    if response is not None:
        print("SPORTS_API_STATUS:", response.status_code)
    if data is not None:
        try:
            sample = json.dumps(data, ensure_ascii=True)[:500]
        except TypeError:
            sample = str(data)[:500]
        print("SPORTS_API_DATA:", sample)


def graceful_live_failure(intent: str) -> str:
    if intent == "sports":
        return "Live sports data is unavailable right now, so I cannot verify the current result or fixture."
    if intent == "search":
        return "I'm having trouble looking that up right now. The information might not be currently available, or I could be experiencing a temporary connection issue."
    if intent == "news":
        return "Live news data is unavailable right now, so I cannot verify the latest update."
    return "Live data is unavailable right now, so I cannot verify the current information."


_SELF_REFERENTIAL_RE = re.compile(
    r"\b("
    r"(where|what|when|how|why|who|which)\s+(do|did|does|am|was|will|would|should|can|could)\s+i\b"
    r"|what('s| is| was) my\b"
    r"|(do|did) you (know|remember)\b"
    r"|remind me (what|about|of)\b"
    r"|what (did|have) i (say|said|tell|told|mention)\b"
    r"|about me\b"
    r")",
    re.IGNORECASE,
)


# Short reactions / elaboration asks that continue the current thread. After a
# search, these should draw on what was already found, not trigger a fresh one.
_FOLLOWUP_RE = re.compile(
    r"^\s*(oh+|ah+|wow|nice|cool|great|awesome|interesting|lol|haha|ok(ay)?|"
    r"i see|got it|thanks?|thank you|yeah|yep|yes|no|right|true|makes sense|"
    r"tell me more|go on|continue|more|elaborate|explain( more)?|why\??|how so\??|"
    r"what do you think|really\??|and\?|so\?|hmm+)\s*[.!?]*\s*$",
    re.IGNORECASE,
)

# Reply-writing / composition requests — user wants text generated, not searched
_REPLY_WRITE_RE = re.compile(
    r"\b(write|draft|compose|craft|pen|compose|phrase|word)\b.*"
    r"\b(reply|response|message|email|caption|text|note|letter|tweet|post)\b",
    re.IGNORECASE,
)

# Copy-box requests — user wants text formatted for easy copying
_COPY_BOX_RE = re.compile(
    r"^\s*(copy|copy that|copy this|give me the text|just the text|"
    r"clean (version|copy|text)|format (this|it) for (copy|copying)|"
    r"put that in a (copy|text) box)\s*[.!?]*\s*$",
    re.IGNORECASE,
)


def classify_live_request(message: str, recent_context: str = "") -> str:
    msg = str(message or "")

    # Questions about the user themselves are answered from memory, never the
    # web — short-circuit before any LLM call ("where do I watch football?",
    # "what's my favorite team?").
    if _SELF_REFERENTIAL_RE.search(msg):
        print("[ROUTER AGENT] Self-referential question — memory, not search")
        return "none"

    # Conversational follow-ups / reactions continue the current thread from
    # context — never a fresh search ("oh nice", "tell me more", "why?").
    if _FOLLOWUP_RE.match(msg):
        print("[ROUTER AGENT] Conversational follow-up — no re-search")
        return "none"

    config = get_config()
    model = get_latest_groq_model()
    api_key = config.groq_api_key
    if not api_key or not model:
        _log("LLM classification skipped: API key or model missing")
        return "CHAT"

    SYSTEM_PROMPT = (
        "You classify the user's LATEST message as 'CHAT' or 'SEARCH'.\n\n"
        "Return 'SEARCH' only when the latest message is ASKING FOR external, "
        "time-sensitive information NOT already covered in the recent "
        "conversation: news, current events, sports transfers or scores, "
        "technology updates, recent developments, live facts.\n"
        "Return 'CHAT' for greetings, casual conversation, identity questions, "
        "or static general knowledge.\n\n"
        "CRITICAL RULES:\n"
        "- Personal statements where the user shares something about THEMSELVES "
        "('I watch Liverpool matches at home', 'I work as a nurse') are ALWAYS "
        "'CHAT', even when they mention teams, news topics, or products. "
        "Sharing is not asking.\n"
        "- Questions about the user themselves or earlier conversation "
        "('where do I watch football?', 'what did I tell you about my job?') "
        "are ALWAYS 'CHAT' — answered from memory, not the web.\n"
        "- CONVERSATION CONTINUITY: if a search already happened and the latest "
        "message is reacting to, asking to elaborate on, or discussing what was "
        "JUST found ('tell me more about that', 'what do you think?', 'why did "
        "that happen?'), classify 'CHAT' — the information is already in "
        "context. Only classify 'SEARCH' if the latest message asks for "
        "genuinely NEW live data not already covered above.\n\n"
        "Respond with exactly ONE word: either 'CHAT' or 'SEARCH'. "
        "No punctuation, no extra text."
    )

    user_content = msg
    if recent_context:
        user_content = (
            f"Recent conversation (for continuity — do NOT re-search what's "
            f"already here):\n{recent_context}\n\nLatest message to classify:\n{msg}"
        )

    try:
        client = _groq_client(api_key, config.groq_base_url)
        chat_completion = client.chat.completions.create(
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            model=model,
            temperature=0.1,
            max_tokens=10,
        )
        result = chat_completion.choices[0].message.content.strip().upper()
        print(f"[ROUTER AGENT] Classified user intent as: {result}")
        _log(f"LLM classification result: '{result}'")
        if "SEARCH" in result:
            return "search"
        return "none"
    except Exception as exc:
        _log(f"LLM classification failed, defaulting to CHAT: {_safe_error(exc)}")
        return "none"


def classify_research_intent(message: str, recent_context: str = "") -> dict:
    """Classify user intent with domain awareness for the research pipeline.

    Returns dict with keys:
        intent: "search" | "none"
        domain: "tech" | "news" | "sports" | "science" | "media" | "finance" |
                "politics" | "health" | "education" | "shopping" | "travel" | "general"
        reason: brief explanation
        needs_multi_query: whether this warrants multiple search queries
        freshness: "high" | "medium" | "low"
    """
    msg = str(message or "")

    if _SELF_REFERENTIAL_RE.search(msg):
        return {"intent": "none", "domain": "general", "reason": "self-referential", "needs_multi_query": False, "freshness": "low"}
    if _FOLLOWUP_RE.match(msg):
        return {"intent": "none", "domain": "general", "reason": "follow-up", "needs_multi_query": False, "freshness": "low"}
    if _REPLY_WRITE_RE.search(msg):
        return {"intent": "none", "domain": "general", "reason": "reply-writing", "needs_multi_query": False, "freshness": "low"}
    if _COPY_BOX_RE.match(msg):
        return {"intent": "none", "domain": "general", "reason": "copy-box", "needs_multi_query": False, "freshness": "low"}

    config = get_config()
    model = get_latest_groq_model()
    api_key = config.groq_api_key
    if not api_key or not model:
        _log("Research intent classification skipped: API key or model missing")
        return {"intent": "search", "domain": "general", "reason": "fallback", "needs_multi_query": False, "freshness": "medium"}

    SYSTEM_PROMPT = (
        "Classify the user's message for a research engine.\n"
        "Respond with ONLY a JSON object (no markdown, no explanation):\n"
        '{"intent":"search"|"none","domain":"tech"|"news"|"sports"|"science"|"media"|"finance"|"politics"|"health"|"education"|"shopping"|"travel"|"general",'
        '"reason":"brief reason","needs_multi_query":true|false,'
        '"freshness":"high"|"medium"|"low"}\n\n'
        "Rules:\n"
        "- intent=SEARCH when asking for external/time-sensitive info NOT already in context\n"
        "- intent=CHAT/none for greetings, personal statements, follow-ups on already-found info\n"
        "- domain=tech for APIs, programming, software, hardware, AI, developer tools\n"
        "- domain=news for current events, breaking news, general journalism\n"
        "- domain=sports for scores, transfers, fixtures, standings, player stats\n"
        "- domain=science for research papers, discoveries, academic research\n"
        "- domain=media for movies, TV shows, music, books, games, celebrities\n"
        "- domain=finance for stocks, crypto, markets, investing, banking, economy, GDP\n"
        "- domain=politics for elections, legislation, government policy, diplomacy, politicians\n"
        "- domain=health for diseases, symptoms, treatments, nutrition, fitness, mental health\n"
        "- domain=education for schools, universities, courses, learning, degrees, curricula\n"
        "- domain=shopping for products, prices, reviews, deals, comparisons, where to buy\n"
        "- domain=travel for flights, hotels, destinations, visas, travel guides, tourism\n"
        "- domain=general for anything else requiring current information\n"
        "- needs_multi_query=true when the question is complex, comparative, or needs cross-referencing\n"
        "- freshness=high for 'today', 'latest', 'now', 'current', 'just', 'breaking'\n"
        "- freshness=medium for 'recent', 'this week', 'this month', '2024', '2025', '2026'\n"
        "- freshness=low for general knowledge, historical, 'best', 'top', 'how to'\n"
        "Personal statements ('I watch Liverpool', 'I work as a nurse') are ALWAYS intent=none.\n"
        "Questions about the user themselves are ALWAYS intent=none."
    )

    user_content = msg
    if recent_context:
        user_content = (
            f"Recent conversation:\n{recent_context}\n\nLatest message:\n{msg}"
        )

    try:
        client = _groq_client(api_key, config.groq_base_url)
        chat_completion = client.chat.completions.create(
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            model=model,
            temperature=0.1,
            max_tokens=200,
        )
        raw = chat_completion.choices[0].message.content.strip()
        _log(f"Research intent raw: {raw[:200]}")
        # Extract JSON from response (handle markdown code blocks)
        json_match = re.search(r"\{[^}]+\}", raw)
        if json_match:
            result = json.loads(json_match.group())
            result.setdefault("intent", "none")
            result.setdefault("domain", "general")
            result.setdefault("reason", "")
            result.setdefault("needs_multi_query", False)
            result.setdefault("freshness", "medium")
            print(f"[ROUTER AGENT] Research intent: {result}")
            return result
        # Fallback: check for SEARCH/CHAT in raw text
        if "SEARCH" in raw.upper():
            return {"intent": "search", "domain": "general", "reason": "parsed from text", "needs_multi_query": False, "freshness": "medium"}
        return {"intent": "none", "domain": "general", "reason": "parsed from text", "needs_multi_query": False, "freshness": "low"}
    except Exception as exc:
        _log(f"Research intent classification failed: {_safe_error(exc)}")
        return {"intent": "none", "domain": "general", "reason": "error", "needs_multi_query": False, "freshness": "low"}


def _sports_topic(message: str) -> str:
    text = str(message or "").lower()
    if re.search(r"\b(history|historical|old|past|previous|all[- ]time|career|legend|won in|final in|season \d{4}|19\d{2}|20[0-2]\d)\b", text):
        return "history"
    if re.search(r"\b(table|standings|rankings?)\b", text):
        return "standings"
    if re.search(r"\b(training|train|session|practice)\b", text):
        return "training"
    if re.search(r"\b(injury|injured|return|coming back|fitness|available)\b", text):
        return "injury"
    if re.search(r"\b(replace|replacement|transfer|sign|target|rumour|rumor)\b", text):
        return "transfer"
    if re.search(r"\b(next match|next game|fixture|fixtures|who will play|lineup|line-up|starting)\b", text):
        return "next_match"
    if re.search(r"\b(win|winner|likely|prediction|title|champion|league)\b", text):
        return "prediction"
    if re.search(r"\b(score|result|live)\b", text):
        return "live_score"
    return "general"


def extract_sports_entities(message: str) -> dict:
    text = str(message or "").lower()
    teams = []
    players = []
    competitions = []

    for alias, team in TEAM_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", text):
            teams.append(team)

    for alias, player in PLAYER_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", text):
            players.append(player)

    if re.search(r"\b(premier league|epl|english premier league)\b", text):
        competitions.append({"name": "Premier League", "id": PREMIER_LEAGUE_ID})

    if players and not teams and any(player in {"Mohamed Salah", "Federico Chiesa"} for player in players):
        teams.append(TEAM_ALIASES["liverpool"])

    seen_team_ids = set()
    unique_teams = []
    for team in teams:
        if team["id"] not in seen_team_ids:
            unique_teams.append(team)
            seen_team_ids.add(team["id"])

    return {
        "topic": _sports_topic(message),
        "teams": unique_teams,
        "players": list(dict.fromkeys(players)),
        "competitions": competitions,
    }


_SEARCH_FILLER_RE = re.compile(
    r"^(?:please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|i\s+want\s+(?:to\s+know\s+)?|"
    r"tell\s+me\s+(?:about\s+)?|show\s+me\s+(?:a\s+)?|give\s+me\s+(?:a\s+)?|"
    r"find\s+(?:me\s+)?(?:info(?:rmation)?\s+(?:on|about)\s+)?|search\s+(?:for\s+)?|"
    r"look\s+up\s+|lookup\s+)"
    r"(?P<rest>.+)$",
    re.IGNORECASE,
)
_SEARCH_INTENT_PREFIX_RE = re.compile(
    r"^(?P<verb>list|name|show|give|what(?:'s|\s+is|\s+are|\s+was|\s+were)?|who(?:'s|\s+is|\s+are)?|"
    r"when(?:'s|\s+is|\s+was)?|where(?:'s|\s+is|\s+are)?|why(?:'s|\s+is|\s+are)?|how(?:'s|\s+to)?|"
    r"which|define|explain|describe|compare|latest|current|newest|recent|top|best)\b[\s:,-]*",
    re.IGNORECASE,
)
_SEARCH_STOP_TOKENS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "to", "of", "for", "in", "on",
    "at", "by", "with", "and", "or", "from", "about", "into", "it", "its", "this", "that",
    "these", "those", "me", "my", "your", "their", "our", "do", "does", "did", "can",
    "could", "would", "should", "please", "list", "name", "show", "give", "find", "search",
    "tell", "what", "whats", "who", "whos", "when", "where", "why", "how", "which",
}
_SEARCH_KEEP_TERMS = {"latest", "current", "newest", "recent", "today", "now", "model", "models", "price", "prices", "release", "released", "version", "vs", "versus", "review", "reviews", "specs", "comparison", "download", "install", "official", "site", "link", "desktop", "app", "opencode", "code"}
# Tier-1 official domains for download/install queries. These outrank wrappers,
# mirrors and unofficial clones in ranked search results.
_OFFICIAL_TIER1_DOMAINS = {
    "opencode.ai", "github.com", "openai.com", "anthropic.com", "google.com",
    "microsoft.com", "apple.com", "nvidia.com", "meta.com", "x.ai", "mistral.ai",
    "deepseek.com", "cohere.com", "perplexity.ai", "hmh.io",
}
# Official entity aliases: preserve brand names and map casual "open code" -> "opencode".
_OFFICIAL_ENTITY_ALIASES = {"open code": "opencode", "open-code": "opencode"}


def clean_search_query(query: str, max_terms: int = 8) -> str:
    """Build a cleaner web-search query from natural user intent.

    Strips conversational filler/intent prefixes (e.g. "list", "what is") but
    preserves meaningful entities and modifiers. Never returns a single generic
    stopword; falls back to the normalized original query.
    """
    text = re.sub(r"\s+", " ", str(query or "")).strip()
    if not text:
        return ""
    # Strip outer conversational filler, then intent prefix (once or twice).
    m = _SEARCH_FILLER_RE.match(text)
    if m:
        text = m.group("rest").strip(" ?.!,:;-")
    for _ in range(2):
        m = _SEARCH_INTENT_PREFIX_RE.match(text)
        if not m:
            break
        rest = text[m.end():].strip(" ?.!,:;-")
        if not rest:
            break
        text = rest
    text = re.sub(r"\s+", " ", text).strip(" ?.!,:;-")
    if not text:
        text = re.sub(r"\s+", " ", str(query or "")).strip()
    # Preserve casual brand spellings as their canonical official name while
    # keeping both forms searchable ("open code" -> opencode open code).
    for alias, canonical in _OFFICIAL_ENTITY_ALIASES.items():
        if re.search(r"\b" + re.escape(alias) + r"\b", text, re.IGNORECASE):
            text = re.sub(r"\b" + re.escape(alias) + r"\b", canonical + " " + alias, text, flags=re.IGNORECASE)

    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9.+_-]*", text)
    meaningful = [t for t in tokens if (t.lower() not in _SEARCH_STOP_TOKENS or t.lower() in _SEARCH_KEEP_TERMS) and len(t) > 1]
    if not meaningful:
        meaningful = [t for t in tokens if len(t) > 1]
    if meaningful:
        return " ".join(meaningful[:max_terms])
    return re.sub(r"\s+", " ", str(query or "")).strip()[:160]


def _wikipedia_result_relevant(query: str, data: dict) -> bool:
    """Reject disambiguation/definition hits unrelated to the query (e.g. 'List', 'What')."""
    title = str((data or {}).get("title") or "").strip()
    extract = str((data or {}).get("extract") or "").strip()
    if not title or not extract:
        return False
    if (data or {}).get("type") == "disambiguation":
        return False
    hay = f"{title} {extract}".lower()
    if any(p in hay for p in ("may refer to:", "can refer to:", "disambiguation")):
        return False
    q_tokens = {t.lower() for t in re.findall(r"[A-Za-z0-9]{3,}", str(query or "")) if t.lower() not in _SEARCH_STOP_TOKENS}
    if not q_tokens:
        return True
    h_tokens = set(re.findall(r"[A-Za-z0-9]{3,}", hay))
    overlap = len(q_tokens & h_tokens)
    # Require at least one topical overlap token so single-word/generic definitions
    # (e.g. "List", "What") are rejected unless genuinely about the query topic.
    return overlap >= 1


def _trim(text: str, limit: int = 240) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _result_host(url: str) -> str:
    try:
        return (urlparse(str(url or "")).netloc or "").replace("www.", "").lower()
    except Exception:
        return ""


def _rank_results_official_first(results: list) -> list:
    """Rank official root/GitHub releases above wrappers and unofficial clones.

    Stable: preserves provider order within the same rank band. Only used for
    download/install/official-site intent so ordinary research is unaffected.
    """
    ranked = []
    for idx, r in enumerate(results or []):
        url = str(r.get("url") or "")
        host = _result_host(url)
        path = urlparse(url).path.lower() if url else ""
        score = 0
        is_root = path in ("", "/")
        # The product's own official root outranks even GitHub releases.
        if host in _OFFICIAL_TIER1_DOMAINS and host != "github.com" and is_root:
            score += 140
        elif host in _OFFICIAL_TIER1_DOMAINS:
            score += 60
        if host == "github.com" and ("/releases" in path or "/releases/" in path):
            score += 20
        if host and not any(bad in host for bad in ("snapcraft.io", "aur.archlinux.org", "sourceforge.net", "softonic.com", "download.cnet.com")):
            score += 5
        # Root pages beat deep articles/blogs on the same host.
        if is_root:
            score += 10
        ranked.append((-score, idx, r))
    ranked.sort(key=lambda x: (x[0], x[1]))
    return [x[2] for x in ranked]


def _format_items(source: str, items: list) -> str:
    lines = []
    for item in items[:5]:
        title = _trim(item.get("title", ""), 140)
        summary = _trim(item.get("summary", ""), 260)
        url = _trim(item.get("url", ""), 220)
        published = _trim(item.get("published", ""), 80)
        line = f"- {title}"
        if summary:
            line += f": {summary}"
        lines.append(line)
    return f"{source}:\n" + "\n".join(lines) if lines else ""


def _search_currents(query: str) -> str:
    if provider_blocked("currents"):
        _log("Currents skipped: free quota unavailable")
        return ""
    api_key = _configured_currents_key()
    if not api_key:
        _log("Currents skipped: no configured news key")
        return ""

    _log("Calling Currents news API")
    response = requests.get(
        "https://api.currentsapi.services/v1/search",
        params={
            "keywords": query,
            "language": "en",
            "apiKey": api_key,
        },
        timeout=12,
    )
    if response.status_code != 200:
        record_error("currents", status_code=response.status_code, body=response.text[:200])
        raise RuntimeError(f"Currents HTTP {response.status_code}: {response.text[:240]}")

    record_success("currents")
    data = response.json()
    articles = data.get("news") or []
    items = [
        {
            "title": article.get("title"),
            "summary": article.get("description"),
            "url": article.get("url"),
            "published": article.get("published"),
        }
        for article in articles
    ]
    _log(f"Currents success: {len(items)} articles")
    return _format_items("Live news results", items)


def _search_newscatcher(query: str) -> str:
    if provider_blocked("newscatcher"):
        _log("Newscatcher skipped: free quota unavailable")
        return ""
    api_key = _configured_newscatcher_key()
    if not api_key:
        _log("Newscatcher skipped: no configured news key")
        return ""

    _log("Calling Newscatcher API")
    response = requests.get(
        "https://api.newscatcherapi.com/v2/search",
        params={"q": query, "lang": "en", "page_size": 5},
        headers={"x-api-key": api_key},
        timeout=12,
    )
    if response.status_code != 200:
        record_error("newscatcher", status_code=response.status_code, body=response.text[:200])
        raise RuntimeError(f"Newscatcher HTTP {response.status_code}: {response.text[:240]}")

    record_success("newscatcher")
    data = response.json()
    articles = data.get("articles") or []
    items = [
        {
            "title": article.get("title"),
            "summary": article.get("summary") or article.get("excerpt"),
            "url": article.get("link"),
            "published": article.get("published_date"),
        }
        for article in articles
    ]
    _log(f"Newscatcher success: {len(items)} articles")
    return _format_items("Live news results", items)


def _football_news_query(message: str, entities: dict) -> str:
    parts = []
    for team in entities.get("teams", []):
        parts.append(team["name"])
    parts.extend(entities.get("players", []))
    for competition in entities.get("competitions", []):
        parts.append(competition["name"])
    if not parts:
        parts.append(message)

    topic = entities.get("topic", "general")
    topic_terms = {
        "training": "training session latest news",
        "injury": "injury return fitness latest news",
        "transfer": "transfer replacement latest news",
        "next_match": "next match lineup fixture latest news",
        "prediction": "title race prediction current form latest news",
        "live_score": "live score result",
        "general": "football latest news",
    }
    return " ".join(parts + [topic_terms.get(topic, "football latest news")])


def _search_football_news(message: str, entities: dict) -> str:
    query = _football_news_query(message, entities)
    contexts = []
    for provider in (_search_newscatcher, _search_currents):
        try:
            context = provider(query)
            if context and context != LIVE_DATA_UNAVAILABLE:
                contexts.append(context)
        except Exception as exc:
            _log(f"Football news lookup failed: {_safe_error(exc)}")
        if contexts:
            break
    return "\n\n".join(contexts)


def _search_newsapi(query: str) -> str:
    if provider_blocked("newsapi"):
        _log("Primary news API skipped: free quota unavailable")
        return ""
    api_key = _configured_news_key()
    if not api_key:
        _log("Primary news API skipped: API_KEY missing")
        return ""

    params = {
        "apiKey": api_key,
        "language": "en",
        "pageSize": 5,
    }
    endpoint = "https://newsapi.org/v2/everything"
    if re.search(r"\bbbc\b|\bbbc news\b", query, re.IGNORECASE):
        endpoint = "https://newsapi.org/v2/top-headlines"
        params["sources"] = "bbc-news"
    else:
        params["q"] = query
        params["sortBy"] = "publishedAt"

    _log("Calling primary news API")
    response = requests.get(endpoint, params=params, timeout=12)
    if response.status_code != 200:
        record_error("newsapi", status_code=response.status_code, body=response.text[:200])
        raise RuntimeError(f"NewsAPI HTTP {response.status_code}: {response.text[:240]}")

    record_success("newsapi")
    data = response.json()
    articles = data.get("articles") or []
    items = [
        {
            "title": article.get("title"),
            "summary": article.get("description"),
            "url": article.get("url"),
            "published": article.get("publishedAt"),
        }
        for article in articles
    ]
    _log(f"Primary news API success: {len(items)} articles")
    return _format_items("Live news results", items)


def _tinyfish_api_key() -> str:
    return os.getenv("TINYFISH_API_KEY", "").strip() or os.getenv("TF_API_KEY", "").strip()


def _fetch_url_with_metadata(url: str, max_chars: int = 4000, timeout: int = 8) -> tuple[str, dict]:
    """Fetch a URL and return ``(cleaned_text, metadata)``.

    TinyFish Fetch expects ``{"urls": [...]}`` and answers with a top-level
    ``results`` array. The old code sent ``{"url": ...}`` and read a top-level
    ``content``/``text`` key, so every fetch 400'd and all logo/image metadata
    was dropped. This keeps the existing string API via `_fetch_url_content`
    while preserving logo/icon fields for entity cards.
    """
    empty: tuple[str, dict] = ("", {})
    if provider_blocked("tinyfish"):
        _log("TinyFish Fetch skipped: free quota unavailable")
        return empty
    api_key = _tinyfish_api_key()
    if not api_key:
        _log("TinyFish Fetch skipped: TINYFISH_API_KEY not set")
        return empty

    # SSRF protection: block private and metadata IPs
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname or ""
        if not hostname:
            return empty
        blocked = {
            "localhost", "127.0.0.1", "0.0.0.0", "::1",
            "metadata.google.internal", "169.254.169.254",
            "instance-data", "100.100.100.200",
        }
        if hostname.lower() in blocked:
            _log(f"Fetch blocked: SSRF target {hostname}")
            return empty
        import ipaddress
        try:
            ip = ipaddress.ip_address(hostname)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                _log(f"Fetch blocked: private IP {hostname}")
                return empty
        except ValueError:
            pass
        if parsed.scheme and parsed.scheme not in ("http", "https"):
            _log(f"Fetch blocked: non-http scheme {parsed.scheme}")
            return empty
    except Exception:
        return empty

    _log(f"TinyFish Fetch: {url[:80]}")
    try:
        # CORRECT REQUEST SHAPE: urls is an array.
        resp = requests.post(
            "https://api.fetch.tinyfish.ai",
            json={"urls": [url]},
            headers={"X-API-Key": api_key},
            timeout=timeout,
        )
        if resp.status_code != 200:
            record_error("tinyfish", status_code=resp.status_code, body=resp.text[:200])
            _log(f"TinyFish Fetch HTTP {resp.status_code}")
            return empty
        record_success("tinyfish")
        data = resp.json()
        if not isinstance(data, dict):
            _log("TinyFish Fetch returned non-object JSON")
            return empty

        errors = data.get("errors") or []
        if data.get("error"):
            errors = [data["error"]] + list(errors or [])

        results = data.get("results")
        if not isinstance(results, list):
            # Tolerate older payloads that returned one object at the root.
            results = [data] if (data.get("content") or data.get("text")) else []

        result = None
        for candidate in results:
            if not isinstance(candidate, dict):
                continue
            candidate_url = str(candidate.get("final_url") or candidate.get("url") or "")
            if candidate_url == url or candidate.get("text") or candidate.get("content"):
                result = candidate
                break
        if result is None:
            result = next((r for r in results if isinstance(r, dict)), None)

        if not result:
            detail = ""
            if errors and isinstance(errors[0], dict):
                detail = str(errors[0].get("message") or errors[0].get("code") or "")[:160]
            _log(f"TinyFish Fetch returned no results{f': {detail}' if detail else ''}")
            return empty

        raw_content = result.get("content") or result.get("text") or ""
        if isinstance(raw_content, list):
            raw_content = " ".join(str(part) for part in raw_content)
        content = re.sub(r"\s+", " ", str(raw_content)).strip()
        if len(content) > max_chars:
            content = content[:max_chars].rsplit(" ", 1)[0] + "..."

        metadata = _extract_result_metadata(result, str(result.get("final_url") or url))
        metadata["title"] = str(result.get("title") or "")
        description = str(result.get("description") or "").strip()
        metadata["description"] = "" if description.lower() in ("none", "null") else description
        metadata["final_url"] = str(result.get("final_url") or result.get("url") or url)
        metadata["published"] = str(result.get("published_date") or result.get("published") or "")

        if not content:
            _log("TinyFish Fetch returned empty content (metadata preserved)")
        else:
            _log(f"TinyFish Fetch success: {len(content)} chars")
        return content, metadata
    except Exception as exc:
        _log(f"TinyFish Fetch failed: {_safe_error(exc)[:100]}")
        return empty


def _fetch_url_content(url: str, max_chars: int = 4000) -> str:
    """Backwards-compatible text-only wrapper around `_fetch_url_with_metadata`."""
    return _fetch_url_with_metadata(url, max_chars)[0]


def _google_search_env() -> dict:
    """Resolve Google web-search credentials from common env var names."""
    serper_key = (os.getenv("SERPER_API_KEY") or os.getenv("SERPER_KEY") or "").strip()
    cse_key = (
        os.getenv("GOOGLE_SEARCH_API_KEY")
        or os.getenv("GOOGLE_API_KEY")
        or os.getenv("GOOGLE_CSE_API_KEY")
        or ""
    ).strip()
    cse_id = (
        os.getenv("GOOGLE_CSE_ID")
        or os.getenv("GOOGLE_CX")
        or os.getenv("GOOGLE_SEARCH_ENGINE_ID")
        or os.getenv("GOOGLE_PROGRAMMABLE_SEARCH_ENGINE_ID")
        or ""
    ).strip()
    return {"serper_key": serper_key, "cse_key": cse_key, "cse_id": cse_id}


def _search_google(query: str, site: str = "") -> str:
    """Google web search (Serper or Programmable Search/CSE), optional first provider."""
    if provider_blocked("google"):
        _log("Google search skipped: quota unavailable")
        return ""

    creds = _google_search_env()
    effective_query = clean_search_query(query) or str(query or "").strip()
    execution_query = f"site:{site} {effective_query}" if site else effective_query

    # 1) Serper.dev (Google SERP API) — simple key-based integration.
    if creds["serper_key"]:
        try:
            _log(f"Google/Serper query: {execution_query[:100]!r}")
            resp = requests.post(
                "https://google.serper.dev/search",
                json={"q": execution_query, "num": 5},
                headers={
                    "X-API-KEY": creds["serper_key"],
                    "Content-Type": "application/json",
                },
                timeout=12,
            )
            if resp.status_code != 200:
                record_error("google", status_code=resp.status_code, body=resp.text[:200])
                _log(f"Serper HTTP {resp.status_code}")
            else:
                data = resp.json() if isinstance(resp.json(), dict) else {}
                organic = data.get("organic") or []
                if organic:
                    items = []
                    structured = []
                    for r in organic[:5]:
                        url = str(r.get("link") or r.get("url") or "")
                        meta = _extract_result_metadata(r, url)
                        domain = ""
                        try:
                            domain = urlparse(url).netloc.replace("www.", "")
                        except Exception:
                            pass
                        item = {
                            "title": r.get("title", ""),
                            "summary": r.get("snippet", "") or r.get("description", ""),
                            "url": url,
                            "site_name": r.get("source", "") or domain,
                            "published": r.get("date", "") or "",
                            "logo": r.get("logo") or meta["logo"],
                            "icon": r.get("icon") or meta["icon"] or meta["logo"],
                            "image": r.get("imageUrl") or r.get("image") or meta["image"],
                        }
                        items.append(item)
                        structured.append({
                            "title": item["title"],
                            "url": url,
                            "domain": domain,
                            "site_name": item["site_name"],
                            "snippet": item["summary"],
                            "published": item["published"],
                            "logo": item["logo"],
                            "icon": item["icon"],
                            "image": item["image"],
                        })
                    _record_search_sources(items)
                    _record_structured_results(structured)
                    record_success("google")
                    _log(f"Google/Serper success: {len(items)} results")
                    return _format_items("Live search results", items)
                _log("Serper returned no organic results")
        except Exception as exc:
            record_error("google", exc=exc)
            _log(f"Google/Serper failed: {_safe_error(exc)[:120]}")

    # 2) Google Programmable Search Engine / Custom Search JSON API.
    if creds["cse_key"] and creds["cse_id"]:
        try:
            _log(f"Google/CSE query: {execution_query[:100]!r}")
            resp = requests.get(
                "https://www.googleapis.com/customsearch/v1",
                params={
                    "key": creds["cse_key"],
                    "cx": creds["cse_id"],
                    "q": execution_query,
                    "num": 5,
                },
                timeout=12,
            )
            if resp.status_code != 200:
                record_error("google", status_code=resp.status_code, body=resp.text[:200])
                _log(f"Google CSE HTTP {resp.status_code}")
            else:
                data = resp.json() if isinstance(resp.json(), dict) else {}
                results = data.get("items") or []
                if results:
                    items = []
                    structured = []
                    for r in results[:5]:
                        url = str(r.get("link") or r.get("url") or "")
                        meta = _extract_result_metadata(r, url)
                        pagemap = r.get("pagemap") or {}
                        cse_meta = (pagemap.get("metatags") or [{}])[0] if isinstance(pagemap.get("metatags"), list) else {}
                        image = ""
                        if isinstance(pagemap.get("cse_image"), list) and pagemap["cse_image"]:
                            image = str((pagemap["cse_image"][0] or {}).get("src") or "")
                        domain = ""
                        try:
                            domain = urlparse(url).netloc.replace("www.", "")
                        except Exception:
                            pass
                        logo = cse_meta.get("og:logo") or meta["logo"]
                        icon = cse_meta.get("icon") or meta["icon"] or logo
                        item = {
                            "title": r.get("title", ""),
                            "summary": r.get("snippet", "") or cse_meta.get("og:description", ""),
                            "url": url,
                            "site_name": r.get("displayLink", "") or domain,
                            "published": "",
                            "logo": logo,
                            "icon": icon,
                            "image": image or cse_meta.get("og:image") or meta["image"],
                        }
                        items.append(item)
                        structured.append({
                            "title": item["title"],
                            "url": url,
                            "domain": domain,
                            "site_name": item["site_name"],
                            "snippet": item["summary"],
                            "published": item["published"],
                            "logo": item["logo"],
                            "icon": item["icon"],
                            "image": item["image"],
                        })
                    _record_search_sources(items)
                    _record_structured_results(structured)
                    record_success("google")
                    _log(f"Google/CSE success: {len(items)} results")
                    return _format_items("Live search results", items)
                _log("Google CSE returned no items")
        except Exception as exc:
            record_error("google", exc=exc)
            _log(f"Google/CSE failed: {_safe_error(exc)[:120]}")
    else:
        if creds["cse_key"] or creds["cse_id"]:
            _log("Google CSE skipped: requires both API key and CSE/CX id")
        else:
            _log("Google search skipped: no configured Google/Serper credentials")

    return ""


def _search_tinyfish(query: str, site: str = "") -> str:
    if provider_blocked("tinyfish"):
        _log("TinyFish skipped: free quota unavailable")
        return ""
    api_key = _tinyfish_api_key()
    if not api_key:
        _log("TinyFish skipped: TINYFISH_API_KEY not set")
        return ""

    effective_query = clean_search_query(query) or str(query or "").strip()
    if site:
        # Directed search: constrain to the requested site, no date padding
        execution_query = f"site:{site} {effective_query}"
    else:
        current_date_str = datetime.now().strftime("%B %Y")
        execution_query = f"{effective_query} {current_date_str}"
    _log(f"TinyFish query: {execution_query} (from: {str(query)[:100]!r})")

    import urllib.request as _urllib_req
    import urllib.parse as _urllib_parse

    encoded = _urllib_parse.quote(execution_query)
    url = f"https://api.search.tinyfish.ai?query={encoded}&location=US&language=en"

    raw = None
    # Attempt 1: urllib.request (native, lightweight)
    try:
        req = _urllib_req.Request(url, headers={"X-API-Key": api_key})
        with _urllib_req.urlopen(req, timeout=25) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        _log("TinyFish urllib success")
    except Exception as exc:
        _log(f"TinyFish urllib failed ({_safe_error(exc)[:80]}), trying requests fallback")
        try:
            import requests as _requests_fb
            resp = _requests_fb.get(
                "https://api.search.tinyfish.ai",
                params={"query": execution_query, "location": "US", "language": "en"},
                headers={"X-API-Key": api_key},
                timeout=25,
            )
            if resp.status_code == 200:
                raw = resp.text
                _log("TinyFish requests fallback success")
            else:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:240]}")
        except Exception as exc2:
            record_error("tinyfish", exc=exc2)
            raise RuntimeError(f"TinyFish failed (urllib + requests fallback): {_safe_error(exc2)}") from exc2

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"TinyFish invalid JSON: {_safe_error(exc)}") from exc

    results = data.get("results") or []
    if not results:
        raise RuntimeError("TinyFish returned no results")

    # Download/install/official-site queries: rank official domains first.
    if re.search(r"\b(?:download|install|get\s+the\s+link|official\s+(?:site|website)|desktop\s+app)\b", str(query or ""), re.IGNORECASE):
        results = _rank_results_official_first(results)

    items = []
    for r in results[:5]:
        meta = _extract_result_metadata(r, str(r.get("url") or ""))
        items.append({
            "title": r.get("title", ""),
            "summary": r.get("snippet", ""),
            "url": r.get("url", ""),
            "site_name": r.get("site_name", ""),
            "published": "",
            "logo": r.get("logo") or meta["logo"],
            "icon": r.get("icon") or meta["icon"] or meta["logo"],
            "image": r.get("image") or meta["image"],
        })
    _record_search_sources(items)
    # Also store structured results for the Source Intelligence Layer
    structured = []
    for r in results[:5]:
        url = r.get("url", "")
        domain = ""
        try:
            domain = urlparse(url).netloc.replace("www.", "")
        except Exception:
            pass
        meta = _extract_result_metadata(r, url)
        structured.append({
            "title": r.get("title", ""),
            "url": url,
            "domain": domain,
            "site_name": r.get("site_name", ""),
            "snippet": r.get("snippet", ""),
            "published": "",
            "logo": r.get("logo") or meta["logo"],
            "icon": r.get("icon") or meta["icon"] or meta["logo"],
            "image": r.get("image") or meta["image"],
        })
    _record_structured_results(structured)
    record_success("tinyfish")
    _log(f"TinyFish success: {len(items)} results")
    return _format_items("Live search results", items)


def _search_general_web(query: str, site: str = "") -> str:
    """Search the web: Google first, then TinyFish, DDG Lite, Wikipedia."""
    # 1) Google (Serper / Programmable Search) — preferred primary provider.
    try:
        google_context = _search_google(query, site=site)
        if google_context and google_context != LIVE_DATA_UNAVAILABLE:
            return google_context
    except Exception as exc:
        _log(f"Google search failed: {_safe_error(exc)}")

    # 2) TinyFish
    try:
        tf_context = _search_tinyfish(query, site=site)
        if tf_context and tf_context != LIVE_DATA_UNAVAILABLE:
            return tf_context
    except Exception as exc:
        _log(f"TinyFish failed: {_safe_error(exc)}")

    # 3) DuckDuckGo Lite (no API key needed)
    try:
        ddg_context = _search_ddg_lite(query)
        if ddg_context and ddg_context != LIVE_DATA_UNAVAILABLE:
            return ddg_context
    except Exception as exc:
        _log(f"DDG fallback failed: {_safe_error(exc)}")

    # 4) Wikipedia API
    try:
        wiki_context = _search_wikipedia(query)
        if wiki_context and wiki_context != LIVE_DATA_UNAVAILABLE:
            return wiki_context
    except Exception as exc:
        _log(f"Wikipedia fallback failed: {_safe_error(exc)}")

    return LIVE_DATA_UNAVAILABLE


def _search_ddg_lite(query: str) -> str:
    """DuckDuckGo Lite fallback — lightweight HTML scrape, no API key."""
    import urllib.request as _req
    import urllib.parse as _parse
    import html as _html

    effective_query = clean_search_query(query) or str(query or "").strip()
    encoded = _parse.quote(effective_query)
    url = f"https://lite.duckduckgo.com/lite/?q={encoded}"
    try:
        req = _req.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (compatible; ValleymindBot/1.0)",
        })
        with _req.urlopen(req, timeout=12) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:
        _log(f"DDG Lite request failed: {_safe_error(exc)[:80]}")
        return LIVE_DATA_UNAVAILABLE

    # Parse simple results from DDG Lite HTML
    results = []
    # DDG Lite uses <a class="result-link"> for titles and <td class="result-snippet"> for snippets
    link_pattern = re.compile(r'<a[^>]+class="result-link"[^>]*href="([^"]*)"[^>]*>(.*?)</a>', re.DOTALL)
    snippet_pattern = re.compile(r'<td[^>]*class="result-snippet"[^>]*>(.*?)</td>', re.DOTALL)

    links = link_pattern.findall(raw)
    snippets = snippet_pattern.findall(raw)

    for i, (href, title) in enumerate(links[:5]):
        title_clean = re.sub(r"<[^>]+>", "", title).strip()
        title_clean = _html.unescape(title_clean)
        href = _html.unescape(href)
        snippet = ""
        if i < len(snippets):
            snippet = re.sub(r"<[^>]+>", "", snippets[i]).strip()
            snippet = _html.unescape(snippet)[:200]
        if title_clean:
            results.append(f"- {title_clean}: {snippet}")

    if results:
        _log(f"DDG Lite: {len(results)} results")
        return "Live search results:\n" + "\n".join(results)
    return LIVE_DATA_UNAVAILABLE


def _search_wikipedia(query: str) -> str:
    """Wikipedia API fallback - extractive summary for factual queries.

    Never falls back to a single generic token like query.split()[0] (which
    turns "List 3 AI tools..." into "List"). Uses a cleaned query and rejects
    disambiguation/definition hits unrelated to the request.
    """
    import urllib.request as _req
    import urllib.parse as _parse

    cleaned = clean_search_query(query) or re.sub(r"\s+", " ", str(query or "")).strip()
    headers = {"User-Agent": "ValleymindBot/1.0 (research assistant)"}

    def _summary(title_or_query: str):
        if not title_or_query:
            return None
        url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{_parse.quote(str(title_or_query).strip().replace(' ', '_'))}"
        try:
            req = _req.Request(url, headers=headers)
            with _req.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception:
            return None

    candidates = []
    for c in (query, cleaned):
        c = re.sub(r"\s+", " ", str(c or "")).strip()
        if c and c not in candidates:
            candidates.append(c)

    data = None
    for cand in candidates:
        data = _summary(cand)
        if data and _wikipedia_result_relevant(cand, data):
            break
        data = None

    # Search API fallback (uses cleaned query terms) - never query.split()[0].
    if not data and cleaned:
        try:
            search_url = (
                "https://en.wikipedia.org/w/rest.php/v1/search/title"
                f"?q={_parse.quote(cleaned)}&limit=3"
            )
            req = _req.Request(search_url, headers=headers)
            with _req.urlopen(req, timeout=10) as resp:
                sdata = json.loads(resp.read().decode("utf-8", errors="replace"))
            for page in (sdata.get("pages") or [])[:3]:
                key = page.get("key") or page.get("title") or ""
                if not key:
                    continue
                data = _summary(str(key).replace("_", " "))
                if data and _wikipedia_result_relevant(cleaned, data):
                    break
                data = None
        except Exception as exc:
            _log(f"Wikipedia search fallback failed: {_safe_error(exc)[:80]}")

    if not data:
        return LIVE_DATA_UNAVAILABLE

    extract = str(data.get("extract") or "").strip()
    title = str(data.get("title") or "").strip()
    if extract and _wikipedia_result_relevant(cleaned or query, data):
        _log(f"Wikipedia: found summary for '{title}'")
        return f"Live search results:\n- {title}: {extract[:400]}"
    return LIVE_DATA_UNAVAILABLE

# ─── vm-fix20 Part 3: search-sourced images ──────────────────────────
# Image priority (per source): search API image -> og:image/twitter:image
# (server-side fetch) -> Wikipedia/Wikimedia (people/places/companies/logos,
# with attribution) -> favicon -> none. Never AI-generate images for
# logos/products/people/places; never fetch images for private individuals.
# All fetches are server-side, free/public, https-only, with SSRF guards.

_IMAGE_FETCH_TIMEOUT = 3
_IMAGE_MAX_BYTES = 2 * 1024 * 1024  # only read enough of <head> for meta tags

_PRIVATE_HOSTS = {
    "localhost", "127.0.0.1", "0.0.0.0", "::1",
    "metadata.google.internal", "169.254.169.254",
    "instance-data", "100.100.100.200",
}
_PRIVATE_SIGNALS = (
    "@", "email", "phone", "address", "private", "personal", "home address",
    "ssn", "passport", "dob", "date of birth", "resident", "my ",
)


def _is_private_or_local_host(hostname: str) -> bool:
    h = (hostname or "").lower()
    if h in _PRIVATE_HOSTS:
        return True
    import ipaddress
    try:
        ip = ipaddress.ip_address(h)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast
    except ValueError:
        return False  # domain name - allowed


def _looks_like_private_individual(query: str) -> bool:
    q = (query or "").lower()
    return any(sig in q for sig in _PRIVATE_SIGNALS)


def _resolve_url(maybe_relative: str, base_url: str) -> str:
    try:
        from urllib.parse import urljoin
        return urljoin(base_url or "", maybe_relative or "")
    except Exception:
        return maybe_relative or ""


def _host_credit(url: str) -> str:
    try:
        from urllib.parse import urlparse
        host = (urlparse(url).hostname or "")
        parts = host.split(".")
        return (parts[0][:1].upper() + parts[0][1:]) if parts and parts[0] else ""
    except Exception:
        return ""


def _extract_og_image_from_html(html_text: str, base_url: str):
    """Return {image_url, image_credit} from og:image/twitter:image or None."""
    if not html_text:
        return None
    credit = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html_text or "", re.IGNORECASE | re.DOTALL)
    if m:
        credit = re.sub(r"<[^>]+>", "", m.group(1)).strip()
    patterns = [
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+property=["\']og:image:url["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+name=["\']twitter:image:src["\'][^>]+content=["\']([^"\']+)["\']',
    ]
    for pat in patterns:
        mm = re.search(pat, html_text or "", re.IGNORECASE)
        if mm:
            img = _resolve_url(mm.group(1), base_url)
            if img.lower().startswith("https://"):
                return {"image_url": img, "image_credit": credit or _host_credit(base_url)}
    return None


def _fetch_page_head(url: str):
    """Fetch only enough of an https page to read <head> meta tags."""
    try:
        from urllib.parse import urlparse
        parsed = urlparse(url)
        if (parsed.scheme or "").lower() != "https":
            return ""
        if _is_private_or_local_host(parsed.hostname):
            return ""
        chunks = []
        total = 0
        with requests.get(url, timeout=_IMAGE_FETCH_TIMEOUT, stream=True,
                          headers={"User-Agent": "ValleymindBot/1.0 (image metadata)"}) as resp:
            ct = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" not in ct:
                return ""
            for chunk in resp.iter_content(chunk_size=8192):
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total >= _IMAGE_MAX_BYTES:
                    break
        return b"".join(chunks).decode("utf-8", errors="replace")
    except Exception:
        return ""


def _source_image_from_page(url: str):
    """og:image/twitter:image from a source page, server-side, guarded."""
    try:
        html = _fetch_page_head(url)
        if not html:
            return None
        return _extract_og_image_from_html(html, url)
    except Exception:
        return None


def _extract_logo_from_html(html_text: str, base_url: str):
    """Return {logo_url, image_credit} from a real <link rel=icon> / og:logo."""
    if not html_text:
        return None
    patterns = [
        r'<link[^>]+rel=["\'][^"\']*(?:shortcut\s+icon|apple-touch-icon|icon|mask-icon)[^"\']*["\'][^>]+href=["\']([^"\']+)["\']',
        r'<link[^>]+href=["\']([^"\']+)["\'][^>]+rel=["\'][^"\']*(?:shortcut\s+icon|apple-touch-icon|icon|mask-icon)[^"\']*["\']',
        r'<meta[^>]+(?:property|name)=["\'](?:og:logo|og:image:logo)["\'][^>]+content=["\']([^"\']+)["\']',
    ]
    for pat in patterns:
        mm = re.search(pat, html_text, re.IGNORECASE)
        if mm:
            logo = _resolve_url(mm.group(1), base_url)
            if logo.lower().startswith("https://"):
                return {"logo_url": logo, "image_credit": _host_credit(base_url)}
    return None


def _source_visual_metadata_from_page(url: str):
    """One guarded page-head read returning both research image and logo."""
    try:
        html = _fetch_page_head(url)
        if not html:
            return None, None
        return _extract_og_image_from_html(html, url), _extract_logo_from_html(html, url)
    except Exception:
        return None, None


_IMAGE_INTENT_RE = re.compile(
    r"\b(?:show|picture|pictures|image|images|photo|photos|poster|posters|"
    r"screenshot|screenshots|visual|visuals|gallery|preview|previews|"
    r"look\s+like|appearance)\b",
    re.IGNORECASE,
)
_TEXT_LIST_QUERY_RE = re.compile(
    r"\b(?:list|lists|name|names|top|best|rank|ranking|rankings|recommend|"
    r"recommended|recommendations?|compare|comparison|versus|vs|benchmark|"
    r"benchmarks|price|prices|pricing|cost|costs|spec|specs|statistics|stats|"
    r"data|api|apis|docs|documentation|rate\s+limits?|plans?|tiers?|"
    r"context(?:\s+window)?|tokens?|companies|brands|models|tools|apps)\b",
    re.IGNORECASE,
)


def _query_allows_images(query: str) -> bool:
    """Cheap gate: skip network image scraping for text/list/data queries.

    Favicons are generated locally from the source domain, so list answers get
    instant 128px logos without an HTML <head> round-trip per source.
    """
    text = str(query or "").strip()
    if not text:
        return True
    if _IMAGE_INTENT_RE.search(text):
        return True
    return not _TEXT_LIST_QUERY_RE.search(text)


def _wikimedia_image(query: str):
    """Wikipedia/Wikimedia pageimage for a public entity, with attribution.

    Skipped for queries that look like private individuals.
    """
    if not query or _looks_like_private_individual(query):
        return None
    try:
        import urllib.parse as _parse
        import urllib.request as _req
        title = query.strip()
        api_url = (
            "https://en.wikipedia.org/w/api.php"
            "?action=query&prop=pageimages&format=json"
            f"&pithumbsize=400&titles={_parse.quote(title)}"
        )
        req = _req.Request(api_url, headers={"User-Agent": "ValleymindBot/1.0 (image attribution)"})
        with _req.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        pages = (data.get("query") or {}).get("pages") or {}
        for page in pages.values():
            thumb = (page.get("thumbnail") or {})
            img = thumb.get("source") or page.get("pageimage")
            if img and str(img).startswith("https://"):
                return {"image_url": img, "image_credit": "Wikipedia/Wikimedia - " + title}
    except Exception:
        pass
    return None


def _enrich_results_with_images(results, query: str = ""):
    """Attach image/image_credit to top search results (server-side, capped)."""
    if not results:
        return
    allow_page_scrape = _query_allows_images(query)
    tried = 0
    for r in results:
        if tried >= 3:
            break
        url = r.get("url") or ""
        if not url or not str(url).lower().startswith("https"):
            continue
        tried += 1
        img = None
        logo = None
        if allow_page_scrape:
            try:
                img, logo = _source_visual_metadata_from_page(url)
            except Exception:
                img, logo = None, None
        # A source's real favicon/og:logo is a logo field, not a generic research image.
        if logo and not r.get("logo"):
            r["logo"] = logo.get("logo_url", "")
            r["logo_credit"] = logo.get("image_credit", "")
        if not img and allow_page_scrape:
            host = ""
            try:
                from urllib.parse import urlparse
                host = (urlparse(url).hostname or "").lower()
            except Exception:
                pass
            if any(d in host for d in ("wikipedia.org", "wikimedia.org")):
                title = r.get("title") or query or ""
                try:
                    img = _wikimedia_image(title)
                except Exception:
                    img = None
        if img:
            r["image"] = img.get("image_url", "")
            r["image_credit"] = img.get("image_credit", "")


# ─── end Part 3 image helpers ─────────────────────────────────────────



def _search_api_sports(query: str) -> str:
    if provider_blocked("apisports"):
        _log("API-SPORTS skipped: free quota unavailable")
        return LIVE_DATA_UNAVAILABLE
    try:
        api_key = _require_sports_key()
    except RuntimeError as exc:
        _log(f"API-SPORTS skipped: {_safe_error(exc)}")
        return LIVE_DATA_UNAVAILABLE

    entities = extract_sports_entities(query)
    allow_global = (
        not entities["teams"]
        and not entities["players"]
        and re.search(r"\b(live scores?|all matches|all games|football scores?)\b", query, re.IGNORECASE)
    )
    if entities["teams"] or entities["players"]:
        sections = []
        for team in entities["teams"][:2]:
            fixtures = _team_fixtures_context(team, "live_score")
            if fixtures:
                sections.append(fixtures)
        if sections:
            return "\n\n".join(sections)
        return LIVE_DATA_UNAVAILABLE
    if not allow_global:
        _log("API-SPORTS global fixture dump skipped: no explicit global live-score request")
        return LIVE_DATA_UNAVAILABLE

    _log("Calling API-SPORTS football live fixtures")
    try:
        response = requests.get(
            "https://v3.football.api-sports.io/fixtures",
            params={"live": "all"},
            headers={"x-apisports-key": api_key},
            timeout=12,
        )
        _log_sports_response(response=response)
        data = response.json()
        _log_sports_response(data=data)
    except requests.exceptions.Timeout:
        _log("API-SPORTS timeout while fetching live fixtures")
        return LIVE_DATA_UNAVAILABLE
    except requests.exceptions.RequestException as exc:
        _log(f"API-SPORTS request failed: {_safe_error(exc)}")
        return LIVE_DATA_UNAVAILABLE
    except ValueError as exc:
        _log(f"API-SPORTS invalid JSON: {_safe_error(exc)}")
        return LIVE_DATA_UNAVAILABLE

    if response.status_code == 429:
        record_error("apisports", status_code=429)
        _log("API-SPORTS rate limited")
        return LIVE_DATA_UNAVAILABLE
    if response.status_code != 200:
        record_error("apisports", status_code=response.status_code, body=response.text[:200])
        _log(f"API-SPORTS HTTP {response.status_code}: {response.text[:240]}")
        return LIVE_DATA_UNAVAILABLE

    fixtures = data.get("response") or []
    if not isinstance(fixtures, list):
        _log("API-SPORTS invalid fixture data: response was not a list")
        return LIVE_DATA_UNAVAILABLE
    items = []
    for fixture in fixtures[:5]:
        teams = fixture.get("teams") or {}
        goals = fixture.get("goals") or {}
        status = ((fixture.get("fixture") or {}).get("status") or {}).get("long", "")
        league = (fixture.get("league") or {}).get("name", "")
        home = (teams.get("home") or {}).get("name", "")
        away = (teams.get("away") or {}).get("name", "")
        title = f"{home} {goals.get('home')} - {goals.get('away')} {away}".strip()
        items.append({
            "title": title,
            "summary": f"{league} - {status}",
            "url": "",
            "published": "",
        })
    _log(f"API-SPORTS success: {len(items)} live fixtures")
    record_success("apisports")
    if not items:
        return "Live sports results:\n- No live football fixtures were returned."
    return _format_items("Live sports results", items)


def _api_sports_get(path: str, params: dict) -> dict:
    if provider_blocked("apisports"):
        raise RuntimeError(BLOCKED_MESSAGE)
    api_key = _require_sports_key()

    try:
        response = requests.get(
            f"https://v3.football.api-sports.io/{path.lstrip('/')}",
            params=params,
            headers={"x-apisports-key": api_key},
            timeout=12,
        )
        _log_sports_response(response=response)
        data = response.json()
        _log_sports_response(data=data)
    except requests.exceptions.Timeout as exc:
        raise RuntimeError("API-SPORTS timeout") from exc
    except requests.exceptions.RequestException as exc:
        raise RuntimeError(f"API-SPORTS request failed: {_safe_error(exc)}") from exc
    except ValueError as exc:
        raise RuntimeError("API-SPORTS returned invalid JSON") from exc

    if response.status_code == 429:
        record_error("apisports", status_code=429)
        raise RuntimeError("API-SPORTS rate limited")
    if response.status_code != 200:
        record_error("apisports", status_code=response.status_code, body=response.text[:200])
        raise RuntimeError(f"API-SPORTS HTTP {response.status_code}: {response.text[:240]}")
    if not isinstance(data, dict):
        raise RuntimeError("API-SPORTS returned invalid data")
    record_success("apisports")
    return data


def _format_fixture(fixture: dict) -> str:
    if not isinstance(fixture, dict):
        return ""
    teams = fixture.get("teams") or {}
    goals = fixture.get("goals") or {}
    info = fixture.get("fixture") or {}
    status = (info.get("status") or {}).get("long", "")
    date = info.get("date", "")
    league = (fixture.get("league") or {}).get("name", "")
    home = (teams.get("home") or {}).get("name", "")
    away = (teams.get("away") or {}).get("name", "")
    score = ""
    if goals.get("home") is not None or goals.get("away") is not None:
        score = f" {goals.get('home')} - {goals.get('away')}"
    if not home or not away:
        return ""
    return _trim(f"{home}{score} {away} | {league} | {status} | {date}", 260)


def _team_search_context(message: str, entities: dict) -> tuple[list, str]:
    candidates = [team["name"] for team in entities.get("teams", []) if team.get("name")]
    if not candidates:
        cleaned = re.sub(
            r"\b(match|matches|fixture|fixtures|score|scores|table|standings|news|latest|today|now|football|soccer|epl|premier league|who scored|club|team|tell me about)\b",
            " ",
            str(message or ""),
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if cleaned:
            candidates.append(cleaned)

    resolved = []
    lines = []
    seen = set()
    for candidate in candidates[:2]:
        try:
            data = _api_sports_get("teams", {"search": candidate})
        except Exception as exc:
            _log(f"Team search failed for '{candidate}': {_safe_error(exc)}")
            continue
        teams = data.get("response") or []
        if not isinstance(teams, list):
            _log("API-SPORTS invalid team search data")
            continue
        for row in teams[:3]:
            team = (row or {}).get("team") or {}
            team_id = team.get("id")
            name = team.get("name")
            country = team.get("country", "")
            if not team_id or not name or team_id in seen:
                continue
            seen.add(team_id)
            resolved.append({"name": name, "id": team_id})
            lines.append(_trim(f"{name} | {country} | id {team_id}", 180))
            break
    context = "Team search context:\n" + "\n".join(f"- {line}" for line in lines) if lines else ""
    return resolved, context


def _team_fixtures_context(team: dict, topic: str) -> str:
    if not team.get("id"):
        return ""
    params = {"team": team["id"]}
    if topic in {"next_match", "prediction", "general"}:
        params["next"] = 5
    elif topic in {"live_score"}:
        params["live"] = "all"
    else:
        params["next"] = 3

    data = _api_sports_get("fixtures", params)
    fixtures = data.get("response") or []
    relevant = []
    for fixture in fixtures:
        teams = fixture.get("teams") or {}
        names = {
            ((teams.get("home") or {}).get("name") or "").lower(),
            ((teams.get("away") or {}).get("name") or "").lower(),
        }
        if team["name"].lower() in names:
            relevant.append(fixture)
    if not relevant:
        return ""
    lines = [line for line in (_format_fixture(fixture) for fixture in relevant[:5]) if line]
    if not lines:
        return ""
    return "Relevant fixtures:\n" + "\n".join(f"- {line}" for line in lines)


def _premier_league_standings_context() -> str:
    data = _api_sports_get("standings", {"league": PREMIER_LEAGUE_ID, "season": CURRENT_SEASON})
    standings = ((data.get("response") or [{}])[0].get("league") or {}).get("standings") or []
    table = standings[0] if standings else []
    if not table:
        return ""
    lines = []
    for row in table[:8]:
        team = (row.get("team") or {}).get("name", "")
        rank = row.get("rank", "")
        points = row.get("points", "")
        form = row.get("form", "")
        lines.append(f"{rank}. {team} - {points} pts - form {form}")
    return "Premier League table context:\n" + "\n".join(f"- {line}" for line in lines)


def sports_context_for_question(message: str) -> str:
    entities = extract_sports_entities(message)
    searched_teams, team_search = _team_search_context(message, entities)
    if searched_teams:
        known_ids = {team.get("id") for team in entities["teams"]}
        for team in searched_teams:
            if team.get("id") not in known_ids:
                entities["teams"].append(team)
                known_ids.add(team.get("id"))
    sections = [
        f"Sports topic: {entities['topic']}",
        "Teams: " + ", ".join(team["name"] for team in entities["teams"]) if entities["teams"] else "Teams: none explicit",
        "Players: " + ", ".join(entities["players"]) if entities["players"] else "Players: none explicit",
        "Competitions: " + ", ".join(comp["name"] for comp in entities["competitions"]) if entities["competitions"] else "Competitions: none explicit",
    ]
    if team_search:
        sections.append(team_search)

    try:
        if entities["topic"] not in {"next_match", "live_score", "prediction", "general", "standings"}:
            for team in entities["teams"][:2]:
                fixtures = _team_fixtures_context(team, entities["topic"])
                if fixtures:
                    sections.append(fixtures)
            if any(comp.get("id") == PREMIER_LEAGUE_ID for comp in entities["competitions"]):
                standings = _premier_league_standings_context()
                if standings:
                    sections.append(standings)
        if entities["topic"] in {"next_match", "live_score", "prediction", "general", "standings"}:
            for team in entities["teams"][:2]:
                fixtures = _team_fixtures_context(team, entities["topic"])
                if fixtures:
                    sections.append(fixtures)
            if entities["topic"] == "live_score" and not entities["teams"]:
                live_scores = _search_api_sports(message)
                if live_scores and live_scores != LIVE_DATA_UNAVAILABLE:
                    sections.append(live_scores)
            if any(comp.get("id") == PREMIER_LEAGUE_ID for comp in entities["competitions"]) or entities["topic"] in {"prediction", "standings"}:
                standings = _premier_league_standings_context()
                if standings:
                    sections.append(standings)
    except Exception as exc:
        _log(f"Relevant sports data lookup failed: {_safe_error(exc)}")

    if entities["topic"] in {"training", "injury", "transfer", "prediction", "general", "next_match"}:
        news = _search_football_news(message, entities)
        if news:
            sections.append(news)

    if len(sections) <= 4:
        return LIVE_DATA_UNAVAILABLE
    return "\n\n".join(sections)


def _search_news_only(query: str) -> str:
    failures = []

    # Layer 1: NEWS_API_1 (primary news API)
    if _configured_news_key():
        try:
            _log("[NEWS PIPELINE] Layer 1: NEWS_API_1")
            context = _search_newsapi(query)
            if context and context != LIVE_DATA_UNAVAILABLE:
                return context
        except Exception as exc:
            reason = f"NEWS_API_1 failed: {_safe_error(exc)}"
            failures.append(reason)
            _log(reason)
    else:
        _log("[NEWS PIPELINE] Layer 1 skipped: NEWS_API_1 not configured")

    # Layer 2: NEWS_API_2 (secondary news API — Currents / Newscatcher)
    if _configured_news_key_2():
        for name, provider in (("Currents", _search_currents), ("Newscatcher", _search_newscatcher)):
            try:
                _log(f"[NEWS PIPELINE] Layer 2: {name} (NEWS_API_2)")
                context = provider(query)
                if context and context != LIVE_DATA_UNAVAILABLE:
                    return context
            except Exception as exc:
                reason = f"{name} (NEWS_API_2) failed: {_safe_error(exc)}"
                failures.append(reason)
                _log(reason)
    else:
        _log("[NEWS PIPELINE] Layer 2 skipped: NEWS_API_2 not configured")

    # Layer 3: TinyFish web search fallback
    _log("[NEWS PIPELINE] Layer 3: TinyFish web search")
    try:
        tf_context = _search_tinyfish(query)
        if tf_context and tf_context != LIVE_DATA_UNAVAILABLE:
            return tf_context
    except Exception as exc:
        reason = f"TinyFish (news fallback) failed: {_safe_error(exc)}"
        failures.append(reason)
        _log(reason)

    if failures:
        _log("[NEWS PIPELINE] All layers failed: " + " | ".join(failures))
    return LIVE_DATA_UNAVAILABLE


def _search_sports_only(query: str) -> str:
    entities = extract_sports_entities(query)
    if entities.get("topic") == "history":
        return LIVE_DATA_UNAVAILABLE

    # Layer 1: SPORTS_API_KEY (dedicated sports API — API-SPORTS / football)
    if _configured_sports_key():
        try:
            _log("[SPORTS PIPELINE] Layer 1: SPORTS_API_KEY")
            context = sports_context_for_question(query)
            if context and context != LIVE_DATA_UNAVAILABLE:
                return context
        except Exception as exc:
            _log(f"[SPORTS PIPELINE] Layer 1 (SPORTS_API_KEY) failed: {_safe_error(exc)}")
    else:
        _log("[SPORTS PIPELINE] Layer 1 skipped: SPORTS_API_KEY not configured")

    # Layer 2: TinyFish web search
    _log("[SPORTS PIPELINE] Layer 2: TinyFish web search")
    try:
        tf_context = _search_tinyfish(query)
        if tf_context and tf_context != LIVE_DATA_UNAVAILABLE:
            return tf_context
    except Exception as exc:
        _log(f"[SPORTS PIPELINE] TinyFish failed: {_safe_error(exc)}")

    return LIVE_DATA_UNAVAILABLE


def strict_live_context(message: str) -> dict:
    message = str(message or "").strip()
    try:
        context = _search_general_web(message)
    except Exception as exc:
        reason = _safe_error(exc)
        _log(f"Strict search route failed: {reason}")
        return {"intent": "search", "context": LIVE_DATA_UNAVAILABLE, "error": reason}

    if not context or context == LIVE_DATA_UNAVAILABLE:
        return {"intent": "search", "context": LIVE_DATA_UNAVAILABLE, "error": "No API provider returned usable data"}
    return {
        "intent": "search",
        "context": f"Live search context gathered at {datetime.now().isoformat()}.\n{context}",
        "error": "",
    }


def live_api_answer(message: str) -> str:
    message = str(message or "").strip()
    request_type = classify_live_request(message)
    context = ""
    if request_type == "sports":
        context = _search_sports_only(message)
    elif request_type == "search":
        context = _search_general_web(message)
    elif request_type == "news":
        context = _search_news_only(message)
    else:
        context = _search_general_web(message)

    if context == LIVE_DATA_UNAVAILABLE or not context:
        return graceful_live_failure(request_type)

    summarized_context = _summarize_with_groq(message, context, request_type)
    if summarized_context:
        return summarized_context

    # Fallback to simple line parsing if Groq summarization fails
    lines = []
    for line in context.splitlines():
        cleaned = line.strip()
        if not cleaned or cleaned.startswith("Live external context gathered"):
            continue
        if cleaned.startswith("Live ") and cleaned.endswith("results:"):
            continue
        if cleaned.startswith("- "):
            lines.append(cleaned[2:])
        if len(lines) >= 5:
            break

    if not lines:
        return "I found live results, but there were no clear details to summarize yet."

    intro = "Here's what I found:"
    if request_type == "sports":
        intro = "Here are the latest sports updates I found:"
    elif request_type == "search":
        intro = "Here's what I found on that topic:"
    elif request_type == "news":
        intro = "Here are the latest news updates I found:"
    return intro + "\n" + "\n".join(f"- {line}" for line in lines)


def get_external_context(message: str) -> str:
    message = str(message or "").strip()
    if not message:
        _log("External context skipped: empty prompt")
        return ""

    contexts = []
    failures = []
    query = message

    _log(f"External context requested for: {query}")

    request_type = classify_live_request(message)
    providers = []
    if request_type == "sports":
        providers.append(("Context-aware sports", sports_context_for_question))
    elif request_type == "news":
        providers.append(("News route", _search_news_only))

    for name, provider in providers:
        try:
            context = provider(query)
            if context and context != LIVE_DATA_UNAVAILABLE:
                contexts.append(context)
                if len(contexts) >= 2:
                    break
        except Exception as exc:
            reason = f"{name} failed: {_safe_error(exc)}"
            failures.append(reason)
            _log(reason)

    if contexts:
        _log(f"External context success via {len(contexts)} provider(s)")
        return (
            f"Live external context gathered at {datetime.now().isoformat()}.\n"
            + "\n\n".join(contexts)
        )

    if failures:
        _log("External fallback trigger reason: " + " | ".join(failures))
    else:
        _log("External fallback trigger reason: no provider returned results")
    return LIVE_DATA_UNAVAILABLE
