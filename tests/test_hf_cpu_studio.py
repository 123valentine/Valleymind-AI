"""Lightweight CPU Studio worker and its ValleyMind wiring.

Covers the Space contract, bearer-authenticated connector calls, semantic CPU
routing, deterministic/generative separation, and the Flask endpoints that
persist generated media. No network, ffmpeg or provider keys are needed.
"""
import io
import os
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as app_module  # noqa: E402
from core import brain  # noqa: E402
from core import hf_connectors  # noqa: E402
from core import video_editor  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 48
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"x" * 48
WORKER = "https://worker.example"


class FakeResponse:
    def __init__(self, content, status_code=200, content_type="image/png", payload=None):
        self.content = content
        self.status_code = status_code
        self.headers = {"content-type": content_type}
        self.text = str(payload or "")

    def json(self):
        return {"detail": self.text}


def test_space_files_have_the_required_contract():
    readme = (ROOT / "hf_cpu_studio" / "README.md").read_text(encoding="utf-8")
    lines = readme.splitlines()
    assert lines[0] == "---"
    frontmatter = "\n".join(lines[1:lines.index("---", 1)])
    for entry in (
        "title: Comfy Video Server", "emoji: 🎥", "colorFrom: blue",
        "colorTo: purple", "sdk: docker", "app_port: 7860", "pinned: false",
    ):
        assert entry in frontmatter, entry

    dockerfile = (ROOT / "hf_cpu_studio" / "Dockerfile").read_text(encoding="utf-8")
    requirements = (ROOT / "hf_cpu_studio" / "requirements.txt").read_text(encoding="utf-8")
    assert "python:3.11-slim" in dockerfile
    for entry in ("ffmpeg", "libgl1", "/tmp/hf_cache", "EXPOSE 7860"):
        assert entry in dockerfile, entry
    for package in ("fastapi", "uvicorn", "optimum[openvino]", "insightface",
                    "onnxruntime", "python-multipart"):
        assert package in requirements, package
    assert "cuda" not in requirements.lower()
    assert "comfyui" not in requirements.lower()


def test_worker_exposes_the_three_cpu_endpoints():
    server = (ROOT / "hf_cpu_studio" / "server.py").read_text(encoding="utf-8")
    for endpoint in ("/health", "/cpu_generate", "/cpu_edit_image",
                     "/cpu_faceswap_video"):
        assert endpoint in server, endpoint
    for marker in (
        "OVLatentConsistencyModelPipeline",
        "OVLatentConsistencyModelImg2ImgPipeline",
        "OpenVINO/LCM_Dreamshaper_v7-fp16-ov",
        "buffalo_l", "inswapper_128.onnx", "CPUExecutionProvider",
        '"-c:a", "copy"', "7860", "Bearer",
    ):
        assert marker in server, marker


