import json
import os
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Iterable

from .models import Job, Channel

_workers_io_lock = threading.RLock()


class StateRepository(ABC):
    def completed_tasks(self) -> list[dict]:
        return []

    def retention_reason(self, job: Job, *, files_only: bool, queue_idle: bool = False) -> str | None:
        """Fail closed for repositories without a retention evidence contract."""
        return "repository retention metadata unavailable"

    @abstractmethod
    def next_job_sequence(self, year: int, current: int) -> int: ...

    @abstractmethod
    def load_jobs(self) -> Iterable[Job]: ...

    @abstractmethod
    def save_job(self, job: Job) -> None: ...

    @abstractmethod
    def delete_job(self, job_id: str) -> None: ...

    @abstractmethod
    def save_worker(self, worker: dict) -> None: ...

    @abstractmethod
    def load_workers(self, status: str | None = None, capability: str | None = None) -> Iterable[dict]: ...

    @abstractmethod
    def append_event(self, job_id: str, created_at: str, message: str) -> None: ...

    @abstractmethod
    def record_task(self, task: dict, status: str, node_name: str | None = None, error: str | None = None) -> None: ...

    @abstractmethod
    def has_telegram_update(self, chat_id: str, message_id: str) -> bool: ...

    @abstractmethod
    def record_telegram_update(self, chat_id: str, message_id: str, payload: dict) -> None: ...

    def list_channels(self, brand_id: str | None = None) -> list[Channel]:
        return []

    def get_channel(self, channel_id: str) -> Channel | None:
        return None

    def save_channel(self, channel: Channel) -> None:
        pass

    def delete_channel(self, channel_id: str) -> None:
        pass


