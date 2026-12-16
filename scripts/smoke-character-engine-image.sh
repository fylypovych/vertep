#!/usr/bin/env bash
# Exercise the exact image locally with synthetic credentials and no external network.
set -euo pipefail
image="${1:?expected a digest-pinned Character Engine image}"
[[ "$image" =~ @sha256:[0-9a-f]{64}$ ]]
network="$(docker network create --internal "ce-package-smoke-$$")"
id=""
finish() {
  if [[ -n "$id" ]]; then docker rm -f "$id" >/dev/null; fi
  docker network rm "$network" >/dev/null
}
trap finish EXIT
id="$(docker run -d --network "$network" --read-only --cap-drop=ALL \
  --security-opt=no-new-privileges --user=65532:65532 \
  -e VERTEP_MODULE_ID=character_engine \
  -e VERTEP_MODULE_TOKEN=synthetic-character-engine-testing-only \
  -e VERTEP_CORE_URL=http://fixture.invalid \
  "$image")"
docker exec -i "$id" python - <<'PY'
import json
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, ProxyHandler, Request

from modules.character_engine.module_app import _local_container_ipv4

url = f"http://{_local_container_ipv4()}:8080"
opener = build_opener(ProxyHandler({}))
for attempt in range(30):
    try:
        with opener.open(url + "/health", timeout=1) as response:
            if response.status == 200 and json.load(response)["ready"] is True:
                break
    except (OSError, URLError):
        time.sleep(1)
else:
    raise SystemExit("Character Engine failed exact image smoke test")
try:
    opener.open(url + "/status", timeout=1)
except HTTPError as error:
    assert error.code == 401
else:
    raise SystemExit("Character Engine accepted a request without a token")
headers = {"x-vertep-module-token": "synthetic-character-engine-testing-only",
           "x-vertep-role": "admin", "x-vertep-user": "smoke-test"}
with opener.open(Request(url + "/status", headers=headers), timeout=1) as response:
    assert response.status == 200
    assert json.load(response) == {"mode": "application", "status": "available"}
PY