def test_workflow_force_pushes_the_worker_directory_to_the_space():
    workflow = (ROOT / ".github" / "workflows" / "sync_hf_space.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "branches: [main]" in workflow
    assert "'hf_cpu_studio/**'" in workflow
    assert "'.github/workflows/sync_hf_space.yml'" in workflow
    assert "${{ secrets.HF_TOKEN }}" in workflow
    assert "https://ValentineEgbujie:${HF_TOKEN}@huggingface.co/spaces/" in workflow
    assert "ValentineEgbujie/valleymindai" in workflow
    assert "comfy-video-server" not in workflow
    assert "git push --force" in workflow
    assert "git init" in workflow


def test_connector_default_points_to_valleymindai():
    connector = (ROOT / "core" / "hf_connectors.py").read_text(encoding="utf-8")
    assert "https://valentineegbujie-valleymindai.hf.space" in connector
    assert "https://valentineegbujie-comfy-video-server.hf.space" not in connector


def test_connector_gate_requires_a_token_but_allows_an_opt_out():
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("HF_TOKEN", None)
        os.environ.pop("HF_CPU_STUDIO_DISABLED", None)
        assert hf_connectors.cpu_studio_enabled() is False
        os.environ["HF_TOKEN"] = "token-1"
        assert hf_connectors.cpu_studio_enabled() is True
        os.environ["HF_CPU_STUDIO_DISABLED"] = "1"
        assert hf_connectors.cpu_studio_enabled() is False


def test_cpu_generate_sends_bearer_auth_and_clamps_lcm_steps():
    env = {"HF_TOKEN": "token-1", "HF_CPU_STUDIO_URL": WORKER}
    with patch.dict(os.environ, env), patch.object(
            hf_connectors.requests, "post",
            return_value=FakeResponse(PNG)) as post:
        result = hf_connectors.cpu_generate("a Lagos skyline", size=(512, 512), steps=9)

    assert result == PNG
    call = post.call_args
    assert call.args[0] == f"{WORKER}/cpu_generate"
    assert call.kwargs["headers"]["Authorization"] == "Bearer token-1"
    assert call.kwargs["data"] == {
        "prompt": "a Lagos skyline", "width": "512", "height": "512", "steps": "6"}


def test_cpu_edit_and_faceswap_upload_bytes_to_the_worker():
    env = {"HF_TOKEN": "token-1", "HF_CPU_STUDIO_URL": WORKER}
    with patch.dict(os.environ, env), patch.object(
            hf_connectors.requests, "post", return_value=FakeResponse(PNG)) as post:
        assert hf_connectors.cpu_edit_image("new outfit", PNG, strength=0.8) == PNG
        assert post.call_args.args[0] == f"{WORKER}/cpu_edit_image"
        assert post.call_args.kwargs["files"]["image"][0] == "source.png"
        assert post.call_args.kwargs["data"]["strength"] == "0.8"

    with patch.dict(os.environ, env), patch.object(
            hf_connectors.requests, "post",
            return_value=FakeResponse(MP4, content_type="video/mp4")) as post:
        assert hf_connectors.cpu_faceswap_video(MP4, PNG) == MP4
        assert post.call_args.args[0] == f"{WORKER}/cpu_faceswap_video"
        assert set(post.call_args.kwargs["files"]) == {"video", "face"}


def test_brain_routes_only_generative_work_to_the_cpu_worker():
    assert brain.is_cpu_faceswap_request("swap the face in this clip")
    assert brain.is_cpu_image_request("generate an image of a lighthouse")
    assert brain.classify_cpu_media_request(
        "swap the face", has_video=True, has_image=True)["route"] == "cpu_faceswap"
    assert brain.classify_cpu_media_request(
        "add a sticker and caption", has_image=True)["route"] == "local"
    assert brain.classify_cpu_media_request(
        "generate an image of a lighthouse")["route"] == "cpu_generate"

    intent = brain.classify_video_intent(
        "swap the face", has_video=True, use_llm=False)
    assert intent["intent"] == "modify" and "cpu_faceswap" in intent["signals"]


def test_video_editor_cpu_helpers_save_worker_output_and_stay_temp(tmp_path):
    with patch.object(hf_connectors, "cpu_generate", return_value=PNG) as generate:
        out = tmp_path / "image.png"
        result = video_editor.cpu_generate_image("a city", str(out), size=(512, 512))
        assert out.read_bytes() == PNG
        assert result["route"] == "cpu_generate"
        assert generate.call_args.kwargs["size"] == (512, 512)

    source = tmp_path / "clip.mp4"
    face = tmp_path / "face.png"
    source.write_bytes(MP4)
    face.write_bytes(PNG)
    with patch.object(hf_connectors, "cpu_faceswap_video", return_value=MP4) as swap:
        out = tmp_path / "swapped.mp4"
        result = video_editor.run_cpu_studio(
            "swap the face", output_path=str(out),
            video_path=str(source), face_path=str(face))
        assert out.read_bytes() == MP4
        assert result["route"] == "cpu_faceswap"
        assert swap.call_args.args == (MP4, PNG)

    with patch.object(hf_connectors, "cpu_generate", side_effect=AssertionError("called")):
        try:
            video_editor.run_cpu_studio("add a caption", output_path=str(tmp_path / "x.mp4"))
        except ValueError:
            pass
        else:
            raise AssertionError("local edits must not call the CPU worker")


def test_flask_cpu_endpoints_persist_generated_media(tmp_path):
    saved = {}

    class FakeMedia:
        def save_image(self, path, **kwargs):
            saved["image"] = (Path(path).read_bytes(), kwargs)
            return {"local_path": "/static/generated/cpu.png"}

        def save_video(self, path, **kwargs):
            saved["video"] = (Path(path).read_bytes(), kwargs)
            return {"local_path": "/static/generated/cpu.mp4"}

    def generate(prompt, output_path, **kwargs):
        Path(output_path).write_bytes(PNG)
        return {"path": output_path, "bytes": len(PNG)}

    def swap(video_path, face_path, output_path, **kwargs):
        Path(output_path).write_bytes(MP4)
        return {"path": output_path, "bytes": len(MP4), "audio": "copied"}

    client = app_module.app.test_client()
    with patch.object(app_module, "_require_login", return_value=("user-1", None)), \
            patch.object(app_module, "get_media_manager", return_value=FakeMedia()), \
            patch.object(app_module.massive_storage, "cpu_generate_image", side_effect=generate), \
            patch.object(app_module.massive_storage, "cpu_faceswap_video", side_effect=swap):
        created = client.post("/api/cpu-studio/generate", json={
            "prompt": "a Lagos skyline", "width": 512, "height": 512, "steps": 5})
        assert created.status_code == 200
        assert created.get_json()["image_url"] == "/static/generated/cpu.png"
        assert saved["image"][0] == PNG
        assert saved["image"][1]["provider"] == "ValleyMindCPU"

        faceswap = client.post("/api/cpu-studio/faceswap", data={
            "message": "swap the face",
            "video": (io.BytesIO(MP4), "clip.mp4"),
            "face": (io.BytesIO(PNG), "face.png"),
        }, content_type="multipart/form-data")
        assert faceswap.status_code == 200
        body = faceswap.get_json()
        assert body["route"] == "cpu_faceswap" and body["audio"] == "copied"
        assert body["video_url"] == "/static/generated/cpu.mp4"
        assert saved["video"][0] == MP4


def test_crew_run_routes_faceswap_to_cpu_without_generative_video():
    video = tmp_video = None
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        tmp_video = Path(folder) / "source.mp4"
        tmp_face = Path(folder) / "face.png"
        tmp_video.write_bytes(MP4)
        tmp_face.write_bytes(PNG)

        def swap(video_path, face_path, output_path, **kwargs):
            Path(output_path).write_bytes(MP4)
            return {"path": output_path, "bytes": len(MP4), "audio": "copied"}

        class FakeMedia:
            def save_video(self, path, **kwargs):
                return {"local_path": "/static/generated/swapped.mp4"}

        with patch.object(app_module, "_require_login", return_value=("user-1", None)), \
                patch.object(app_module, "_edit_collect_uploads", return_value=(
                    [{"type": "image", "url": str(tmp_face), "name": "face.png"}],
                    {"local_path": str(tmp_video)}, "")), \
                patch.object(app_module.massive_storage, "cpu_faceswap_video", side_effect=swap), \
                patch.object(app_module, "get_media_manager", return_value=FakeMedia()), \
                patch.object(app_module, "get_video_dispatcher",
                             side_effect=AssertionError("generative video called")):
            response = app_module.app.test_client().post("/api/crew/run", data={
                "message": "swap the face with this photo",
                "video": (io.BytesIO(MP4), "clip.mp4"),
                "media": (io.BytesIO(PNG), "face.png"),
            }, content_type="multipart/form-data")

        assert response.status_code == 200
        body = response.get_json()
        assert body["route"] == "cpu_faceswap"
        assert body["video_url"] == "/static/generated/swapped.mp4"
        assert "original audio" in body["reply"]
