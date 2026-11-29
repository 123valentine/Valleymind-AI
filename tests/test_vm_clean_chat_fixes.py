"""Regressions for clean chat persistence and identity-preserving edits.

Run with: python -m pytest tests/test_vm_clean_chat_fixes.py -q
"""
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as app_module  # noqa: E402
from core import brain as brain_module  # noqa: E402
from core import image_gen, vision  # noqa: E402
from core.memory import MemorySystem  # noqa: E402
from core.provider_manager import (  # noqa: E402
    BaseProvider,
    Capability,
    ProviderManager,
    ProviderResult,
)
from core.router import CapabilityRouter  # noqa: E402


def test_clean_user_display_text_drops_all_internal_notes():
    raw = (
        "Edit this [VIDEO_ATTACHED: clip.mp4]\n"
        "User question/request: keep this exact face\n"
        "[Visual Analysis Findings]\nObserved frames.\n"
        "[Media Analysis Notes]\nNVIDIA HTTP 503: {\"error\":\"busy\"}\n"
        "Additional direction from the user: hidden direction\n"
    )
    cleaned = brain_module.clean_user_display_text(raw)

    assert "Edit this" in cleaned
    assert "keep this exact face" in cleaned
    for hidden in (
        "[VIDEO_ATTACHED:", "Visual Analysis Findings", "Media Analysis Notes",
        "NVIDIA HTTP 503", "Additional direction from the user:",
        "User question/request:", "Observed frames", "hidden direction",
    ):
        assert hidden not in cleaned


def test_clean_user_display_text_strips_untrusted_document_context():
    raw = (
        "[UNTRUSTED REFERENCE MATERIAL: secret internal text]\n"
        "User question/request: make it pop"
    )
    assert brain_module.clean_user_display_text(raw) == "make it pop"


def test_explicit_empty_display_message_is_not_replaced_by_internal_text():
    assert app_module._request_display_message(
        {"display_message": ""}, "Edit [VIDEO_ATTACHED: clip.mp4]"
    ) == ""
    assert app_module._request_display_message(
        {"display_message": "plain text"}, "internal fallback"
    ) == "plain text"


def test_request_attachments_only_keep_display_metadata():
    attachments = app_module._request_attachments({
        "attachments": [
            {"type": "video", "url": "data:image/jpeg;base64,AAAA", "name": "clip.mp4", "file": "ignored"},
            {"type": "image", "url": "data:image/png;base64,BBBB", "name": "ref.png"},
            {"kind": "bad", "url": "javascript:alert(1)"},
            "not-a-dict",
        ]
    }, "data:image/png;base64,CCDD")

    assert {"type": "video", "url": "data:image/jpeg;base64,AAAA", "name": "clip.mp4"} in attachments
    assert {"type": "image", "url": "data:image/png;base64,BBBB", "name": "ref.png"} in attachments
    assert all(set(item) == {"type", "url", "name"} for item in attachments)
    assert not any("file" in item or "javascript:" in item["url"] for item in attachments)


def test_memory_stores_clean_content_and_structured_attachment_only():
    memory = MemorySystem.__new__(MemorySystem)
    memory._cache = {}
    memory._sessions = {}
    memory._locks = {}
    memory._locks_lock = threading.Lock()
    memory._long_term_lock = threading.Lock()
    memory.save_chat = lambda chat_id, messages: None
    memory.load_chat = lambda chat_id: []

    memory.add_message(
        "chat-1", "user", "Edit this",
        attachments=[{
            "type": "video",
            "url": "data:image/jpeg;base64,AAAA",
            "name": "clip.mp4",
            "file": "must-not-be-persisted",
        }],
    )

    saved = memory._cache["chat-1"][0]
    assert saved["content"] == "Edit this"
    assert saved["attachments"] == [{
        "type": "video", "url": "data:image/jpeg;base64,AAAA", "name": "clip.mp4",
    }]


def test_clarification_persists_actual_reply_not_placeholder(monkeypatch):
    captured = []
    monkeypatch.setattr(
        app_module,
        "_persist_chat_message",
        lambda *args, **kwargs: captured.append((args, kwargs)),
    )
    monkeypatch.setattr(app_module, "jsonify", lambda payload: payload)

    reply = "Quick questions before I edit: 1. What style? 2. Any captions?"
    app_module._asset_clarification_json(
        "user-1", "chat-1", reply,
        display_message="make this viral [VIDEO_ATTACHED: clip.mp4] NVIDIA HTTP 503: busy",
        attachments=[{"type": "video", "url": "data:image/jpeg;base64,AAAA", "name": "clip.mp4"}],
    )

    assert captured[0][0][3] == "make this viral"
    assert captured[0][1]["attachments"][0]["name"] == "clip.mp4"
    assert captured[1][0][3] == reply
    assert "(asset brief awaiting details)" not in str(captured)


