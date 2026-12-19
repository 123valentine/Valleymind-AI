"""Semantic Capability Router â€” single entry point for user request classification.

Architecture (layered routing):
    Priority 1: Explicit UI hints   (source field from frontend â€” zero cost)
    Priority 2: Metadata analysis   (attachments, message shape â€” zero cost)
    Priority 3: Semantic LLM call   (only when genuinely ambiguous)

The router ONLY decides.  It never generates content.
app.py receives the RouteDecision and dispatches to the correct pipeline(s).

There is exactly one Capability enum â€” imported from provider_manager.
There is exactly one output type   â€” RouteDecision(capabilities, confidence, reasoning).

A single user request can trigger MULTIPLE capabilities.
Example: "Explain neural networks and create an infographic"
    â†’ capabilities=["text", "image"]

Extending with new capabilities:
    1. Add a value to Capability in provider_manager.py.
    2. Describe it in _CLASSIFY_PROMPT below.
    3. Add a dispatch branch in app.py.
    No changes to the router class itself are needed.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Optional

from core.provider_manager import Capability
from core.activity_v2 import track_activity


# â”€â”€ RouteDecision â€” the only output of the router â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@dataclass(frozen=True)
class RouteDecision:
    """Immutable routing decision.  No Flask, no generation, no ProviderManager.

    ``needs_search`` / ``search_query`` carry contextual follow-up research
    instructions from :meth:`CapabilityRouter._needs_contextual_research` to the
    response pipeline.  They default to empty/false so every existing 3-argument
    construction (and test) keeps working unchanged.
    """
    capabilities: tuple[Capability, ...]
    confidence: float
    reasoning: str
    needs_search: bool = False
    search_query: str = ""

    def get(self, key: str, default=None):
        """Dict-style access so callers can use ``route.get("needs_search")``."""
        if hasattr(self, key):
            return getattr(self, key)
        return default

    def to_dict(self) -> dict:
        return {
            "capabilities": tuple(c.value if hasattr(c, "value") else c for c in self.capabilities),
            "confidence": self.confidence,
            "reasoning": self.reasoning,
            "needs_search": self.needs_search,
            "search_query": self.search_query,
        }


# â”€â”€ Classification prompt (used only at Priority 3) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

_CLASSIFY_PROMPT = """\
You are an intent classifier for an AI assistant.  Given a user message,
determine WHICH capabilities they are requesting.  A single request can
require MULTIPLE capabilities served together.

Available capabilities (use the exact string values):
  text   â€” conversation, questions, explanations, opinions, advice,
           brainstorming, facts, emotional support, search queries,
           code questions asked alongside conversation, or any request
           that benefits from a written explanation or discussion.
  image  â€” user wants a NEW visual CREATED/GENERATED: illustration,
           artwork, original design, poster, flyer, banner, meme, diagram,
           visual concept, mockup, painting, drawing, render, or a newly
           designed logo/artwork (creative generation).
           Also: "visualize this concept", "imagine this scene",
           "turn into art", "design a poster/flyer", "draw/create/generate/make an image".
           IMPORTANT: Do NOT classify as image when the user wants to SEE or
           FIND a real-world logo, product photo, person, place, brand image,
           or screenshot (e.g. "show me the Nike logo", "photo of iPhone",
           "ChatGPT logo"). For those, use ["text"] â€” never generate fake
           images of real entities.
  video  â€” user wants a VIDEO or animation: movie, clip, footage, timelapse,
           cinematic scene, animated sequence, motion graphics,
           animated birthday invitation, turning an image into motion,
           "make a video", "create a video of", "animate this",
           "turn into a video", "show this in motion".
  audio  â€” user wants music, sound effects, or audio content.
  code   â€” user's PRIMARY intent is to have code written, debugged,
           explained, reviewed, or refactored.

Classification rules:
  1. Classify by intent, not by surface keywords.
  2. If the user attached an image ([Image attached] tag), classify
     based on the TEXT â€” sending an image â‰  asking to generate one.
  3. If ambiguous, default to ["text"] (safest).
  4. Code as a side question inside conversation â†’ ["text"].
     Code as the primary request â†’ ["code"].

MULTI-CAPABILITY examples:
  "Explain what a neural network is and create an infographic."
      â†’ ["text", "image"]
  "Design a birthday flyer for John with instructions on how to customize it."
      â†’ ["text", "image"]
  "Create a realistic lion."
      â†’ ["image"]
  "Generate a 3D model of a futuristic city and explain the design choices."
      â†’ ["text", "image"]
  "Explain quantum physics."
      â†’ ["text"]
  "Show me a picture of a sunset over the ocean."
      â†’ ["image"]
  "Write me a song and generate the audio."
      â†’ ["text", "audio"]
  "Create a cinematic video of a lion walking through the jungle."
      â†’ ["video"]
  "Generate an animated birthday invitation and explain what it shows."
      â†’ ["text", "video"]
  "Turn this image into a moving video."
      â†’ ["video"]
  "Create a realistic 10-second video of a futuristic city."
      â†’ ["video"]
  "Make a video showing how to bake a cake, with step-by-step narration."
      â†’ ["text", "video"]

