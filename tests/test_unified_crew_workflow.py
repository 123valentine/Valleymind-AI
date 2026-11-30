"""Unified Studio/Chat crew workflow regressions.

Covers semantic create/modify/full-replace routing, the Angelina → Marcus →
Elena five-second creation plan, deterministic handling of uploads, and the
self-cleaning photo compositor. No provider keys, ffmpeg, or Mongo are needed.
"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import io
import shutil
import sys

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as app_module  # noqa: E402
from core import brain as brain_module  # noqa: E402
from core import video_assembly  # noqa: E402
from core import video_editor as jit  # noqa: E402


def test_video_intent_is_semantic_and_attachment_first():
    created = brain_module.classify_video_intent(
        "Make a short film about Lagos night markets", use_llm=False)
    assert created["intent"] == "create"
    assert "from_scratch" in created["signals"]

    # The words "auto cut" are not a trigger. The uploaded video is decisive.
    edited = brain_module.classify_video_intent(
        "Auto cut this [VIDEO_ATTACHED: clip.mp4]", has_video=True, use_llm=False)
    assert edited["intent"] == "modify"
    assert edited["brief"] == "Auto cut this"
    assert "no_generative_video" in edited["signals"]

    overlay = brain_module.classify_video_intent(
        "add a sticker and a caption", has_image=True, use_llm=False)
    assert overlay["intent"] == "modify"
    assert brain_module.is_photo_overlay_request("add an emoji sticker")

    restage = brain_module.classify_video_intent(
        "put me in a different outfit in Paris", has_image=True, use_llm=False)
    assert restage["intent"] == "full_replace"


def test_llm_cannot_send_uploaded_video_to_generative_video():
    fake_config = SimpleNamespace(groq_api_key="test-key", gemini_api_key="")
    raw = '{"intent":"full_replace","brief":"swap the background","confidence":0.9}'
    with patch.object(brain_module, "get_config", return_value=fake_config), \
            patch.object(brain_module, "_call_llm_cluster", return_value=(raw, {})):
        result = brain_module.classify_video_intent(
            "replace the whole background", has_video=True)

    assert result["intent"] == "modify"
    assert result["source"] == "semantics+guard"
    assert "no_generative_video" in result["signals"]
    assert result["brief"] == "replace the whole background"


def test_crew_plan_has_three_roles_and_five_second_holds():
    plan = jit.build_crew_plan(
        "A rainy Lagos chase with a warm payoff", intent={"intent": "create"})

    assert plan["route"] == "create"
    assert plan["provider_space"] == jit.LTX_CREATION_SPACE
    assert [stage["persona"] for stage in plan["stages"]] == [
        "Angelina", "Marcus", "Elena"]
    assert len(plan["shots"]) == 3
    for shot in plan["shots"]:
        assert shot["duration_seconds"] == 5.0
        assert "5-second shot" in shot["prompt"]
        assert "Continuity" in shot["continuity"] or "Establish" in shot["continuity"]
    assert all(clip["hold"] is True and clip["hold_seconds"] == 5.0
               for clip in plan["clips"])
    assert plan["stages"][-1]["stitch_mode"] == "hard_cut"


def test_run_crew_create_uses_ltx_and_cleans_its_workspace(tmp_path):
    source = tmp_path / "generated_shot.mp4"
    source.write_bytes(b"generated")
    output = tmp_path / "crew_final.mp4"

    class FakeTask:
        video_url = str(source)

    class FakeDispatcher:
        def __init__(self):
            self.calls = []

        def generate(self, prompt, **kwargs):
            self.calls.append((prompt, kwargs))
            return FakeTask()

    dispatcher = FakeDispatcher()
    seen = {}
    real_temp = jit.temporary_edit_dir

    def tracking_temp(prefix="vm_edit_"):
        ctx = real_temp(prefix)
        seen["path"] = ctx.name
        return ctx

    def fake_assemble(clips, dest, mode):
        shutil.copy(clips[0], dest)
        return True, ""

    with patch.object(jit, "temporary_edit_dir", tracking_temp), \
            patch.object(jit, "_hold_clip",
                         side_effect=lambda src, dest, _seconds: shutil.copy(src, dest)), \
            patch.object(video_assembly, "assemble", side_effect=fake_assemble):
        result = jit.run_crew_create(
            "A short film about Lagos", str(output), dispatcher=dispatcher,
            intent={"intent": "create"})

    assert result["output_path"] == str(output)
    assert output.read_bytes() == b"generated"
    assert len(dispatcher.calls) == 3
    for _prompt, kwargs in dispatcher.calls:
        assert kwargs["duration_seconds"] == 5.0
        assert kwargs["preferred_provider"] == jit.LTX_CREATION_SPACE
    assert not Path(seen["path"]).exists()


def test_uploaded_media_plan_is_deterministic_and_never_generative():
    plan = jit.plan_crew_modification(
        "add captions, a reaction and music", intent={"intent": "modify"})

    assert plan["route"] == "modify"
    assert plan["no_generative_video"] is True
    assert plan["no_generative_overlay"] is True
    assert plan["duck_db"] == -20.0
    for operation in ("local-overlay", "reaction-cutaways", "royalty-free-music"):
        assert operation in plan["operations"]
    assert [stage["persona"] for stage in plan["stages"]] == [
        "Angelina", "Marcus", "Elena"]


def test_photo_composite_uses_sticker_and_caption_then_cleans_workspace(tmp_path):
    source = tmp_path / "portrait.png"
    sticker = tmp_path / "sticker.png"
    Image.new("RGB", (120, 90), (20, 40, 60)).save(source)
    Image.new("RGBA", (30, 30), (255, 80, 20, 255)).save(sticker)

    seen = {}
    real_temp = jit.temporary_edit_dir

    def tracking_temp(prefix="vm_edit_"):
        ctx = real_temp(prefix)
        seen["path"] = ctx.name
        return ctx

    with patch.object(jit, "temporary_edit_dir", tracking_temp):
        result = jit.edit_photo_composite(
            str(source), "Make it pop. Caption: Lagos",
            sticker_path=str(sticker), placement="top-left")

    assert "brightness+contrast" in result["operations"]
    assert "sticker" in result["operations"]
    assert "caption" in result["operations"]
    assert result["caption"] == "Lagos"
    assert result["placement"] == "tl"
    assert result["size"] == [120, 90]
    assert Path(result["path"]).is_file()
    assert not Path(seen["path"]).exists()
    Path(result["path"]).unlink()


def test_crew_classify_route_guards_uploaded_video():
    response = app_module.app.test_client().post("/api/crew/classify", json={
        "message": "replace the background with Paris",
        "has_video": True,
        "use_llm": False,
    })

    assert response.status_code == 200
    data = response.get_json()
    assert data["status"] == "success"
    assert data["intent"] == "modify"
    assert {member["persona"] for member in data["crew"].values()} == {
        "Angelina", "Marcus", "Elena"}


def test_crew_run_video_upload_never_calls_a_generative_dispatcher(tmp_path):
    source = tmp_path / "upload.mp4"
    source.write_bytes(b"uploaded")
    client = app_module.app.test_client()

    with patch.object(app_module, "_require_login", return_value=("user-1", None)), \
            patch.object(app_module, "_edit_collect_uploads",
                         return_value=([], {"local_path": str(source)}, "")), \
            patch("core.studio_jobs.new_autoedit_job",
                  return_value={"_id": "crew-job-1"}) as new_job, \
            patch("core.studio_jobs.launch") as launch, \
            patch("core.studio_jobs.get_job",
                  return_value={"_id": "crew-job-1", "status": "queued"}), \
            patch("core.studio_jobs.public_view",
                  return_value={"job_id": "crew-job-1", "status": "queued"}), \
            patch.object(app_module, "get_video_dispatcher",
                         side_effect=AssertionError("generative video called")):
        response = client.post(
            "/api/crew/run",
            data={"message": "add captions", "media": (io.BytesIO(b"uploaded"), "clip.mp4")},
            content_type="multipart/form-data")

    assert response.status_code == 200
    data = response.get_json()
    assert data["intent"] == "modify"
    assert data["route"] == "modify"
    assert data["crew"][0]["persona"] == "Angelina"
    assert "keeping your upload" in data["reply"]
    assert new_job.call_args.kwargs["instruction"] == "add captions"
    launch.assert_called_once_with("crew-job-1")


def test_crew_run_full_replacement_uses_image_generation_only():
    image = io.BytesIO()
    Image.new("RGB", (32, 32), (10, 20, 30)).save(image, format="PNG")
    image_data = "data:image/png;base64," + __import__("base64").b64encode(
        image.getvalue()).decode("ascii")

    calls = {}

    class FakeResult:
        success = True
        error = ""
        provider_name = "FakeImageEditor"
        data = {"image_url": "/static/generated/restage.png", "revised_prompt": "restaged"}

    class FakeManager:
        def execute(self, capability, **kwargs):
            calls.update(capability=capability, kwargs=kwargs)
            return FakeResult()

    saved = {}

    class FakeMedia:
        def save_image(self, url, **kwargs):
            saved.update(url=url, kwargs=kwargs)
            return {"local_path": "/static/media/users/u/images/restage.png"}

    with patch.object(app_module, "_require_login", return_value=("user-1", None)), \
            patch.object(app_module, "_load_settings", return_value={}), \
            patch.object(app_module.pm, "get_manager", return_value=FakeManager()), \
            patch.object(app_module, "get_media_manager", return_value=FakeMedia()), \
            patch.object(app_module.massive_storage, "edit_photo_composite",
                         side_effect=AssertionError("compositor used for restage")):
        response = app_module.app.test_client().post("/api/crew/run", json={
            "message": "put me in a different outfit in Paris",
            "image": image_data,
            "chat_id": "studio",
            "use_llm": False,
        })

    assert response.status_code == 200
    data = response.get_json()
    assert data["intent"] == "full_replace"
    assert data["route"] == "full_replace"
    assert data["image_url"] == "/static/media/users/u/images/restage.png"
    assert data["crew"][2]["persona"] == "Elena"
    assert calls["kwargs"]["mode"] == "image_to_image"
    assert calls["kwargs"]["prefer"] == "hf_only"
    assert calls["kwargs"]["reference_image"] == {"data": image_data}
    assert saved["url"] == "/static/generated/restage.png"


def test_editing_photo_route_composes_locally_without_generation(tmp_path):
    image = io.BytesIO()
    Image.new("RGB", (64, 48), (15, 25, 35)).save(image, format="PNG")
    image.seek(0)

    saved = {}

    class FakeMedia:
        def save_image(self, path, **kwargs):
            saved["exists"] = Path(path).is_file()
            saved["kwargs"] = kwargs
            return {"local_path": "/static/media/users/u/images/composite.png"}

    with patch.object(app_module, "_require_login", return_value=("user-1", None)), \
            patch.object(app_module, "get_media_manager", return_value=FakeMedia()), \
            patch.object(app_module.pm, "get_manager",
                         side_effect=AssertionError("image generation called")):
        response = app_module.app.test_client().post("/api/editing/photo", data={
            "instruction": "Caption: Lagos",
            "photo": (image, "portrait.png"),
            "sticker_pos": "tl",
            "chat_id": "chat-1",
        }, content_type="multipart/form-data")

    assert response.status_code == 200
    data = response.get_json()
    assert data["status"] == "success"
    assert data["route"] == "photo_composite"
    assert "caption" in data["job"]["operations"]
    assert data["image_url"] == "/static/media/users/u/images/composite.png"
    assert saved["exists"] is True
    assert saved["kwargs"]["provider"] == "ValleyMindCrew"


def test_photo_overlay_and_modify_never_use_reference_image_generation():
    reference = "data:image/png;base64,AAAA"
    assert app_module._chat_reference_image("add a sticker", reference) is None
    assert app_module._chat_reference_image(
        "change the background", reference, {"intent": "modify"}) is None
