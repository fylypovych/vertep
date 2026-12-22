FROM python:3.12-slim

WORKDIR /app

RUN useradd -u 65532 -m storyboard

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY storyboard_logic.py storyboard_module.py otio_export.py manifest.yaml ./
COPY migrations/ ./migrations/
COPY ui/ ./ui/

USER 65532

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c 'import json, os, urllib.request; r = urllib.request.build_opener(urllib.request.ProxyHandler({})).open("http://127.0.0.1:%s/health" % os.environ.get("PORT", "8080"), timeout=3); assert json.load(r).get("ready") is True' || exit 1

CMD ["python", "storyboard_module.py"]