Rules for combining:
  - "text" + any media = the text explains or contextualizes the media.
  - If the user only wants a visual/audio with no explanation, use
    the media capability ALONE.
  - If the user asks for BOTH explanation AND visual, include BOTH.
  - When in doubt about whether explanation is wanted, include "text".

Respond with ONLY a JSON object (no markdown fences, no explanation):
{"capabilities": ["<cap1>", "<cap2>", ...], "confidence": <0.0-1.0>, "reasoning": "<one sentence>"}"""


# â”€â”€ Contextual entity / plot follow-up detection â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

_FOLLOWUP_CUE_RE = re.compile(
    r"\b(?:let'?s talk about|talk about|what happened|who directed|director|"
    r"season\s*2|episode|plot|character|boyfriend|girlfriend|compare|compared|"
    r"mention|list|recommend|top|best|versus|vs\.?|three\s+a\.?i\.?s?)\b",
    re.IGNORECASE,
)
_ENTITY_NOUN_RE = re.compile(
    r"\b(?:movies?|films?|tv|series|shows?|episodes?|books?|novels?|anime|manga|"
    r"games?|songs?|albums?|artists?|singers?|actors?|actresses?|directors?|"
    r"celebrit(?:y|ies)|club|team|football|products?|brands?|a\.?i\.?s?|llms?|"
    r"models?|apps?|tools?|software|companies)\b",
    re.IGNORECASE,
)
_CONTEXT_DEICTIC_RE = re.compile(
    r"\b(?:this|that|it|they|them|those|these|the|same|earlier|before)\b",
    re.IGNORECASE,
)
_CODE_ONLY_RE = re.compile(
    r"\b(?:code|function|python|javascript|typescript|debug|refactor|compile|"
    r"stack trace|error message|sql query|regex|unit test)\b",
    re.IGNORECASE,
)
_MEMORY_ONLY_RE = re.compile(
    r"(?:\b(?:my|mine|me|i)\b.*\b(?:name|birthday|job|wife|husband|address)\b)|"
    r"(?:\b(?:remember|forget|recall)\b.*\b(?:my|me|i)\b)",
    re.IGNORECASE,
)
_QUERY_STOPWORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "do", "does", "did", "of",
    "to", "in", "on", "for", "and", "or", "it", "its", "this", "that", "these",
    "those", "them", "they", "about", "me", "my", "please", "tell", "what",
    "who", "when", "where", "why", "how", "can", "you", "i", "let", "lets",
    "s", "t", "just", "with", "from", "there", "happened", "talk",
})


# â”€â”€ Deterministic image-generation intent detection â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# Zero-latency structural check (runs before the LLM classifier at P3) so
# that explicit requests to generate/create/draw/render/design/edit a visual
# always activate the [image] pipeline.  A generation verb must appear close
# to an image/media noun to avoid false positives on ordinary chat.
_IMAGE_GEN_VERBS = (
    r"\b(generate|create|draw|render|paint|design|make|produce|sketch|illustrate|"
    r"imagine|compose|craft|build|edit|restyle|recolor)\b"
)
_IMAGE_NOUNS = (
    r"\b(image|picture|photo|portrait|illustration|artwork|poster|logo|wallpaper|"
    r"banner|flyer|visual|graphic|icon|scene|character|avatar|headshot|mockup|diagram|"
    r"cityscape|landscape|painting|sketch|clipart|infographic|render|design)\b"
)
_IMAGE_GENERATION_RE = re.compile(
    r"(?:" + _IMAGE_GEN_VERBS + r".{0,80}?" + _IMAGE_NOUNS + r"|"
     + _IMAGE_NOUNS + r".{0,40}?" + _IMAGE_GEN_VERBS + r")",
    re.IGNORECASE,
)
# The user only wants a text prompt to paste elsewhere â€” never generate.
_TEXT_ONLY_PROMPT_RE = re.compile(
    r"\b(write|give|provide|make|draft|compose)\s+(?:me\s+)?(?:a\s+)?"
    r"(?:midjourney|dalle|stable diffusion|ai\s+)?(?:image\s+)?prompt\b",
    re.IGNORECASE,
)


def _is_image_generation(text: str) -> bool:
    """True when the text asks to generate/create/draw/render/design/edit a visual."""
    return bool(_IMAGE_GENERATION_RE.search(text or ""))


def _is_text_only_prompt(text: str) -> bool:
    """True when the user only wants a text prompt to paste into another tool."""
    return bool(_TEXT_ONLY_PROMPT_RE.search(text or ""))


# â”€â”€ Automatic research triggers (no explicit "search" needed) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# Fact-checkable claims/rumours, sports outcomes, and movie/TV/character
# lookups should be grounded against the live web so the assistant can verify
# rather than guess. These are structural checks (zero latency) and only ever
# add the TEXT capability plus a search directive â€” they never force media
# generation.
_AUTO_SEARCH_CLAIM_RE = re.compile(
    r"(?:\bi\s+(?:saw|read|heard|found|noticed)\s+"
    r"(?:online|on\s+the\s+internet|somewhere|that)\b)|"
    r"(?:\bis\s+it\s+(?:true|correct|accurate|real)\s+that\b)|"
    r"(?:\b(?:fact[-\s]?check|debunk|verify|confirm)\b)|"
    r"(?:\b(?:they|people|folks|everyone)(?:'re|\u2019re|\s+are)\s+saying\b)|"
    r"(?:\b(?:there(?:'s|\u2019s|\s+is|\s+are)\s+(?:a\s+)?"
    r"(?:rumou?rs?|reports?|claims?|news)\b))|"
    r"(?:\b(?:rumou?r|allegedly|supposedly|apparently)\b)",
    re.IGNORECASE,
)
_SPORTS_RE = re.compile(
    r"\b(?:matches?|fixtures?|scoreline|scores?|standings|league\s+table|"
    r"transfers?|transfer\s+(?:news|rumou?rs?)|signed|signing|goals?|kick[-\s]?off|"
    r"won|beat|defeated|lost\s+to|drew\s+with|"
    r"premier\s+league|champions\s+league|la\s+liga|serie\s+a|bundesliga|ligue\s+1|"
    r"world\s+cup|euros?|copa\s+america|nba|nfl|mlb|nhl|ipl|cricket|tennis|"
    r"wimbledon|formula\s*1|f1|grand\s+prix|ufc|boxing)\b",
    re.IGNORECASE,
)
_SPORTS_OUTCOME_RE = re.compile(
    r"\b(?:won|lost|beat|defeated|drew|draw|scored|scores?|results?|fixtures?|"
    r"standings|table|transfers?|signed|signing|matches?|game\s+\d*)\b",
    re.IGNORECASE,
)
_MEDIA_LOOKUP_RE = re.compile(
    r"\b(?:movies?|films?|tv\s+shows?|tv\s+series|series|shows?|episodes?|"
    r"actors?|actresses?|cast|characters?|scenes?|plot|ending|trailer|"
    r"directors?|season\s*\d*|cinema|netflix|hbo|disney\+)\b",
    re.IGNORECASE,
)
_MEDIA_INQUIRY_RE = re.compile(
    r"\b(?:who|whom|what|when|where|why|how|which|describe|explain|tell|"
    r"name|names|identify|summari[sz]e|recap|plot|incidents?|happens?|happened|"
    r"about|based\s+on|starring|played\s+by|appeared\s+in)\b",
    re.IGNORECASE,
)
_DOWNLOAD_INSTALL_RE = re.compile(
    r"\b(?:download|install|get\s+the\s+link|get\s+(?:me\s+)?(?:a\s+)?link|"
    r"official\s+site|official\s+website|desktop\s+app|download\s+link|"
    r"where\s+(?:can\s+i|to)\s+(?:download|get|install)|"
    r"how\s+(?:do\s+i|can\s+i)\s+(?:download|get|install))\b",
    re.IGNORECASE,
)
_AUTO_SEARCH_EXCLUDE_RE = re.compile(
    r"^\s*(?:how\s+are\s+you|how'?s\s+it\s+going|what'?s\s+up|who\s+are\s+you|"
    r"what\s+are\s+you|thanks?|thank\s+you|good\s+(?:morning|afternoon|evening))\b",
    re.IGNORECASE,
)
_AUTO_SEARCH_PERSONAL_RE = re.compile(
    r"^\s*(?:i|we|my|our|me)\b[\s\S]{0,40}\b(?:won|lost|beat|played|scored)\b",
    re.IGNORECASE,
)
_AUTO_SEARCH_OPINION_RE = re.compile(
    r"\b(?:your|you)\b[\s\S]{0,30}\b(?:favou?rite|prefer|think\s+of|opinion)\b|"
    r"\b(?:what|which)\b[\s\S]{0,25}\b(?:should\s+i|do\s+you\s+recommend)\b",
    re.IGNORECASE,
)


def _auto_web_search(message: str, history=None) -> dict:
    """Detect messages that should be grounded with a live web search.

    Covers explicit fact-checkable claims/rumours, sports outcomes/fixtures/
    transfers/standings, and movie/TV/actor/character/scene inquiries â€” none of
    which require the user to type the word "search". Returns
    ``{"needs_search", "search_query", "reason"}``. Deterministic and
    latency-free so it can run before the semantic classifier.
    """
    text = str(message or "").strip()
    if not text:
        return {"needs_search": False, "search_query": "", "reason": "empty"}
    if _AUTO_SEARCH_EXCLUDE_RE.match(text):
        return {"needs_search": False, "search_query": "", "reason": "greeting"}
    # Never hijack a generation request or a personal opinion question.
    if _is_image_generation(text) and not _is_text_only_prompt(text):
        return {"needs_search": False, "search_query": "", "reason": "media generation"}
    if _AUTO_SEARCH_OPINION_RE.search(text):
        return {"needs_search": False, "search_query": "", "reason": "personal opinion"}

    # Attached media analysis: ground visual media discussions in live web search.
    if "[Attached Video Analysis]" in text or "[Attached Image Analysis]" in text:
        _m = re.search(
            r"\[(Attached (?:Video|Image) Analysis)\]\s*(.+?)(?=\n\n\[(?:Attached |Video attachments|The user also uploaded)|\n\nUser note:|\Z)",
            text, re.DOTALL | re.IGNORECASE,
        )
        _analysis = (_m.group(2) or "").strip() if _m else ""
        # Also collect all attached analysis blocks (image + video) for grounding.
        _analysis_blocks = []
        for _am in re.finditer(
            r"\[(Attached (?:Video|Image) Analysis)\]\s*(.+?)(?=\n\n\[(?:Attached |Video attachments|The user also uploaded)|\n\nUser note:|\Z)",
            text, re.DOTALL | re.IGNORECASE,
        ):
            _analysis_blocks.append((_am.group(2) or "").strip())
        _analysis_all = "\n".join([b for b in _analysis_blocks if b]).strip() or _analysis
        _user_q = re.sub(
            r"\n\n\[(?:Attached (?:Video|Image) Analysis|Attached Document Context)\][\s\S]*?(?=\n\n(?:User note:|\[Attached )|\Z)",
            " ", text, flags=re.IGNORECASE,
        )
        _user_q = re.sub(r"\n\n(?:Video attachments|The user also uploaded \d+ video\(s\).*)\Z", " ", _user_q, flags=re.IGNORECASE | re.DOTALL)
        _user_q = re.sub(r"\s+", " ", _user_q).strip()
        _verify = bool(re.search(
            r"\b(?:verify|fact[- ]?check|confirm|is\s+this\s+(?:true|the\s+truth|real|fake|authentic)|real\s+or\s+fake|true\s+or\s+false|did\s+this\s+(?:really\s+)?happen|is\s+this\s+accurate|hoax|misleading)\b",
            text, re.IGNORECASE,
        ))
        _identify_media = bool(re.search(
            r"\b(?:names?\s+of\s+(?:this|the|these|those)\s+(?:movies?|films?|shows?|series|clips?|videos?|songs?)|what\s+(?:movies?|films?|shows?|series|clips?|videos?|songs?)\b|which\s+(?:movies?|films?|shows?|series|clips?|videos?|songs?)\b|identify\s+(?:this|the|these|those)?\s*(?:movies?|films?|shows?|series|clips?|videos?|scenes?|persons?|actors?|actresses?|characters?)?|what\s+(?:is|are)\s+(?:this|these|those)\s+(?:movies?|films?|shows?|series|clips?|videos?)|find\s+(?:this|the|these|those)\s+(?:movies?|films?|shows?|series|clips?|videos?))\b",
            (_user_q + " " + text), re.IGNORECASE,
        ))
        _quoted = []
        for _qm in re.finditer(r"[\"“”']([^\"“”'\n]{6,160})[\"“”']", _analysis_all):
            _qv = re.sub(r"\s+", " ", (_qm.group(1) or "").strip())
            if _qv and _qv.lower() not in {q.lower() for q in _quoted}:
                _quoted.append(_qv)
        _handles = []
        for _hm in re.finditer(r"(?<!\w)@([A-Za-z0-9_\.]{2,40})", _analysis_all):
            _hv = "@" + _hm.group(1)
            if _hv.lower() not in {h.lower() for h in _handles}:
                _handles.append(_hv)
        _claim_in_media = bool(_AUTO_SEARCH_CLAIM_RE.search(_analysis_all)) or bool(_AUTO_SEARCH_CLAIM_RE.search(text))
        _public_claim = bool(re.search(
            r"\b(?:breaking|news|report(?:ed|s|edly)?|announce(?:d|ment)?|claim(?:s|ed)?|alleg(?:e|ed|es)|official|government|president|minister|election|war|attack|killed|died|arrested|lawsuit|court|ban(?:ned)?|viral|screenshot says|footage shows)\b",
            _analysis_all, re.IGNORECASE,
        ))
        _discussion = bool(re.search(
            r"\b(?:what\s+did\b.+\bsay|what\s+was\s+said|tell\s+me\s+about|conference|press\s+conference|interview|after\b|news|who\s+is|who\s+was|what\s+happened|explain\s+this|latest|update|context|background|ongoing|discussion|match|game|vs\.?|versus|dribbl(?:e|ed|ing)|goal|scored|transfer|said\s+after)\b",
            (_user_q + " " + _analysis_all), re.IGNORECASE,
        ))
        _named_entity = bool(re.search(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,3})\b", (_user_q + " " + _analysis_all[:500])))
        _id_tokens = " ".join((_quoted[:3] + _handles[:2])).strip()
        _name_clue = ""
        if _identify_media and not _id_tokens:
            _nm = re.search(r"\b(?:played by|portrayed by|actor|actress|character|starring|as)\s+([A-Z][A-Za-z'.-]+(?:\s+[A-Z][A-Za-z'.-]+){0,3})", _analysis_all)
            if _nm:
                _name_clue = _nm.group(1).strip()
            if not _name_clue:
                _nm2 = re.search(r"\b(?:title|movie|film|show|series|episode)\s*[:\-]\s*([A-Za-z0-9][^\n,]{2,60})", _analysis_all, re.IGNORECASE)
                if _nm2:
                    _name_clue = _nm2.group(1).strip()
            if not _name_clue:
                # explicit named entity in the analysis (not from generic user question)
                _nm3 = re.search(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,3})\b", _analysis_all)
                if _nm3:
                    _cand = _nm3.group(1).strip()
                    if _cand.lower() not in {"image", "video", "scene", "analysis", "the", "this"}:
                        _name_clue = _cand
        _has_concrete_media_clue = bool(_id_tokens or _name_clue)
        _needs = _verify or _claim_in_media or _public_claim or _discussion or (_named_entity and bool(re.search(r"\b(?:who|what|when|where|why|how|tell|explain|news|latest|update|said|after|match|game|vs|interview|conference)\b", _user_q, re.IGNORECASE)))
        if _identify_media:
            _needs = _has_concrete_media_clue
        if _needs:
            _claim_line = ""
            for _ln in _analysis_all.splitlines():
                _ln = _ln.strip(" -*#\t")
                if len(_ln) < 12:
                    continue
                if re.search(r"\b(claim|headline|caption|subtitle|on[- ]screen|says?|shows?|reports?|breaking|announc|alleges?|according to|states?|conference|interview|match|goal|dribbl|vs\.?|versus)\b", _ln, re.IGNORECASE) or _AUTO_SEARCH_CLAIM_RE.search(_ln):
                    _claim_line = _ln
                    break
            if not _claim_line:
                for _ln in _analysis_all.splitlines():
                    _ln = _ln.strip(" -*#\t")
                    if len(_ln) >= 20:
                        _claim_line = _ln
                        break
            if _identify_media:
                _query = (_user_q + " " + _id_tokens + " " + _name_clue + " " + _claim_line).strip() or _user_q or _analysis_all[:200]
                _reason = "Media clip/movie identification needs live search"
            else:
                _query = (_user_q + " " + _claim_line).strip() or _user_q or _analysis_all[:200]
                _reason = "Media analysis verification/fact-check" if _verify else "Attached media visual context/news search"
            _query = re.sub(r"\s+", " ", _query).strip()[:280]
            return {"needs_search": True, "search_query": _query, "reason": _reason}


    claim = bool(_AUTO_SEARCH_CLAIM_RE.search(text))
    sports = bool(_SPORTS_RE.search(text)) and bool(_SPORTS_OUTCOME_RE.search(text))
    if sports and _AUTO_SEARCH_PERSONAL_RE.match(text) and not re.search(r"[?ï¼Ÿ]", text):
        # "I won my match" is personal news, not a lookup.
        sports = False
    media = bool(_MEDIA_LOOKUP_RE.search(text)) and bool(_MEDIA_INQUIRY_RE.search(text))
    download = bool(_DOWNLOAD_INSTALL_RE.search(text))

    if not (claim or sports or media or download):
        return {"needs_search": False, "search_query": "", "reason": ""}

    query = text
    topic = _active_topic_from_history(history, limit=6) if history else ""
    if topic and topic.lower() not in text.lower() and re.search(
        r"\b(?:it|this|that|they|them|the\s+movie|the\s+film|the\s+show|the\s+scene)\b",
        text, re.IGNORECASE,
    ):
        query = f"{topic} {text}"

    if download:
        reason = "Download/install request needs official source"
    elif claim:
        reason = "Fact-checkable claim needs live verification"
    elif sports:
        reason = "Sports result/fixture lookup needs live data"
    else:
        # If attached visual analysis exists, avoid noisy generic trending-search
        # lookups unless the message/analysis contains concrete clues.
        if "[Attached Video Analysis]" in text or "[Attached Image Analysis]" in text:
            _analysis_all = ""
            for _am in re.finditer(
                r"\[(Attached (?:Video|Image) Analysis)\]\s*(.+?)(?=\n\n\[(?:Attached |Video attachments|The user also uploaded)|\n\nUser note:|\Z)",
                text, re.DOTALL | re.IGNORECASE,
            ):
                _analysis_all += ("\n" + (_am.group(2) or ""))
            _analysis_all = _analysis_all.strip()
            _quoted = re.search(r"[\"“”']([^\"“”'\n]{6,160})[\"“”']", _analysis_all)
            _handle = re.search(r"(?<!\w)@[A-Za-z0-9_\.]{2,40}", _analysis_all)
            _name_clue = re.search(r"\b(?:title|movie|film|show|series|episode|played by|portrayed by|actor|actress|character|starring)\s*[:\-]?\s*([A-Z][A-Za-z0-9'.:-]{1,60})", _analysis_all, re.IGNORECASE)
            _named_entity = re.search(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,3})\b", _analysis_all)
            _has_concrete = bool(_quoted or _handle or _name_clue or _named_entity)
            if not _has_concrete:
                return {"needs_search": False, "search_query": "", "reason": "Attached media lacks concrete search clues; rely on visual analysis"}
        reason = "Movie/TV/character lookup needs live details"
    return {"needs_search": True, "search_query": query, "reason": reason}


def _history_text(history, limit: int = 6) -> str:
    """Flatten the last ``limit`` turns into a compact classifier string."""
    if not history:
        return ""
    if isinstance(history, str):
        return history[-4000:]
    turns = []
    for turn in history[-limit:]:
        if isinstance(turn, dict):
            role = str(turn.get("role") or "user").capitalize()
            content = str(turn.get("content") or turn.get("text") or "").strip()
        else:
            role, content = "User", str(turn).strip()
        if content:
            turns.append(f"{role}: {content[:400]}")
    return "\n".join(turns)


def _active_topic_from_history(history, limit: int = 6) -> str:
    """Best-effort extraction of the movie/show/entity currently being discussed."""
    if not history:
        return ""
    turns = list(history)[-limit:] if not isinstance(history, str) else [history]

    def _content(turn):
        if isinstance(turn, dict):
            return str(turn.get("content") or turn.get("text") or "")
        return str(turn or "")

    def _is_user(turn):
        if isinstance(turn, dict):
            return str(turn.get("role") or "user").lower() != "assistant"
        return True

    invalid = {
        "i", "you", "he", "she", "it", "they", "them", "we", "that", "this",
        "these", "those", "the", "yes", "yh", "yeah", "ok", "okay", "what",
        "who", "and", "but", "so", "because", "there", "here",
        "tell", "me", "about", "please", "can", "could", "would", "should",
        "help", "look", "looking", "give", "find", "name", "list", "when",
        "where", "why", "how", "your", "mine", "ours", "theirs", "just",
        "also", "maybe", "thanks", "thank", "does", "did", "do", "is", "are",
        "was", "were", "will", "have", "has", "had", "from", "with", "into",
        "after", "before", "then", "than",
    }
    title_re = re.compile(
        r"[ã€Šâ€œ\"']([^ã€‹â€\"']{2,80})[ã€‹â€\"']|"
        r"\b((?:[A-Z0-9][\w'&-]*\s+){1,6}[A-Z0-9][\w'&-]*|[A-Z][\w'&-]{3,})\s*(?:\(\d{4}\))?"
    )
    entity_context_re = re.compile(
        r"\b(?:movie|film|show|series|anime|book|novel|game|song|club|team|brand|"
        r"product|a\.?i\.?|model)\b[\s:-]+(?:about\s+)?([^.,!?;\n]{2,70})",
        re.IGNORECASE,
    )
    # Prefer the user's own turns; assistant phrasing ("That sounds likeâ€¦") is
    # a poor source for a search topic.
    ordered = [t for t in reversed(turns) if _is_user(t)] + [t for t in reversed(turns) if not _is_user(t)]
    for turn in ordered:
        content = re.sub(
            r"^(?:User|Assistant|Marcus|Angelina|Elena):\s*",
            "", _content(turn).strip(), flags=re.IGNORECASE,
        )
        m = entity_context_re.search(content)
        if m:
            candidate = m.group(1).strip()
            if candidate.lower() not in invalid:
                return candidate[:80]
        for m in title_re.finditer(content):
            candidate = (m.group(1) or m.group(2) or "").strip()
            if candidate and candidate.lower() not in invalid:
                return candidate[:80]
    return ""


# â”€â”€ Router â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

class CapabilityRouter:
    """Layered semantic router.  Only decides, never generates.

    Every ``classify`` call is stateless and independent.
    """

    def classify(
        self,
        message: str,
        *,
        has_image: bool = False,
        has_video: bool = False,
        source: Optional[str] = None,
        history: Optional[list] = None,
    ) -> RouteDecision:
        """Classify a user request into one or more routing capabilities.

        Parameters
        ----------
        message   : raw user text.
        has_image : whether the user attached an image to this message.
        source    : explicit UI hint ("image_modal", "video_tool", â€¦).
        history   : recent conversation turns (dicts with role/content, or strings).
                    Used to resolve indirect entity/plot follow-ups into a
                    standalone, searchable query.

        Returns
        -------
        RouteDecision â€” capabilities, confidence, reasoning.
        """
        start = time.perf_counter()

        # An attached video is source footage for the chat-side edit bridge,
        # never a prompt for text-to-video generation. The private marker is
        # appended only to the outbound message, so it is authoritative here.
        attached_video = has_video or bool(
            re.search(r"\[VIDEO_ATTACHED:", str(message or ""), re.IGNORECASE)
        )
        if attached_video:
            # Keep the attached clip on the edit/vision path (TEXT), but still
            # allow a movie/character/claim question about it to be grounded by
            # a live web search.
            _video_auto = _auto_web_search(message, history)
            decision = RouteDecision(
                capabilities=(Capability.TEXT,),
                confidence=1.0,
                reasoning="Attached video is edited in place by /api/editing/run",
                needs_search=bool(_video_auto.get("needs_search")),
                search_query=_video_auto.get("search_query", ""),
            )
            self._log(decision, start)
            return decision

        with track_activity("request_understanding"):
            # â”€â”€ Priority 1: explicit UI hints (zero latency) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
            decision = self._p1_ui_hints(source)
            if decision:
                self._log(decision, start)
                return decision

            # â”€â”€ Automatic research triggers (zero latency) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
            # Claims/rumours, sports outcomes and movie/character lookups are
            # grounded against the live web without the user typing "search".
            auto = _auto_web_search(message, history)
            if auto.get("needs_search"):
                decision = RouteDecision(
                    capabilities=(Capability.TEXT,),
                    confidence=0.87,
                    reasoning=auto.get("reason", "Automatic web verification"),
                    needs_search=True,
                    search_query=auto.get("search_query", ""),
                )
                self._log(decision, start)
                return decision

            # â”€â”€ Contextual entity/plot follow-ups (zero latency) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
            # A follow-up such as "who directed it?" is meaningless on its own;
            # resolve it against recent turns and force a grounded web search.
            contextual = self._needs_contextual_research(message, history)
            if contextual.get("needs_search"):
                decision = RouteDecision(
                    capabilities=(Capability.TEXT,),
                    confidence=0.88,
                    reasoning=contextual.get("reason", "Contextual entity follow-up"),
                    needs_search=True,
                    search_query=contextual.get("search_query", ""),
                )
                self._log(decision, start)
                return decision

            # â”€â”€ Priority 2: metadata / structural analysis (zero latency) â”€
            decision = self._p2_metadata(message, has_image)
            if decision:
                self._log(decision, start)
                return decision

            # â”€â”€ Priority 3: semantic LLM classification â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
            decision = self._p3_semantic(message, has_image, history)
            self._log(decision, start)
            return decision

    # â”€â”€ Contextual follow-up research â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    @staticmethod
    def _needs_contextual_research(message: str, history=None) -> dict:
        """Detect entity/plot follow-ups and build a standalone search query.

        Inspects the current turn plus the last 4â€“6 history turns. Returns a
        dict with ``needs_search``, ``search_query`` and ``reason``. Pure code
        generation and explicit memory-only questions are deliberately ignored.
        """
        text = str(message or "").strip()
        if not text:
            return {"needs_search": False, "search_query": "", "reason": "empty"}

        has_code_intent = bool(_CODE_ONLY_RE.search(text))
        has_entity = bool(_ENTITY_NOUN_RE.search(text))
        if has_code_intent and not has_entity:
            return {"needs_search": False, "search_query": "", "reason": "code request"}
        if _MEMORY_ONLY_RE.search(text):
            return {"needs_search": False, "search_query": "", "reason": "memory-only question"}

        context = _history_text(history, limit=6)
        cue = bool(_FOLLOWUP_CUE_RE.search(text))
        deictic = bool(_CONTEXT_DEICTIC_RE.search(text))
        list_request = bool(
            re.search(r"\b(?:mention|list|recommend|compare|top|best|three|3)\b", text, re.IGNORECASE)
            and has_entity
        )
        followup = bool(cue and (has_entity or deictic) and (context or has_entity))
        entity_question = bool(has_entity and re.search(r"[?ï¼Ÿ]\s*$", text))

        if not (list_request or followup or entity_question):
            return {"needs_search": False, "search_query": "", "reason": "no contextual entity clue"}

        topic = _active_topic_from_history(history, limit=6)
        if topic and not _ENTITY_NOUN_RE.search(topic):
            history_entity = _ENTITY_NOUN_RE.search(context)
            if history_entity:
                topic = f"{history_entity.group(0).lower()} {topic}"
        clues = [
            word for word in re.findall(r"[A-Za-z][A-Za-z0-9'&-]{1,}", text)
            if word.lower() not in _QUERY_STOPWORDS
        ]
        parts = []
        for part in [topic] + clues:
            part = part.strip()
            if part and part.lower() not in [p.lower() for p in parts]:
                parts.append(part)
        query = " ".join(parts) if parts else text
        reason = "Contextual entity follow-up" if (followup or list_request) else "Entity research question"
        return {
            "needs_search": True,
            "search_query": query,
            "reason": reason,
            "active_topic": topic,
        }

    # â”€â”€ P1: explicit UI hints â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    @staticmethod
    def _p1_ui_hints(source: Optional[str]) -> Optional[RouteDecision]:
        """Map explicit frontend tool-mode flags to capabilities."""
        if source == "image_modal":
            return RouteDecision((Capability.IMAGE,), 1.0, "Explicit image generation from UI")
        if source == "video_tool":
            return RouteDecision((Capability.VIDEO,), 1.0, "Explicit video generation from UI")
        if source == "audio_tool":
            return RouteDecision((Capability.AUDIO,), 1.0, "Explicit audio generation from UI")
        return None

    # â”€â”€ P2: metadata / structural analysis â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    @staticmethod
    def _p2_metadata(message: str, has_image: bool) -> Optional[RouteDecision]:
        """Resolve obvious cases from message shape alone â€” no LLM needed."""
        text = (message or "").strip()

        # Empty body with nothing attached â†’ safe default to chat
        if not text and not has_image:
            return RouteDecision((Capability.TEXT,), 1.0, "Empty message defaults to chat")

        # Image attached but no text â†’ user is sharing, not generating
        if not text and has_image:
            return RouteDecision((Capability.TEXT,), 0.9, "Image attachment without text intent â€” treating as chat")

        # â”€â”€ Deterministic image-generation intent (zero latency) â”€â”€â”€â”€â”€â”€
        # Explicit requests to generate/create/draw/render/design/edit a
        # visual always activate the [image] pipeline, unless the user is
        # only asking for a text prompt to paste elsewhere.
        if _is_image_generation(text) and not _is_text_only_prompt(text):
            return RouteDecision((Capability.IMAGE,), 1.0, "Deterministic image-generation intent")

        return None  # genuinely ambiguous â†’ escalate to P3

    # â”€â”€ P3: semantic LLM classification â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    def _p3_semantic(self, message: str, has_image: bool, history=None) -> RouteDecision:
        """Use the application's LLM provider cluster to classify intent."""
        classified_message = message.strip()
        context = _history_text(history, limit=6)
        if context:
            classified_message = (
                "[Recent conversation context (use it to resolve follow-ups)]\n"
                + context + "\n\n[Latest message]\n" + classified_message
            )
        if has_image:
            classified_message = (
                "[Note: The user attached an image to this message.  "
                "They are SENDING an image, not requesting generation.  "
                "Classify based on the TEXT intent only.]\n"
                + classified_message
            )

        messages = [
            {"role": "system", "content": _CLASSIFY_PROMPT},
            {"role": "user", "content": classified_message},
        ]

        try:
            from core.brain import _call_llm_cluster
            raw, _meta = _call_llm_cluster(messages, timeout=10)
            return self._parse_json(raw)
        except Exception as exc:
            print(f"[Router] LLM classification failed: {exc}")
            return RouteDecision((Capability.TEXT,), 0.0, f"Classification failed â€” defaulting to text: {exc}")

    # â”€â”€ Response parsing â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    @staticmethod
    def _parse_json(raw: str) -> RouteDecision:
        """Extract a RouteDecision from the LLM's JSON response."""
        cleaned = raw.strip()
        # Strip markdown fences
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

        data: dict = {}
        try:
            data = json.loads(cleaned)
        except (json.JSONDecodeError, ValueError):
            m = re.search(r"\{.*\}", cleaned, re.DOTALL)
            if m:
                try:
                    data = json.loads(m.group())
                except (json.JSONDecodeError, ValueError):
                    pass

        confidence = max(0.0, min(1.0, float(data.get("confidence", 0.5))))
        reasoning = str(data.get("reasoning", "No reasoning provided")).strip()

        # Parse capabilities â€” handle both old single-value and new array format
        raw_caps = data.get("capabilities") or data.get("capability") or "text"
        if isinstance(raw_caps, str):
            raw_caps = [raw_caps]

        capabilities: list[Capability] = []
        for cap_str in raw_caps:
            cap_str = str(cap_str).strip().lower()
            try:
                capabilities.append(Capability(cap_str))
            except ValueError:
                print(f"[Router] Unknown capability '{cap_str}' â€” skipping")

        if not capabilities:
            capabilities = [Capability.TEXT]

        return RouteDecision(
            capabilities=tuple(capabilities),
            confidence=confidence,
            reasoning=reasoning,
        )

    # â”€â”€ Structured logging â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    @staticmethod
    def _log(decision: RouteDecision, start: float) -> None:
        elapsed_ms = (time.perf_counter() - start) * 1000
        caps_str = ", ".join(c.value for c in decision.capabilities)
        print(f"[Router] Classified in {elapsed_ms:.0f}ms")
        print(f"[Router]   Capabilities: [{caps_str}]")
        print(f"[Router]   Confidence:   {decision.confidence:.2f}")
        print(f"[Router]   Reasoning:    {decision.reasoning}")


# Module-level alias used by the response pipeline (core.brain).
def _needs_contextual_research(message: str, history=None) -> dict:
    return CapabilityRouter._needs_contextual_research(message, history)


# â”€â”€ Module singleton â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

_router: Optional[CapabilityRouter] = None


def get_router() -> CapabilityRouter:
    global _router
    if _router is None:
        _router = CapabilityRouter()
    return _router