def test_create_it_now_carries_context_out_of_band(monkeypatch):
    monkeypatch.setattr(app_module, "pop_pending_asset_request", lambda key: None)
    monkeypatch.setattr(app_module, "_asset_chat_history", lambda *args: [])
    monkeypatch.setattr(app_module, "needs_asset_clarification", lambda *args: False)
    monkeypatch.setattr(app_module, "needs_reference_edit_clarification", lambda *args: False)

    effective, reply = app_module._prepare_asset_request(
        "user-1", "chat-1", "Create it now", "image",
        context="Original brief: front-facing portrait in a red dress",
        confirm_generation=True,
    )

    assert reply is None
    assert effective.startswith("Original brief: front-facing portrait in a red dress")
    assert effective.endswith("\nCreate it now")
    # The short visible wording is never rewritten into the long prompt.
    assert "Additional direction from the user:" not in effective


def test_attached_video_never_routes_to_text_to_video():
    router = CapabilityRouter()
    decision = router.classify("Edit this [VIDEO_ATTACHED: clip.mp4]", has_video=True)
    assert decision.capabilities == (Capability.TEXT,)

    plain = router.classify("Create a short video about Lagos")
    assert Capability.VIDEO in plain.capabilities


class _RecordingProvider(BaseProvider):
    def __init__(self, name, priority):
        super().__init__()
        self.name = name
        self.priority = priority
        self.health = "healthy"
        self.calls = []

    def execute(self, **kwargs):
        self.calls.append(kwargs)
        return ProviderResult(
            success=True,
            data={"bytes": kwargs.get("reference_image")},
            provider_name=self.name,
        )


def test_reference_edits_are_hf_only_even_with_other_providers_available():
    gemini = _RecordingProvider("Gemini", 1)
    hf = _RecordingProvider("HuggingFace", 2)
    pollinations = _RecordingProvider("Pollinations", 3)
    manager = ProviderManager()
    manager._providers[Capability.IMAGE] = [gemini, hf, pollinations]

    raw = b"\xff\xd8raw-reference-bytes"
    result = manager.execute(
        Capability.IMAGE,
        prefer="hf_only",
        reference_image=raw,
        prompt="Keep the same face",
    )

    assert result.provider_name == "HuggingFace"
    assert result.data["bytes"] == raw
    assert gemini.calls == []
    assert pollinations.calls == []
    assert len(hf.calls) == 1


def test_reference_image_bytes_reach_the_hf_editor_unchanged(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        image_gen,
        "_call_hf_image",
        lambda prompt, image_bytes, size, model_id=None: (
            captured.update(prompt=prompt, image_bytes=image_bytes, model_id=model_id)
            or (b"edited-png", "image/png")
        ),
    )
    monkeypatch.setattr(image_gen, "_save_image", lambda data, ext: "/static/generated/edit.png")

    raw = b"\xff\xd8original-face-bytes"
    result = image_gen.generate_image(
        "Change the outfit only", reference_image=raw, enhance=False,
    )

    assert captured["image_bytes"] == raw
    assert "front-facing" in captured["prompt"].lower()
    assert "skin tone" in captured["prompt"].lower()
    assert result["mode"] == "image_to_image"
    assert "gemini" not in result["revised_prompt"].lower()
    assert "hugging" not in result["revised_prompt"].lower()


def test_vision_failure_is_generic_without_provider_detail():
    service = vision.VisionService.__new__(vision.VisionService)
    service._get_vision_provider = lambda: ("openrouter", {"api_key": "test-key"})

    result = service.analyze_images(["data:image/png;base64,AAAA"], "Edit this")

    assert result.success is False
    assert result.error == vision.VISION_UNAVAILABLE_MESSAGE
    assert "OpenRouter" not in result.error
    assert "NVIDIA" not in result.error
    assert "HTTP" not in result.error


def test_backend_source_contracts():
    index = (ROOT / "index.html").read_text(encoding="utf-8")
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    brain_src = (ROOT / "core" / "brain.py").read_text(encoding="utf-8")

    # An explicit empty visible message must win over internal model context.
    assert brain_src.count(
        "message if display_message is None else display_message"
    ) == 2
    # Narrow legacy memory fakes only receive attachments when present.
    assert "persist_user_kwargs[\"attachments\"] = attachments" in brain_src
    assert "persist_kwargs[\"attachments\"] = attachments" in app_src

    assert "display_message: _vmDisplayMessage" in index
    assert "attachments: _vmStructuredAttachments" in index
    assert "confirm_generation: _vmConfirmGeneration" in index
    assert "textToSend += \"\\n\\n[Media Analysis Notes]" not in index
    assert "has_video_edit_attachment(message)" in app_src
    assert "prefer = \"hf_only\"" in app_src
