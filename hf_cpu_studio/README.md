---
title: Comfy Video Server
emoji: 🎥
colorFrom: blue
colorTo: purple
sdk: docker
app_port: 7860
pinned: false
---

# Comfy Video Server (CPU Studio worker)

A deliberately lightweight FastAPI worker for ValleyMind's Studio crew. It runs
only ONNX / OpenVINO CPU pipelines, so it fits inside a 16 GB-RAM Hugging Face
Docker Space. There is no CUDA runtime and no ComfyUI server in this image.

All generation endpoints except `/health` require the Space token:

```
Authorization: Bearer $HF_TOKEN
```

## Endpoints

- `GET /health` — liveness plus the lazy-loaded CPU model state.
- `POST /cpu_generate` — text-to-image with
  `OpenVINO/LCM_Dreamshaper_v7-fp16-ov` (4–6 inference steps). Form fields:
  `prompt`, optional `width`, `height`, `steps`. Returns `image/png`.
- `POST /cpu_edit_image` — image-to-image with
  `OVLatentConsistencyModelImg2ImgPipeline` from the same checkpoint. Form
  fields: `image` (upload), `prompt`, optional `strength`, `steps`. Returns
  `image/png`.
- `POST /cpu_faceswap_video` — swaps the face in the uploaded `face` photo onto
  every detected face in the uploaded `video`, using `insightface` (`buffalo_l`)
  and `inswapper_128.onnx` on `CPUExecutionProvider`. The original audio track
  is copied with `ffmpeg -c:a copy`. Returns `video/mp4`.

Models are downloaded on first use into `/tmp/hf_cache` and reused afterwards.
The Space is rebuilt automatically whenever `hf_cpu_studio/` changes on
`main` through `.github/workflows/sync_hf_space.yml`.
