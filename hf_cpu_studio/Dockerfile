FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/tmp/hf_cache \
    XDG_CACHE_HOME=/tmp/hf_cache \
    INSIGHTFACE_ROOT=/tmp/hf_cache/insightface \
    TMPDIR=/tmp

# Only the native libraries needed by OpenCV, OpenVINO and ffmpeg. No CUDA.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        libgl1 \
        libglib2.0-0 \
        libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY server.py ./
RUN mkdir -p /tmp/hf_cache/insightface && chmod -R 777 /tmp/hf_cache

EXPOSE 7860
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "7860", "--workers", "1"]
