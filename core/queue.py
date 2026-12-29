import heapq
import json
import os
import threading
import time
import uuid


class TaskQueue:
    """Priority queue with explicit leases and Redis/local implementations."""

    CLAIM_LUA = """
local deferred = {}
for i=1,100 do
  local row = redis.call('ZPOPMIN', KEYS[1], 1)
  if #row == 0 then break end
  local item = cjson.decode(row[1])
  if item['not_before'] and tonumber(item['not_before']) > tonumber(ARGV[1]) then
    table.insert(deferred, {raw=row[1], score=row[2]})
  else
    for _,held in ipairs(deferred) do redis.call('ZADD', KEYS[1], held['score'], held['raw']) end
    if (item['kind'] == 'image_storyboard' or item['kind'] == 'workflow_probe') and ARGV[3] ~= '' then
      item['_preview_claim_owner'] = ARGV[3]
    end
    redis.call('HSET', KEYS[2], item['task_id'], cjson.encode({lease_until=tonumber(ARGV[2]), task=item}))
    return row[1]
  end
end
for _,held in ipairs(deferred) do redis.call('ZADD', KEYS[1], held['score'], held['raw']) end
return nil
"""
    RENEW_LUA = """
local raw = redis.call('HGET', KEYS[1], ARGV[1])
if not raw then return 0 end
local record = cjson.decode(raw)
if ARGV[3] ~= '' and tonumber(record['lease_until']) <= tonumber(ARGV[3]) then return 0 end
if ARGV[4] ~= '' and record['task']['_preview_claim_owner'] ~= ARGV[4] then return 0 end
record['lease_until'] = tonumber(ARGV[2])
redis.call('HSET', KEYS[1], ARGV[1], cjson.encode(record))
return 1
"""
    REQUEUE_LUA = """
local rows = redis.call('HGETALL', KEYS[2])
local expired = {}
for index=1,#rows,2 do
  local record = cjson.decode(rows[index+1])
  if tonumber(record['lease_until']) <= tonumber(ARGV[1]) then
    local task = record['task']
    task['_preview_claim_owner'] = nil
    local score = -tonumber(task['priority'] or 5) * 10000000000 + tonumber(task['enqueued_at'] or ARGV[1])
    redis.call('HDEL', KEYS[2], rows[index])
    redis.call('ZADD', KEYS[1], score, cjson.encode(task))
    table.insert(expired, cjson.encode(task))
  end
end
return expired
"""
    RELEASE_LUA = """
local raw = redis.call('HGET', KEYS[2], ARGV[1])
if not raw then return nil end
local record = cjson.decode(raw)
local task = record['task']
task['_preview_claim_owner'] = nil
local score = -tonumber(task['priority'] or 5) * 10000000000 + tonumber(task['enqueued_at'] or ARGV[2])
redis.call('HDEL', KEYS[2], ARGV[1])
redis.call('ZADD', KEYS[1], score, cjson.encode(task))
return cjson.encode(task)
"""

    def __init__(self) -> None:
        self._local: list[tuple[int, int, dict]] = []
        self._inflight: dict[str, tuple[float, dict]] = {}
        self._sequence = 0
        self._lock = threading.RLock()
        self._cancellations: dict[str, list[dict]] = {}
        self._dead_letters: list[dict] = []
        self._generation = 0
        self._redis = None
        try:
            import redis
            candidate = redis.Redis.from_url(os.getenv("REDIS_URL", "redis://redis:6379/0"), decode_responses=True)
            candidate.ping()
            self._redis = candidate
        except Exception:
            if os.getenv("VERTEP_REQUIRE_REDIS_QUEUE", "false").strip().lower() == "true":
                # A deployment may restart and reconnect, but must never accept
                # work in a volatile queue during a startup Redis outage.
                raise RuntimeError("Redis task queue required but unavailable at startup") from None

    @property
    def backend(self) -> str:
        return "redis" if self._redis else "local"

    def _bump(self) -> None:
        """Advance the queue generation on any structural mutation.

        The generation is a monotonic refresh marker for the Queue UI / API:
        consumers can cache ``/api/tasks/queue`` and re-poll only when the
        generation changes.  Local mode uses an in-process counter; Redis mode
        uses a shared INCR so the value is consistent across Core replicas.
        """
        if self._redis:
            self._generation = int(self._redis.incr("vertep:queue:generation"))
        else:
            with self._lock:
                self._generation += 1

    def generation(self) -> int:
        return self._generation

    def has_task(self, task_id: str) -> bool:
        """Deterministic membership test across ready+inflight.

        Used to make retry/discard conflict-safe: a dead-letter task must never
        be requeued (or discarded) twice, and an inflight task must not be
        re-enqueued while a worker still holds its lease.
        """
        if self._redis:
            if self._redis.hget("vertep:tasks:inflight", task_id) is not None:
                return True
            for raw in self._redis.zrange("vertep:tasks:ready", 0, -1):
                if json.loads(raw).get("task_id") == task_id:
                    return True
            return False
        with self._lock:
            if task_id in self._inflight:
                return True
            return any(row[2].get("task_id") == task_id for row in self._local)

    def inflight_has(self, task_id: str) -> bool:
        if self._redis:
            return self._redis.hget("vertep:tasks:inflight", task_id) is not None
        with self._lock:
            return task_id in self._inflight

    def inflight_active(self, task_id: str, now: float | None = None, *,
                        preview_owner: str | None = None) -> bool:
        """Lease liveness across ready/inflight, read-only (Issue i.0.0.1.61).

        True only while the task is in flight AND its lease deadline has not
        passed.  An expired lease stays in the inflight map until the watchdog
        sweeps it; the acceptance gap is exactly that window, so membership
        (``inflight_has``) is not a valid lease for result acceptance.
        """
        current = time.time() if now is None else now
        if self._redis:
            raw = self._redis.hget("vertep:tasks:inflight", task_id)
            if raw is None:
                return False
            try:
                record = json.loads(raw)
                lease_until = float(record.get("lease_until", 0))
                if preview_owner is not None and record.get("task", {}).get("_preview_claim_owner") != preview_owner:
                    return False
            except (ValueError, TypeError):
                return False
            return lease_until > current
        with self._lock:
            record = self._inflight.get(task_id)
            if record is None:
                return False
            if preview_owner is not None and record[1].get("_preview_claim_owner") != preview_owner:
                return False
            return float(record[0]) > current

    def find(self, task_id: str) -> dict | None:
        """Read-only lookup of a queued or in-flight task by id.

        It never claims, renews or removes anything, so inspecting an attempt (for
        status reporting or diagnostics) cannot change its ownership.
        """
        if self._redis:
            record = self._redis.hget("vertep:tasks:inflight", task_id)
            if record is not None:
                payload = json.loads(record)
                task = payload.get("task") if isinstance(payload, dict) else None
                return task if isinstance(task, dict) else payload
            for raw in self._redis.zrange("vertep:tasks:ready", 0, -1):
                item = json.loads(raw)
                if item.get("task_id") == task_id:
                    return item
            return None
        with self._lock:
            record = self._inflight.get(task_id)
            if record is not None:
                return record[1]
            for row in self._local:
                if row[2].get("task_id") == task_id:
                    return row[2]
            return None

    def enqueue(self, task: dict, *, new_attempt: bool = False) -> dict:
        item = dict(task)
        if new_attempt or not item.get("task_id"):
            item["task_id"] = uuid.uuid4().hex
        if new_attempt:
            item["enqueued_at"] = time.time()
        item.setdefault("priority", 5)
        item.setdefault("enqueued_at", time.time())
        if self._redis:
            score = -int(item["priority"]) * 10_000_000_000 + float(item["enqueued_at"])
            self._redis.zadd("vertep:tasks:ready", {json.dumps(item, sort_keys=True): score})
        else:
            with self._lock:
                self._sequence += 1
                heapq.heappush(self._local, (-int(item["priority"]), self._sequence, item))
        self._bump()
        return item

    def depth(self) -> int:
        return int(self._redis.zcard("vertep:tasks:ready")) if self._redis else len(self._local)

    def inflight_depth(self) -> int:
        return int(self._redis.hlen("vertep:tasks:inflight")) if self._redis else len(self._inflight)

    def claim(self, lease_seconds: int | None = None, *, node_name: str | None = None) -> dict | None:
        lease = lease_seconds or int(os.getenv("TASK_LEASE_SECONDS", "90"))
        if self._redis:
            now = time.time()
            raw = self._redis.eval(self.CLAIM_LUA, 2, "vertep:tasks:ready", "vertep:tasks:inflight",
                                   now, now + lease, node_name or "")
            if not raw:
                return None
            self._bump()
            return json.loads(raw)
        with self._lock:
            if not self._local:
                return None
            deferred = []
            item = None
            while self._local:
                row = heapq.heappop(self._local)
                if float(row[2].get("not_before", 0)) <= time.time():
                    item = row[2]
                    break
                deferred.append(row)
            for row in deferred:
                heapq.heappush(self._local, row)
            if item is None:
                return None
            leased_item = dict(item)
            if item.get("kind") in {"image_storyboard", "workflow_probe"} and node_name:
                leased_item["_preview_claim_owner"] = node_name
            self._inflight[item["task_id"]] = (time.time() + lease, leased_item)
            self._bump()
            return item

    def ack(self, task_id: str) -> None:
        self._bump()
        if self._redis:
            self._redis.hdel("vertep:tasks:inflight", task_id)
        else:
            with self._lock:
                self._inflight.pop(task_id, None)

    def renew(self, task_id: str, lease_seconds: int | None = None, *, active_only: bool = False,
              preview_owner: str | None = None) -> bool:
        now = time.time()
        deadline = now + (lease_seconds or int(os.getenv("TASK_LEASE_SECONDS", "90")))
        if self._redis:
            return bool(self._redis.eval(self.RENEW_LUA, 1, "vertep:tasks:inflight",
                                         task_id, deadline, now if active_only else "", preview_owner or ""))
        with self._lock:
            record = self._inflight.get(task_id)
            if (not record or (active_only and record[0] <= time.time())
                    or (preview_owner is not None and record[1].get("_preview_claim_owner") != preview_owner)):
                return False
            self._inflight[task_id] = (deadline, record[1])
            return True

    def acquire_watchdog_lock(self, ttl_seconds: int = 10) -> bool:
        if not self._redis:
            return True
        return bool(self._redis.set("vertep:watchdog:lock", uuid.uuid4().hex, nx=True, ex=ttl_seconds))

    def request_cancel(self, node_name: str, task_id: str) -> None:
        item = {"task_id": task_id, "requested_at": time.time()}
        if self._redis:
            self._redis.rpush(f"vertep:cancellations:{node_name}", json.dumps(item))
            self._redis.expire(f"vertep:cancellations:{node_name}", 3600)
        else:
            with self._lock:
                self._cancellations.setdefault(node_name, []).append(item)

    def forget_cancellation(self, node_name: str, task_id: str) -> None:
        """Remove only a retired owner's cancellation of a reissued preview ID."""
        if self._redis:
            self._redis.eval("""
local rows = redis.call('LRANGE', KEYS[1], 0, -1)
for _, raw in ipairs(rows) do
  if cjson.decode(raw)['task_id'] == ARGV[1] then
    redis.call('LREM', KEYS[1], 0, raw)
  end
end
""", 1, f"vertep:cancellations:{node_name}", task_id)
        else:
            with self._lock:
                pending = self._cancellations.get(node_name, [])
                self._cancellations[node_name] = [row for row in pending
                                                  if row.get("task_id") != task_id]

    def pop_cancellations(self, node_name: str) -> list[dict]:
        if self._redis:
            key = f"vertep:cancellations:{node_name}"
            pipe = self._redis.pipeline()
            pipe.lrange(key, 0, -1)
            pipe.delete(key)
            rows, _ = pipe.execute()
            return [json.loads(row) for row in rows]
        with self._lock:
            return self._cancellations.pop(node_name, [])

    def discard(self, task_id: str) -> None:
        self.ack(task_id)
        if self._redis:
            for raw in self._redis.zrange("vertep:tasks:ready", 0, -1):
                if json.loads(raw).get("task_id") == task_id:
                    self._redis.zrem("vertep:tasks:ready", raw)
        else:
            with self._lock:
                self._local = [row for row in self._local if row[2].get("task_id") != task_id]
                heapq.heapify(self._local)
        self._bump()

    def release(self, task_id: str) -> dict | None:
        if self._redis:
            raw = self._redis.eval(self.RELEASE_LUA, 2, "vertep:tasks:ready", "vertep:tasks:inflight",
                                   task_id, time.time())
            if raw:
                self._bump()
            return json.loads(raw) if raw else None
        item = self._take_inflight(task_id)
        if item:
            item.pop("_preview_claim_owner", None)
            self._bump()
        return self.enqueue(item) if item else None

    def requeue_expired(self, now: float | None = None) -> list[dict]:
        current = now or time.time()
        expired: list[dict] = []
        if self._redis:
            rows = self._redis.eval(self.REQUEUE_LUA, 2, "vertep:tasks:ready", "vertep:tasks:inflight", current)
            items = [json.loads(row) for row in rows]
            if items:
                self._bump()
            # Deterministic ordering: ready queue is a priority-ordered zset, so
            # the requeued tasks come back in score order.  We additionally sort
            # by (priority desc, enqueued_at) for a stable, testable contract.
            items.sort(key=lambda item: (-int(item.get("priority", 5)), float(item.get("enqueued_at", 0)), str(item.get("task_id", ""))))
            return items
        with self._lock:
            task_ids = [task_id for task_id, (deadline, _) in self._inflight.items() if deadline <= current]
            records = [(task_id, self._inflight.pop(task_id)) for task_id in task_ids]
        # Deterministic: oldest lease first, then higher priority, then stable id.
        records.sort(key=lambda pair: (pair[1][0], -int(pair[1][1].get("priority", 5)), str(pair[0])))
        for task_id, (_, item) in records:
            item.pop("_preview_claim_owner", None)
            enqueued = self.enqueue(item)
            expired.append(enqueued)
        return expired

    def _take_inflight(self, task_id: str) -> dict | None:
        if self._redis:
            raw = self._redis.hget("vertep:tasks:inflight", task_id)
            if not raw:
                return None
            self._redis.hdel("vertep:tasks:inflight", task_id)
            return json.loads(raw)["task"]
        with self._lock:
            record = self._inflight.pop(task_id, None)
            return record[1] if record else None

    def dead_letter(self, task: dict, error: str | None = None) -> dict:
        item = dict(task)
        item.update({"error": error, "failed_at": time.time()})
        if self._redis:
            task_id = task.get("task_id")
            if task_id:
                self._redis.hdel("vertep:tasks:inflight", task_id)
            self._redis.rpush("vertep:tasks:dead", json.dumps(item, sort_keys=True))
        else:
            with self._lock:
                task_id = task.get("task_id")
                if task_id:
                    self._inflight.pop(task_id, None)
                self._dead_letters.append(item)
        self._bump()
        return item

    def dead_letters(self) -> list[dict]:
        if self._redis:
            return [json.loads(row) for row in self._redis.lrange("vertep:tasks:dead", 0, -1)]
        with self._lock:
            return [dict(item) for item in self._dead_letters]

    def ready_tasks(self) -> list[dict]:
        if self._redis:
            return [json.loads(raw) for raw in self._redis.zrange("vertep:tasks:ready", 0, -1)]
        with self._lock:
            return [dict(row[2]) for row in self._local]

    def inflight_tasks(self) -> list[dict]:
        if self._redis:
            raw_values = self._redis.hvals("vertep:tasks:inflight")
            return [json.loads(raw)["task"] for raw in raw_values]
        with self._lock:
            return [dict(record[1]) for record in self._inflight.values()]
        with self._lock:
            return [dict(item) for item in self._dead_letters]

    def requeue_dead_letter(self, task_id: str) -> dict | None:
        if self._redis:
            rows = self._redis.lrange("vertep:tasks:dead", 0, -1)
            for raw in rows:
                item = json.loads(raw)
                if item.get("task_id") == task_id:
                    if not self._redis.lrem("vertep:tasks:dead", 1, raw):
                        return None
                    item.pop("error", None)
                    item.pop("failed_at", None)
                    return self.enqueue(item, new_attempt=True)
            return None
        with self._lock:
            index = next((i for i, item in enumerate(self._dead_letters) if item.get("task_id") == task_id), None)
            item = self._dead_letters.pop(index) if index is not None else None
        if item:
            item.pop("error", None)
            item.pop("failed_at", None)
            return self.enqueue(item, new_attempt=True)
        return None
