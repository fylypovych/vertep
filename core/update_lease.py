"""Crash-safe local update lease used to fence concurrent update agents."""

import ipaddress
import json
import os
import stat
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

if os.name == "nt":
    import msvcrt
else:
    import fcntl


def update_database_url() -> str:
    """Route the appliance's host DSN over the Compose database network.

    Docker can forward the published loopback port to a module bridge after
    PostgreSQL joins it. The module's pg_hba rules must reject the CORE user
    there. Address the database on its primary Compose bridge directly instead.
    """
    dsn = os.getenv("UPDATE_DATABASE_URL", "")
    root = os.getenv("VERTEP_ROOT")
    if not root or not dsn.startswith(("postgresql://vertep:", "postgres://vertep:")):
        return dsn
    url = urlsplit(dsn)
    if (url.netloc.rpartition("@")[2] != "127.0.0.1:5432" or url.path != "/vertep"
            or url.query or not (Path(root) / "docker-compose.yml").is_file()):
        return dsn

    compose = ["docker", "compose", "--env-file", str(Path(root) / ".env"),
               "-f", str(Path(root) / "docker-compose.yml")]
    try:
        container = subprocess.check_output([*compose, "ps", "-q", "postgres"],
                                            text=True, timeout=15, stderr=subprocess.PIPE).strip()
        if not container:
            raise ValueError("PostgreSQL container is not running")
        info, = json.loads(subprocess.check_output(
            ["docker", "inspect", "--type", "container", container],
            text=True, timeout=15, stderr=subprocess.PIPE))
        project = info["Config"]["Labels"]["com.docker.compose.project"]
        network = info["NetworkSettings"]["Networks"][f"{project}_default"]
        address = str(ipaddress.IPv4Address(network["IPAddress"]))
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError) as error:
        raise RuntimeError("Не вдалося знайти PostgreSQL в основній мережі Vertep") from error
    credentials = url.netloc.rpartition("@")[0]
    return url._replace(netloc=f"{credentials}@{address}:5432").geturl()


