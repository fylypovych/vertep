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
COPY modules/character_engine/module_app.py modules/character_engine/module_app.py
COPY modules/character_engine/extension/ modules/character_engine/extension/
USER 65532:65532
EXPOSE 8080/tcp
ENTRYPOINT ["python", "-m", "modules.character_engine.module_app"]
CMD []
