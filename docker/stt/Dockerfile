FROM python:3.12-slim
WORKDIR /app

# Local speech-to-text runtime powered by faster-whisper (MIT, #544).
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --home /nonexistent vertep

# CUDA wheels exist only for amd64; the arm64 image runs STT on CPU.
ARG TARGETARCH
RUN pip install --no-cache-dir \
    fastapi==0.115.6 \
    uvicorn[standard]==0.34.0 \
    faster-whisper==1.2.1 av==16.1.0 \
    && if [ "$TARGETARCH" = "amd64" ]; then \
        pip install --no-cache-dir nvidia-cublas-cu12==12.4.5.8 nvidia-cudnn-cu12==9.1.0.70; \
    fi
# CTranslate2 loads cuBLAS/cuDNN from these wheels when the NVIDIA overlay selects STT_DEVICE=cuda.
ENV LD_LIBRARY_PATH=/usr/local/lib/python3.12/site-packages/nvidia/cublas/lib:/usr/local/lib/python3.12/site-packages/nvidia/cudnn/lib

ENV HF_HOME=/data/models/stt/.hf HF_HUB_CACHE=/data/models/stt/.hf/hub HF_XET_CACHE=/data/models/stt/.hf/xet XDG_CACHE_HOME=/data/models/stt/.cache TMPDIR=/tmp
ENV STT_MODELS_DIR=/data/models/stt \
    STT_MODEL=small \
    STT_DEVICE=cpu \
    STT_COMPUTE_TYPE=int8

COPY services /app/services
USER 10001:10001
EXPOSE 8099
CMD ["uvicorn", "services.stt_service:app", "--host", "0.0.0.0", "--port", "8099"]