def open_lock(path: Path):
    """Open a lock file of the state directory, which containers can write, without following links."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        return path.open("a+", encoding="utf-8")
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        descriptor = os.open(path.name, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK,
                             0o600, dir_fd=directory)
    finally:
        os.close(directory)
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(descriptor)
        raise OSError(f"Unsafe lock file: {path}")
    return os.fdopen(descriptor, "a+", encoding="utf-8")


def _lock(file) -> None:
    if os.name == "nt":
        file.seek(0)
        file.write("\0")
        file.flush()
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise BlockingIOError from error
    else:
        fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(file) -> None:
    if os.name == "nt":
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(file.fileno(), fcntl.LOCK_UN)


_FENCE_TABLE = """CREATE TABLE IF NOT EXISTS update_fences(
    name TEXT PRIMARY KEY, epoch BIGINT NOT NULL, operation_id TEXT NOT NULL,
    owner TEXT NOT NULL, acquired_at TIMESTAMPTZ NOT NULL DEFAULT now())"""


def _owner() -> str:
    return f"{os.uname().nodename if hasattr(os, 'uname') else 'windows'}:{os.getpid()}"


@contextmanager
def local_update_lock(state_dir: Path):
    """Hold only the host lock of the updater; BlockingIOError while an operation runs."""
    path = state_dir / ("update.lock.guard" if os.name == "nt" else "update.lock")
    with open_lock(path) as file:
        _lock(file)
        try:
            yield
        finally:
            _unlock(file)


class UpdateLeaseBusy(RuntimeError):
    """The local or distributed lease is owned by a different executor."""


class UpdateRunnerBusy(RuntimeError):
    """Startup recovery or the queue runner is already handling the host."""


class UpdateDatabaseUnavailable(RuntimeError):
    """The PostgreSQL fence database is temporarily unavailable."""


@contextmanager
def update_runner_lock(state_dir: Path):
    """Serialize startup recovery and the queue consumer for their entire run.

    This is only an orchestration lock, not permission to mutate a release.
    Individual update/recovery operations still require UpdateLease and its
    distributed fence. Keep it separate from update.lock: startup must also
    exclude the queue consumer while checking/restarting the recovered stack.
    """
    path = state_dir / "update-runner.lock"
    deadline = time.monotonic() + float(os.getenv("UPDATE_RUNNER_WAIT_SECONDS", "1800"))
    with open_lock(path) as file:
        while True:
            try:
                _lock(file)
                break
            except BlockingIOError as error:
                if time.monotonic() >= deadline:
                    raise UpdateRunnerBusy("Another update or startup recovery runner is active") from error
                time.sleep(float(os.getenv("UPDATE_LEASE_POLL_SECONDS", "5")))
        try:
            yield
        finally:
            _unlock(file)


class UpdateLease:
    def __init__(self, state_dir: Path, operation_id: str):
        self.path = state_dir / "update.lock"
        self.lock_path = (state_dir / "update.lock.guard") if os.name == "nt" else self.path
        self.operation_id = operation_id
        # Written by scripts/vertep while it replaces the PostgreSQL that holds the fence.
        self.handover_path = state_dir / "database-handover"
        self._file = None
        self._database = None
        self.fence_epoch = None

    @property
    def distributed(self) -> bool:
        return self._database is not None

    @staticmethod
    def _dsn() -> str:
        return (update_database_url() if "UPDATE_DATABASE_URL" in os.environ
                else os.getenv("DATABASE_URL", ""))

    def _acquire_distributed(self) -> None:
        try:
            dsn = self._dsn()
        except RuntimeError as error:
            # Docker may be up before its PostgreSQL container has joined the network.
            raise UpdateDatabaseUnavailable("PostgreSQL update fence is unavailable") from error
        required = os.getenv("UPDATE_REQUIRE_DISTRIBUTED_FENCE", "").lower() == "true"
        if not dsn:
            if required:
                raise RuntimeError("Distributed update fencing requires UPDATE_DATABASE_URL")
            return
        import psycopg
        try:
            self._database = psycopg.connect(dsn, autocommit=True, connect_timeout=5)
            acquired = self._database.execute(
                "SELECT pg_try_advisory_lock(%s)", (37031809926992,)).fetchone()[0]
            if not acquired:
                raise UpdateLeaseBusy("Another CORE replica holds the distributed update fence")
            self._database.execute(_FENCE_TABLE)
            row = self._database.execute("""INSERT INTO update_fences(name,epoch,operation_id,owner,acquired_at)
                VALUES('global',1,%s,%s,now()) ON CONFLICT(name) DO UPDATE SET
                epoch=update_fences.epoch+1,operation_id=excluded.operation_id,
                owner=excluded.owner,acquired_at=excluded.acquired_at RETURNING epoch""",
                (self.operation_id, _owner()),
            ).fetchone()
            self.fence_epoch = int(row[0])
        except Exception as error:
            if self._database is not None:
                self._database.close()
                self._database = None
            if isinstance(error, getattr(psycopg, "OperationalError", ())):
                raise UpdateDatabaseUnavailable("PostgreSQL update fence is unavailable") from error
            raise

    def __enter__(self):
        self._file = open_lock(self.lock_path)
        try:
            _lock(self._file)
        except BlockingIOError as error:
            self._file.close()
            self._file = None
            raise UpdateLeaseBusy("Another update operation holds the update lease") from error
        try:
            self.handover_path.unlink(missing_ok=True)
            self._acquire_distributed()
        except Exception:
            _unlock(self._file)
            self._file.close()
            self._file = None
            raise
        metadata = {"operation_id": self.operation_id, "pid": os.getpid(),
                    "acquired_at": datetime.now(timezone.utc).isoformat(),
                    "fence_epoch": self.fence_epoch}
        if os.name == "nt":
            self.path.write_text(json.dumps(metadata), encoding="utf-8")
        else:
            self._file.seek(0)
            self._file.truncate()
            json.dump(metadata, self._file)
            self._file.flush()
            os.fsync(self._file.fileno())
        return self

    def assert_current(self) -> None:
        """Refuse a mutation once this lease has been lost or superseded.

        A dropped database connection silently releases the advisory lock, so
        the distributed epoch is re-read immediately before every host
        mutation; a mismatch means another agent owns the update now.
        """
        if self._file is None:
            raise RuntimeError("Mutation blocked: the update lease is not held")
        try:
            metadata = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise RuntimeError("Mutation blocked: the update lease record is unreadable") from error
        if not isinstance(metadata, dict) or metadata.get("operation_id") != self.operation_id:
            raise RuntimeError("Mutation blocked: the local update lease was taken over")
        if self._database is None:
            return
        if self._handover():
            self._assert_during_handover()
            return
        try:
            row = self._database.execute(
                "SELECT epoch, operation_id FROM update_fences WHERE name='global'").fetchone()
        except Exception as error:
            if self._handover():  # announced between the two reads
                self._assert_during_handover()
                return
            raise RuntimeError("Mutation blocked: the distributed update fence is unavailable") from error
        if row is None or int(row[0]) != int(self.fence_epoch or -1) or str(row[1]) != self.operation_id:
            raise RuntimeError("Mutation blocked: the distributed update fence was lost")

    def _handover(self) -> str:
        try:
            return self.handover_path.read_text(encoding="utf-8").strip() or "replacing"
        except FileNotFoundError:
            return ""

    def _assert_during_handover(self) -> None:
        """Keep the operation while it replaces its own fence database.

        The local lock is held throughout. An absent database is expected here; one that
        answers must give this session the advisory lock again. Once the host reports
        "ready", the epoch is proven too and the marker is removed: the host continues
        only then. The epoch may be older after a rollback restored the database copy.
        """
        import psycopg

        lost = RuntimeError("Mutation blocked: the distributed update fence was lost")
        try:
            try:
                self._database.execute("SELECT 1")
            except Exception:  # noqa: BLE001 - the replaced database dropped the session
                self._database.close()
                self._database = psycopg.connect(self._dsn(), autocommit=True, connect_timeout=5)
                if not self._database.execute(
                        "SELECT pg_try_advisory_lock(%s)", (37031809926992,)).fetchone()[0]:
                    self._database.close()
                    raise lost
            if self._handover() != "ready":
                return
            self._database.execute(_FENCE_TABLE)
            row = self._database.execute(
                "SELECT epoch, operation_id FROM update_fences WHERE name='global'").fetchone()
            epoch = int(self.fence_epoch or -1)
            if row is not None and (int(row[0]) > epoch
                                    or int(row[0]) == epoch and str(row[1]) != self.operation_id):
                raise lost
            self._database.execute("""INSERT INTO update_fences(name,epoch,operation_id,owner)
                VALUES('global',%s,%s,%s) ON CONFLICT(name) DO UPDATE SET
                epoch=excluded.epoch,operation_id=excluded.operation_id,owner=excluded.owner""",
                (epoch, self.operation_id, _owner()))
        except Exception as error:  # noqa: BLE001 - not answering yet; the next check retries
            if error is lost:
                raise
            return
        self.handover_path.unlink(missing_ok=True)

    def __exit__(self, *_):
        if self._file is not None:
            self.handover_path.unlink(missing_ok=True)
        if self._database is not None:
            try:
                self._database.execute("SELECT pg_advisory_unlock(%s)", (37031809926992,))
            except Exception:  # noqa: BLE001 - a lost database already released the lock
                # A session advisory lock dies with its connection. When the database was
                # lost mid-operation the unlock cannot run, and raising here would replace
                # the operation's correlated outcome and skip the local unlock (#401 F2).
                pass
            finally:
                self._database.close()
                self._database = None
        if self._file is not None:
            _unlock(self._file)
            self._file.close()
            self._file = None
