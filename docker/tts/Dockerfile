FROM python:3.12-slim
WORKDIR /app

# Hybrid TTS runtime (#540):
# - Piper (OHF-Voice/piper1-gpl, GPL-3.0) is isolated strictly inside this HTTP
#   container (never imported by CORE or Worker) as the default neural uk_UA engine.
# - espeak-ng remains installed as the fallback engine for other languages.
RUN apt-get update && apt-get install -y --no-install-recommends espeak-ng curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --home /nonexistent vertep

RUN pip install --no-cache-dir fastapi==0.115.6 uvicorn[standard]==0.34.0 piper-tts==1.8.0 num2words==0.5.14

# Offline Ukrainian Piper voice models verified by SHA256:
# - uk_UA-ukrainian_tts-medium (CC0-1.0)
# - uk_UA-lada-x_low (Apache-2.0)
ARG PIPER_VOICES_BASE=https://huggingface.co/rhasspy/piper-voices/resolve/main
RUN mkdir -p /opt/piper-models \
    && curl -fsSL "${PIPER_VOICES_BASE}/uk/uk_UA/ukrainian_tts/medium/uk_UA-ukrainian_tts-medium.onnx" \
         -o /opt/piper-models/uk_UA-ukrainian_tts-medium.onnx \
    && curl -fsSL "${PIPER_VOICES_BASE}/uk/uk_UA/ukrainian_tts/medium/uk_UA-ukrainian_tts-medium.onnx.json" \
         -o /opt/piper-models/uk_UA-ukrainian_tts-medium.onnx.json \
    && curl -fsSL "${PIPER_VOICES_BASE}/uk/uk_UA/lada/x_low/uk_UA-lada-x_low.onnx" \
         -o /opt/piper-models/uk_UA-lada-x_low.onnx \
    && curl -fsSL "${PIPER_VOICES_BASE}/uk/uk_UA/lada/x_low/uk_UA-lada-x_low.onnx.json" \
         -o /opt/piper-models/uk_UA-lada-x_low.onnx.json \
    && printf '%s\n' \
         '7920419ac5f6fd8b6450520f24b52ed5a319cb53dd018fbcd71c9e079cbac84f  /opt/piper-models/uk_UA-ukrainian_tts-medium.onnx' \
         '4e96e72917ca9b94edc77d6ccfee03a73f450ba2fc1ca93c2e562bc014e5aa55  /opt/piper-models/uk_UA-ukrainian_tts-medium.onnx.json' \
         'f8d015d3fc19ea6bd8ac3ca1fd0c0fbac5054c609599ee73799235fd2cf5c786  /opt/piper-models/uk_UA-lada-x_low.onnx' \
         '2df74b622e78930e8a62432d1cc8380f79f34f02c8c58ebd68e6ccbc857d80aa  /opt/piper-models/uk_UA-lada-x_low.onnx.json' \
       | sha256sum -c - \
    && chmod -R a+rX /opt/piper-models

# HolosTTS (MIT): natural Ukrainian voices on the CPU. The stress packages are installed
# without dependencies: Stanza is trained on non-commercial data and is not used.
RUN pip install --no-cache-dir torch==2.8.0 --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir marisa-trie==1.4.2 six==1.17.0 \
    && pip install --no-cache-dir --no-deps holos-tts-onnx==0.4 \
         https://github.com/patriotyk/ukrainian-word-stress/archive/d5b37ea0abe9711930d9c3b0b13edec5a0675512.zip \
         https://github.com/patriotyk/ipa-uk/archive/3faf05ec50fd4880965b6c76f8e479a4f82117f5.zip \
         https://github.com/egorsmkv/ukrainian-accentor/archive/3dff5ecd2ac91e879086c0e2a7f1ce079603c9f1.zip

ARG HOLOS_BASE=https://huggingface.co/patriotyk/HolosTTS/resolve/5d40fbaa99e55ebd3359a161bc86728ffdbd5c5f/onnx-int8
RUN mkdir -p /opt/holos && cd /opt/holos \
    && for file in holos_onnx.json voices.npz encoder.onnx prosody.onnx decoder.onnx; do \
         curl -fsSL "${HOLOS_BASE}/${file}" -o "${file}" || exit 1; done \
    && printf '%s\n' \
         'a9480fa95168180683d5502694227ffa6518743f3ef2352ae02aac46bb6c407d  holos_onnx.json' \
         '5124ef2311e03c89228cc62ffdf8cefd88f8c07f0d8161063a03538af8f1b436  voices.npz' \
         '1dbb302b305c57c40a77d08b512214fa1714561aba9dda188b45da2e79d1b1a9  encoder.onnx' \
         '2d2b33b32bf5584c837af24c4c8b4cf4f7a0370256ea72908a4cc3216d2f650c  prosody.onnx' \
         'e112001b5d1bb3849545e8df814cfdeb1060eabeb3e60e197e7d1c3cbbd925c3  decoder.onnx' \
       | sha256sum -c - \
    && chmod -R a+rX /opt/holos

# onnxruntime reports usage to Microsoft unless told not to.
ENV ORT_DISABLE_TELEMETRY=1

ENV PIPER_MODELS_DIR=/opt/piper-models \
    PIPER_DEFAULT_UK_VOICE=uk_UA-ukrainian_tts-medium

COPY services /app/services
USER 10001:10001
EXPOSE 8090
CMD ["uvicorn", "services.tts_service:app", "--host", "0.0.0.0", "--port", "8090"]
