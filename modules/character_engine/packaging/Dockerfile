ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG SOURCE_REVISION
ARG ADAPTER_SHA256
ARG UI_SHA256
LABEL org.opencontainers.image.revision="${SOURCE_REVISION}" \
      io.vertep.character_engine.adapter-sha256="${ADAPTER_SHA256}" \
      io.vertep.character_engine.ui-sha256="${UI_SHA256}"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY runtime-requirements.txt /tmp/runtime-requirements.txt
COPY wheelhouse/ /tmp/wheelhouse/
RUN python -m pip install --disable-pip-version-check --no-cache-dir --no-index \
    --find-links=/tmp/wheelhouse --require-hashes --only-binary=:all: -r /tmp/runtime-requirements.txt
COPY modules/character_engine/*.py modules/character_engine/
COPY modules/character_engine/extension/ modules/character_engine/extension/
USER 65532:65532
EXPOSE 8080/tcp
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c 'import urllib.request; from modules.character_engine.module_app import _local_container_ipv4; urllib.request.build_opener(urllib.request.ProxyHandler({})).open("http://%s:8080/health" % _local_container_ipv4(), timeout=3).close()' || exit 1

ENTRYPOINT ["python", "-m", "modules.character_engine.module_app"]
CMD []