class FileRepository(StateRepository):
    def retention_reason(self, job: Job, *, files_only: bool, queue_idle: bool = False) -> str | None:
        latest = {}
        try:
            for line in (self.root / ".tasks.jsonl").read_text(encoding="utf-8").splitlines():
                record = json.loads(line)
                task = record["task"]
                if task["job_id"] == job.job_id:
                    latest[task["task_id"]] = record["status"]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError):
            return "task history unreadable"
        if latest and (not files_only or not queue_idle and any(status not in {
                "COMPLETED", "FAILED", "CANCELLED"} for status in latest.values())):
            return "persisted task history or active attempt"
        return None

    def completed_tasks(self) -> list[dict]:
        latest = {}
        try:
            for line in (self.root / ".tasks.jsonl").read_text(encoding="utf-8").splitlines():
                try:
                    record = json.loads(line)
                    latest[record["task"]["task_id"]] = record
                except (ValueError, KeyError, TypeError):
                    continue
        except FileNotFoundError:
            return []
        return [{"task_id": record["task"]["task_id"], "job_id": record["task"]["job_id"],
            "task_type": record["task"].get("task"), "node_name": record.get("node_name")}
            for record in latest.values() if record.get("status") == "COMPLETED"]

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.worker_file = self.root / ".workers.json"
        self.channel_file = self.root / ".channels.json"

    def _load_channels(self) -> dict[str, Channel]:
        try:
            data = json.loads(self.channel_file.read_text(encoding="utf-8"))
            return {cid: Channel.model_validate(c) for cid, c in data.items()}
        except (OSError, ValueError):
            return {}

    def _save_channels(self, channels: dict[str, Channel]) -> None:
        temporary = self.channel_file.with_suffix(".tmp")
        temporary.write_text(json.dumps({cid: c.model_dump(mode="json") for cid, c in channels.items()}, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.channel_file)

    def load_jobs(self) -> Iterable[Job]:
        for path in self.root.glob("*/job.json"):
            try:
                yield Job.model_validate_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue

    def next_job_sequence(self, year: int, current: int) -> int:
        return current + 1

    def save_job(self, job: Job) -> None:
        directory = self.root / job.job_id
        directory.mkdir(parents=True, exist_ok=True)
        from .atomic_write import atomic_write_text
        atomic_write_text(directory / "job.json", job.model_dump_json(indent=2))

    def delete_job(self, job_id: str) -> None:
        return None

    def save_worker(self, worker: dict) -> None:
        from .atomic_write import atomic_write_json
        with _workers_io_lock:
            try:
                current = json.loads(self.worker_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                current = {}
            current[worker["node_name"]] = worker
            atomic_write_json(self.worker_file, current)

    def load_workers(self, status: str | None = None, capability: str | None = None) -> Iterable[dict]:
        with _workers_io_lock:
            try:
                workers = list(json.loads(self.worker_file.read_text(encoding="utf-8")).values())
            except (OSError, ValueError):
                workers = []
        if status:
            workers = [worker for worker in workers if worker.get("status") == status]
        if capability:
            workers = [worker for worker in workers if capability in (worker.get("capabilities") or [])]
        return workers

    def append_event(self, job_id: str, created_at: str, message: str) -> None:
        path = self.root / job_id / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"created_at": created_at, "message": message}, ensure_ascii=False) + "\n")

    def record_task(self, task: dict, status: str, node_name: str | None = None, error: str | None = None) -> None:
        with (self.root / ".tasks.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"task": task, "status": status, "node_name": node_name, "error": error}, ensure_ascii=False) + "\n")

    def has_telegram_update(self, chat_id: str, message_id: str) -> bool:
        path = self.root / ".telegram_updates.json"
        try:
            return f"{chat_id}:{message_id}" in json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False

    def record_telegram_update(self, chat_id: str, message_id: str, payload: dict) -> None:
        path = self.root / ".telegram_updates.json"
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            current = {}
        current[f"{chat_id}:{message_id}"] = payload
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(current, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)

    def list_channels(self, brand_id: str | None = None) -> list[Channel]:
        channels = self._load_channels()
        if brand_id:
            return [c for c in channels.values() if c.brand_id == brand_id]
        return list(channels.values())

    def get_channel(self, channel_id: str) -> Channel | None:
        channels = self._load_channels()
        return channels.get(channel_id)

    def save_channel(self, channel: Channel) -> None:
        channels = self._load_channels()
        channels[channel.channel_id] = channel
        self._save_channels(channels)

    def delete_channel(self, channel_id: str) -> None:
        channels = self._load_channels()
        channels.pop(channel_id, None)
        self._save_channels(channels)


class MemoryRepository(StateRepository):
    def retention_reason(self, job: Job, *, files_only: bool, queue_idle: bool = False) -> str | None:
        records = [record for record in self.tasks.values()
                   if record["task"].get("job_id") == job.job_id]
        if records and (not files_only or not queue_idle and any(record.get("status") not in {
                "COMPLETED", "FAILED", "CANCELLED"} for record in records)):
            return "persisted task history or active attempt"
        return None

    def completed_tasks(self) -> list[dict]:
        return [{"task_id": record["task"]["task_id"], "job_id": record["task"]["job_id"],
            "task_type": record["task"].get("task"), "node_name": record.get("node_name")}
            for record in self.tasks.values() if record["status"] == "COMPLETED"]

    def __init__(self):
        self.jobs: dict[str, Job] = {}
        self.workers: dict[str, dict] = {}
        self.events: list[dict] = []
        self.tasks: dict[str, dict] = {}
        self.telegram_updates: dict[str, dict] = {}
        self.channels: dict[str, Channel] = {}

    def load_jobs(self) -> Iterable[Job]:
        return list(self.jobs.values())

    def next_job_sequence(self, year: int, current: int) -> int:
        return current + 1

    def save_job(self, job: Job) -> None:
        self.jobs[job.job_id] = job.model_copy(deep=True)

    def delete_job(self, job_id: str) -> None:
        self.jobs.pop(job_id, None)

    def save_worker(self, worker: dict) -> None:
        self.workers[worker["node_name"]] = dict(worker)

    def load_workers(self, status: str | None = None, capability: str | None = None) -> Iterable[dict]:
        workers = list(self.workers.values())
        if status:
            workers = [worker for worker in workers if worker.get("status") == status]
        if capability:
            workers = [worker for worker in workers if capability in (worker.get("capabilities") or [])]
        return workers

    def append_event(self, job_id: str, created_at: str, message: str) -> None:
        self.events.append({"job_id": job_id, "created_at": created_at, "message": message})

    def record_task(self, task: dict, status: str, node_name: str | None = None, error: str | None = None) -> None:
        self.tasks[task["task_id"]] = {"task": dict(task), "status": status, "node_name": node_name, "error": error}

    def has_telegram_update(self, chat_id: str, message_id: str) -> bool:
        return f"{chat_id}:{message_id}" in self.telegram_updates

    def record_telegram_update(self, chat_id: str, message_id: str, payload: dict) -> None:
        self.telegram_updates[f"{chat_id}:{message_id}"] = dict(payload)

    def list_channels(self, brand_id: str | None = None) -> list[Channel]:
        if brand_id:
            return [c for c in self.channels.values() if c.brand_id == brand_id]
        return list(self.channels.values())

    def get_channel(self, channel_id: str) -> Channel | None:
        return self.channels.get(channel_id)

    def save_channel(self, channel: Channel) -> None:
        self.channels[channel.channel_id] = channel

    def delete_channel(self, channel_id: str) -> None:
        self.channels.pop(channel_id, None)


class PostgresRepository(StateRepository):
    def retention_reason(self, job: Job, *, files_only: bool, queue_idle: bool = False) -> str | None:
        # Legacy migration populated separate receipts/attempt records. They
        # can exist even if the current Job payload does not mention them.
        with self.psycopg.connect(self.dsn) as connection:
            if files_only:
                row = connection.execute(
                    """SELECT
                        NOT %s AND EXISTS(SELECT 1 FROM task_attempts WHERE job_id=%s AND status NOT IN
                               ('COMPLETED','FAILED','CANCELLED')),
                        EXISTS(SELECT 1 FROM publications WHERE job_id=%s AND status <> 'PUBLISHED')""",
                    (queue_idle, job.job_id, job.job_id)).fetchone()
                if any(row):
                    return "persisted task or publication is not terminal"
                artifacts = connection.execute(
                    "SELECT artifact_id,path,sha256 FROM artifacts WHERE job_id=%s", (job.job_id,)).fetchall()
                if set(artifacts) != {(item.artifact_id, item.path, item.sha256)
                                      for item in job.artifacts}:
                    return "repository artifact metadata differs from job"
            else:
                row = connection.execute(
                    """SELECT
                        EXISTS(SELECT 1 FROM task_attempts WHERE job_id=%s),
                        EXISTS(SELECT 1 FROM publications WHERE job_id=%s),
                        EXISTS(SELECT 1 FROM artifacts WHERE job_id=%s),
                        EXISTS(SELECT 1 FROM scenes WHERE job_id=%s),
                        EXISTS(SELECT 1 FROM stage_attempts WHERE job_id=%s)""",
                    (job.job_id,) * 5).fetchone()
                if any(row):
                    return "persisted publication, task or artifact history"
        return None

    def completed_tasks(self) -> list[dict]:
        with self.psycopg.connect(self.dsn) as connection:
            rows = connection.execute("SELECT task_id,job_id,task_type,node_name FROM task_attempts WHERE status='COMPLETED'").fetchall()
        return [dict(zip(("task_id", "job_id", "task_type", "node_name"), row)) for row in rows]

    """Optional backend. Importing the project never requires psycopg."""

    def __init__(self, dsn: str):
        try:
            import psycopg
        except ImportError as error:
            raise RuntimeError("PostgreSQL backend requires the optional psycopg package") from error
        self.psycopg = psycopg
        self.dsn = dsn

    def load_jobs(self) -> Iterable[Job]:
        with self.psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT payload FROM jobs ORDER BY created_at")
            return [Job.model_validate(row[0]) for row in cursor.fetchall()]

    def next_job_sequence(self, year: int, current: int) -> int:
        with self.psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute("""INSERT INTO job_sequences(year,next_value) VALUES(%s,1)
                ON CONFLICT(year) DO UPDATE SET next_value=job_sequences.next_value+1 RETURNING next_value""", (year,))
            return int(cursor.fetchone()[0])

    def save_job(self, job: Job) -> None:
        payload = job.model_dump(mode="json")
        with self.psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute("""INSERT INTO jobs(job_id,topic,character_id,status,priority,source,created_at,payload)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(job_id) DO UPDATE SET
                status=excluded.status,priority=excluded.priority,payload=excluded.payload""",
                (job.job_id, job.topic, job.character_id, job.status.value, job.priority, job.source,
                 job.created_at, json.dumps(payload)))
            cursor.execute("DELETE FROM scenes WHERE job_id=%s", (job.job_id,))
            for scene in job.scenes:
                cursor.execute("""INSERT INTO scenes(job_id,scene_id,scene_index,status,payload)
                    VALUES(%s,%s,%s,%s,%s)""", (job.job_id, scene.scene_id, scene.index,
                                                  scene.status.value, json.dumps(scene.model_dump(mode="json"))))
            cursor.execute("DELETE FROM artifacts WHERE job_id=%s", (job.job_id,))
            for artifact in job.artifacts:
                provenance = {"task_id": artifact.task_id, "node_name": artifact.node_name,
                              "workflow": artifact.workflow}
                cursor.execute("""INSERT INTO artifacts(artifact_id,job_id,scene_id,kind,path,mime_type,size,
                    sha256,provenance,created_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (artifact.artifact_id, job.job_id, artifact.scene_id, artifact.kind, artifact.path,
                     artifact.mime_type, artifact.size, artifact.sha256, json.dumps(provenance),
                     artifact.created_at))
            cursor.execute("DELETE FROM stage_attempts WHERE job_id=%s", (job.job_id,))
            for stage_name, stage in job.stages.items():
                for attempt in stage.attempts:
                    cursor.execute("""INSERT INTO stage_attempts(job_id,stage_name,attempt,status,payload)
                        VALUES(%s,%s,%s,%s,%s)""", (job.job_id, stage_name, attempt.attempt,
                                                     attempt.status, json.dumps(attempt.model_dump(mode="json"))))

    def delete_job(self, job_id: str) -> None:
        with self.psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute("DELETE FROM jobs WHERE job_id=%s", (job_id,))

    def save_worker(self, worker: dict) -> None:
        with self.psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute("""INSERT INTO workers(node_name,status,last_seen,capabilities) VALUES(%s,%s,%s,%s)
                ON CONFLICT(node_name) DO UPDATE SET status=excluded.status,last_seen=excluded.last_seen,
                capabilities=excluded.capabilities""", (worker["node_name"], worker["status"], worker["last_seen"],
                                                         json.dumps(worker)))

    def load_workers(self, status: str | None = None, capability: str | None = None) -> Iterable[dict]:
        with self.psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT capabilities FROM workers")
            workers = [row[0] for row in cursor.fetchall()]
            if status:
                workers = [worker for worker in workers if worker.get("status") == status]
            if capability:
                workers = [worker for worker in workers if capability in (worker.get("capabilities") or [])]
            return workers

    def append_event(self, job_id: str, created_at: str, message: str) -> None:
        with self.psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute("INSERT INTO job_events(job_id,created_at,message) VALUES(%s,%s,%s)", (job_id, created_at, message))

    def record_task(self, task: dict, status: str, node_name: str | None = None, error: str | None = None) -> None:
        with self.psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute("""INSERT INTO task_attempts(task_id,job_id,node_name,task_type,status,error)
                VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(task_id) DO UPDATE SET node_name=excluded.node_name,
                status=excluded.status,error=excluded.error,completed_at=CASE WHEN excluded.status IN ('COMPLETED','FAILED','CANCELLED') THEN now() END""",
                (task["task_id"], task["job_id"], node_name, task.get("task", "image"), status, error))

    def has_telegram_update(self, chat_id: str, message_id: str) -> bool:
        with self.psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            # Telegram sends numeric ids; the columns are TEXT (psycopg would bind an int as bigint).
            cursor.execute("SELECT 1 FROM telegram_updates WHERE chat_id=%s AND message_id=%s", (str(chat_id), str(message_id)))
            return cursor.fetchone() is not None

    def record_telegram_update(self, chat_id: str, message_id: str, payload: dict) -> None:
        with self.psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute("INSERT INTO telegram_updates(chat_id,message_id,payload) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                           (str(chat_id), str(message_id), json.dumps(payload)))

    def list_channels(self, brand_id: str | None = None) -> list[Channel]:
        with self.psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            if brand_id:
                cursor.execute("SELECT channel_id, brand_id, channel_type, target, enabled, created_at, metadata FROM channels WHERE brand_id=%s ORDER BY created_at", (brand_id,))
            else:
                cursor.execute("SELECT channel_id, brand_id, channel_type, target, enabled, created_at, metadata FROM channels ORDER BY created_at")
            return [Channel(channel_id=row[0], brand_id=row[1], channel_type=row[2], target=row[3],
                            enabled=row[4], created_at=row[5].isoformat() if hasattr(row[5], 'isoformat') else str(row[5]),
                            metadata=row[6] if isinstance(row[6], dict) else json.loads(row[6]) if row[6] else {})
                    for row in cursor.fetchall()]

    def get_channel(self, channel_id: str) -> Channel | None:
        with self.psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT channel_id, brand_id, channel_type, target, enabled, created_at, metadata FROM channels WHERE channel_id=%s", (channel_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return Channel(channel_id=row[0], brand_id=row[1], channel_type=row[2], target=row[3],
                           enabled=row[4], created_at=row[5].isoformat() if hasattr(row[5], 'isoformat') else str(row[5]),
                           metadata=row[6] if isinstance(row[6], dict) else json.loads(row[6]) if row[6] else {})

    def save_channel(self, channel: Channel) -> None:
        with self.psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute("""INSERT INTO channels(channel_id, brand_id, channel_type, target, enabled, created_at, metadata)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(channel_id) DO UPDATE SET
                target=excluded.target, enabled=excluded.enabled, metadata=excluded.metadata""",
                (channel.channel_id, channel.brand_id, channel.channel_type, channel.target,
                 channel.enabled, channel.created_at, json.dumps(channel.metadata)))

    def delete_channel(self, channel_id: str) -> None:
        with self.psycopg.connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute("DELETE FROM channels WHERE channel_id=%s", (channel_id,))


def build_repository(root: str | Path) -> StateRepository:
    backend = os.getenv("STORAGE_BACKEND", "file").lower()
    if backend == "memory":
        return MemoryRepository()
    if backend == "postgres":
        return PostgresRepository(os.getenv("DATABASE_URL", "postgresql://vertep@postgres/vertep"))
    return FileRepository(root)
