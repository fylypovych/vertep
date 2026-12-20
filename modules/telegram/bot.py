"""Private polling client. No bot token, application imports or filesystem configuration."""
import json
import os
import sys
import time


def request(route, **fields):
    print(json.dumps({"route": route, **fields}), flush=True)
    line = sys.stdin.readline()
    if not line:
        raise SystemExit
    response = json.loads(line)
    if "retry" in response:
        raise Retry(response["retry"])
    return response["result"]


class Retry(Exception):
    pass


def run():
    request("/updates/open")
    failures = 0
    while True:
        try:
            batch = request("/updates/next")
            for update_id in batch:
                request("/updates/dispatch", update_id=update_id)
            if batch:
                request("/updates/commit")
            failures = 0
        except Retry as error:
            delay = int(os.getenv("TELEGRAM_POLLING_RETRY_DELAY", "5"))
            maximum = int(os.getenv("TELEGRAM_POLLING_MAX_RETRY_DELAY", "300"))
            time.sleep(error.args[0] or min(delay * 2 ** failures, maximum))
            failures = min(failures + 1, 10)


if __name__ == "__main__":
    run()
