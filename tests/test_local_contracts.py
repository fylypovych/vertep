import json
import re
import subprocess
import sys
import os
import stat
import time
from pathlib import Path

import httpx

from fastapi.testclient import TestClient

from adapters.tts import TTSAdapter
from core.security import _hash_secret
from core.app import app
from core.models import Job, JobStatus, StageName, StageStatus
from core.pipeline import prepare_job
from core.repository import FileRepository, MemoryRepository
from core.maintenance import cleanup_jobs, cleanup_temporary_files
from core.workflows import WorkflowRegistry, validate_workflow
from worker.service import gpu_info, submit_result, worker_status


def sample_job():
    return Job(job_id="2026-123456", topic="Repository", character_id="did_samogon", priority=5,
               status=JobStatus.NEW, created_at="2026-01-01T00:00:00+00:00")


def test_memory_and_atomic_file_repositories(tmp_path):
    job = sample_job()
    memory = MemoryRepository()
    memory.save_job(job)
    job.status = JobStatus.FAILED
    assert list(memory.load_jobs())[0].status == JobStatus.NEW
    files = FileRepository(tmp_path)
    files.save_job(job)
    assert list(files.load_jobs())[0].status == JobStatus.FAILED
    assert not list(tmp_path.rglob("*.tmp"))
    files.append_event(job.job_id, job.created_at, "TEST EVENT")
    task = {"task_id": "task-1", "job_id": job.job_id, "task": "image"}
    files.record_task(task, "QUEUED")
    files.record_telegram_update("chat", "message", {"ok": True})
    assert files.has_telegram_update("chat", "message") is True
    assert (tmp_path / job.job_id / "events.jsonl").is_file()
    assert memory.next_job_sequence(2026, 41) == 42


def test_mock_tts_creates_wav_manifest(tmp_path):
    output = tmp_path / "voice.wav"
    result = TTSAdapter("mock").synthesize("Тест", output, 0.2, {"voice": "mock"})
    assert result["status"] == "READY"
    assert output.stat().st_size > 100
    assert output.with_suffix(".json").is_file()


def test_preparation_stops_at_script_approval_before_any_tts(monkeypatch, tmp_path):
    """TTS runs only after the script is approved: preparing a job never synthesizes voice."""
    from core.pipeline import JobStore

    monkeypatch.setenv("LOCAL_WORKER_FALLBACK", "true")
    monkeypatch.setenv("TTS_PROVIDER", "test")
    monkeypatch.setenv("CHARACTERS_ROOT", str(tmp_path / "characters"))
    calls = {"count": 0}

    def synthesize(self, text, output, duration=3, voice=None):
        calls["count"] += 1
        return {"status": "READY"}

    monkeypatch.setattr(TTSAdapter, "synthesize", synthesize)
    store = JobStore(str(tmp_path), MemoryRepository())
    from core.configuration import CharacterConfig, save_character
    save_character(tmp_path / "characters", CharacterConfig(id="did_samogon", name="Test"))
    job = store.create("TTS after approval", "did_samogon", 5)

    prepare_job(store, job)

    assert job.status == JobStatus.SCRIPT_PENDING_APPROVAL
    assert calls["count"] == 0


def test_workflow_registry_validation(tmp_path):
    registry = WorkflowRegistry(tmp_path)
    workflow = {"1": {"class_type": "SaveImage", "inputs": {"text": "{{TOPIC}}"}}}
    assert validate_workflow(workflow)["valid"] is True
    registry.save("image", "test.json", workflow)
    assert registry.list()[0]["valid"] is True
    assert registry.load("image", "test.json")["workflow"] == workflow
    assert registry.delete("image", "test.json") == {
        "deleted": "workflows/image/test.json", "dependencies": None, "archived": True}
    assert registry.list() == []


def test_workflow_registry_usage_lists_dependent_jobs_and_characters(tmp_path, monkeypatch):
    monkeypatch.setenv("CHARACTERS_ROOT", str(tmp_path / "chars"))
    registry = WorkflowRegistry(tmp_path)
    workflow = {"1": {"class_type": "SaveImage", "inputs": {"text": "{{TOPIC}}"}}}
    registry.save("image", "demo.json", workflow)
    from core.state import store
    store.jobs.clear()
    from core.models import Job, JobStatus
    store.jobs["job-1"] = Job(job_id="job-1", topic="test", character_id="ch-1", priority=5,
                              status=JobStatus.READY, created_at="2026-01-01T00:00:00+00:00",
                              workflow="workflows/image/demo.json")
    chars = tmp_path / "chars"
    char_dir = chars / "ch-1"
    char_dir.mkdir(parents=True)
    from core.configuration import CharacterConfig, save_character
    save_character(chars, CharacterConfig(id="ch-1", name="Test", workflow="workflows/image/demo.json"))
    usage = registry.usage("image", "demo.json")
    assert usage["total_jobs"] == 1
    assert usage["total_characters"] == 1
    assert usage["characters"][0]["character_id"] == "ch-1"


def test_roles_metrics_and_worker_log_ingestion(monkeypatch):
    password = "moderator-password-long"
    monkeypatch.setenv("ADMIN_PASSWORD", "fallback-admin-password")
    monkeypatch.setenv("USERS_JSON", json.dumps({"reader": {"password_hash": _hash_secret(password), "role": "moderator"}}))
    monkeypatch.setenv("WORKER_TOKENS", "log-worker:log-secret")
    client = TestClient(app)
    metrics = client.get("/api/metrics", auth=("reader", password))
    assert metrics.status_code == 200
    assert {"queue_dead_letter", "jobs_scheduled", "scenes_by_status"} <= metrics.json().keys()
    assert client.post("/api/jobs", json={"topic": "forbidden"}, auth=("reader", password)).status_code == 403
    response = client.post("/api/logs/ingest", json={"node_name": "log-worker", "entries": [{"level": "INFO", "message": "hello"}]},
                           headers={"X-Vertep-Token": "log-secret"})
    assert response.status_code == 200


def test_worker_compose_is_standalone_and_role_plan_is_manifest_driven():
    worker_compose = open("docker-compose.worker.yml", encoding="utf-8").read()
    assert "postgres:" not in worker_compose
    assert "redis:" not in worker_compose
    assert "depends_on:" not in worker_compose
    assert "network_mode: host" in worker_compose
    assert "COMFYUI_URL: http://127.0.0.1:8188" in worker_compose
    def services(component, *modules):
        args = ["--modules", *modules] if modules else []
        out = subprocess.run([sys.executable, "installer/role-plan.py", "installer/manifest.json",
                              component, "services", *args], check=True, capture_output=True, text=True)
        return set(out.stdout.splitlines())
    assert "vertep-core" in services("core")
    assert {"vertep-worker", "vertep-comfyui"} <= services("worker", "image")
    manifest = json.load(open("installer/manifest.json", encoding="utf-8"))
    assert {"profiles", "roles"}.isdisjoint(manifest)


def test_status_renderer_survives_offline_core():
    result = subprocess.run([sys.executable, "scripts/status.py"], input="{}", check=True,
                            capture_output=True, text=True)
    assert "VERTEP" in result.stdout


def test_update_applies_migrations_before_core_rebuild():
    script = open("scripts/vertep", encoding="utf-8").read()
    migration = script.index('psql -v ON_ERROR_STOP=1 -U vertep -d vertep < "$migration"')
    core_rebuild = script.index('up -d --force-recreate --no-deps --remove-orphans')
    assert script.index("pg_isready") < migration < core_rebuild
    # Backfills run from the activated release's own migrate image, never from a host
    # release path inside the previous core container (it is not mounted there).
    backfills = script.index("run --rm --no-deps -T migrate")
    assert migration < backfills < core_rebuild
    assert 'exec -T core python3 "$release_root/scripts/migrate.py"' not in script
    assert "systemctl enable --no-reload --now vertep-update.path" in script
    assert "restart-runtime)" in script
    assert "VERTEP_UPDATE_STATUS_FILE" in script
    assert "node_roles.json" not in script
    assert all(f"  {command})" in script for command in ("start", "stop", "restart", "recover"))
    assert "Всі сервіси Vertep запущено і працюють." in script
    assert "Сервіси Vertep зупинено. Дані збережено." in script
    assert "Оновлення заблоковано станом системи." in script
    reconciliation = script.index('compose_with_progress up -d --no-deps postgres redis')
    assert reconciliation < migration < core_rebuild
    assert 'up -d --force-recreate --no-deps postgres redis' not in script
    assert script.count('up -d --force-recreate --no-deps --remove-orphans') == 2


def test_status_shows_the_final_update_error_without_html_noise():
    payload = {"update": {"state": "FAILED", "message": "pulling layers\n\nimage &lt;core&gt; missing\n"}}
    result = subprocess.run([sys.executable, "scripts/status.py"], input=json.dumps(payload), check=True,
                            capture_output=True, text=True, encoding="utf-8")
    assert "image <core> missing" in result.stdout
    assert "pulling layers" not in result.stdout and "&lt;" not in result.stdout


def test_node_registration_push_token_has_forward_migration():
    root = Path(__file__).parents[1]
    migration = (root / "db" / "009_node_registration_push_token.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS push_token" in migration
    assert "BOOLEAN NOT NULL DEFAULT FALSE" in migration


def test_web_v2_settings_sources_are_utf8_localized_and_use_shared_confirmation():
    settings_root = Path("web-v2/src/app/settings")
    source = "\n".join(
        path.read_text(encoding="utf-8") for path in sorted(settings_root.rglob("*.ts"))
    )
    assert "�" not in source
    assert not re.search(r"\?{3,}", source)
    assert "Busy воркерів" not in source
    assert "Promote canary" not in source
    assert "Rollback canary" not in source
    assert "if (!confirm(" not in source


def test_appliance_backup_service_can_read_protected_sources():
    compose = Path("deploy/docker-compose.yml").read_text(encoding="utf-8")
    start = compose.index("  backup-service:")
    backup = compose[start:compose.index("  postgres:", start)]
    assert 'user: "0:0"' in backup
    assert 'cap_drop: ["ALL"]' in backup
    assert 'no-new-privileges:true' in backup


def test_worker_converts_rejected_artifact_to_failed_result():
    payloads = []

    def handler(request):
        payload = json.loads(request.content)
        payloads.append(payload)
        return httpx.Response(400 if len(payloads) == 1 else 200, text="bad signature")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        submit_result(client, "http://core", {"job_id": "job", "task_id": "task", "node_name": "gpu",
                                              "success": True, "images": []})
    assert len(payloads) == 2
    assert payloads[1]["success"] is False
    assert "rejected" in payloads[1]["error"]


def test_worker_reports_error_when_required_gpu_is_unavailable():
    assert worker_status({"gpu_available": False}, require_gpu=True) == "ERROR"
    assert worker_status({"gpu_available": False}, require_gpu=False) == "READY"
    assert worker_status({"gpu_available": True}, require_gpu=True, busy=True) == "BUSY"


def test_gtx_1660_installer_profile_is_turing_low_vram():
    result = subprocess.run([sys.executable, "installer/gpu-profile.py", "--name",
                             "NVIDIA GeForce GTX 1660", "--vram-mb", "6144",
                             "--compute-capability", "7.5"], check=True, capture_output=True, text=True)
    profile = json.loads(result.stdout)
    assert profile["profile_id"] == "gtx1660-6gb"
    assert profile["architecture"] == "Turing"
    assert profile["compute_capability"] == "7.5"
    assert profile["vram_mb"] == 6144
    assert profile["supported"] is True
    assert profile["comfyui_args"] == "--lowvram"
    assert profile["torch_index_url"].endswith("/cu124")
    assert "torch==2.6.0" in profile["torch_packages"]
    assert profile["recommended_tasks"] == ["image"]


def test_worker_heartbeat_exposes_gtx_1660_profile(monkeypatch):
    class Result:
        stdout = "NVIDIA GeForce GTX 1660, 6144, 5980, 51, 12, 550.54.14, 7.5\n"

    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: Result())
    metrics = gpu_info()
    assert metrics["gpu_available"] is True
    assert metrics["gpu_profile"] == "gtx1660-6gb"
    assert metrics["gpu_architecture"] == "Turing"
    assert metrics["compute_capability"] == "7.5"
    assert metrics["driver_version"] == "550.54.14"


def test_worker_gpu_probe_recovers_after_nvml_failure(monkeypatch):
    from worker import service

    sample = "NVIDIA GeForce GTX 1660, 6144, 5980, 51, 12, 550.54.14, 7.5"
    readings = iter([sample, None, sample])
    monkeypatch.setenv("CUDA_VERSION", "12.4")
    monkeypatch.setattr(service, "_comfy_cuda_metrics", lambda _info: None)

    def run(*args, **kwargs):
        if args[0] == ["nvidia-smi"]:  # the banner with the driver's CUDA ceiling
            return subprocess.CompletedProcess(args[0], 0, stdout="")
        reading = next(readings)
        if reading is None:
            raise subprocess.CalledProcessError(1, args[0])
        return subprocess.CompletedProcess(args[0], 0, stdout=reading)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(service, "__name__", "__main__")
    assert service.gpu_info()["gpu_available"]
    assert not service.gpu_info()["gpu_available"]
    assert service.gpu_info()["gpu_available"]


def test_a_message_instead_of_the_nvidia_smi_table_means_no_gpu(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(
        args[0], 0, stdout="No devices were found\n"))
    assert gpu_info()["gpu_available"] is False


def test_multi_gpu_worker_reports_the_largest_single_gpu(monkeypatch):
    """#538 AC5: a task needing 10 GB must not land on a node with two 6 GB cards."""
    class Result:
        stdout = ("NVIDIA GeForce GTX 1660, 6144, 5000, 51, 12, 550.54.14, 7.5\n"
                  "NVIDIA GeForce GTX 1660, 6144, 5900, 48, 3, 550.54.14, 7.5\n")

    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: Result())
    metrics = gpu_info()
    assert metrics["gpu_count"] == 2
    assert metrics["vram_mb"] == 6144 and metrics["free_vram_mb"] == 5900
    assert [gpu["free_vram_mb"] for gpu in metrics["gpus"]] == [5000, 5900]


def test_comfyui_worker_is_loopback_only_and_uses_gpu_profile():
    unit = open("installer/vertep-comfyui.service", encoding="utf-8").read()
    installer = open("installer/install-comfyui.sh", encoding="utf-8").read()
    assert "--listen 127.0.0.1" in unit
    assert "EnvironmentFile=-/etc/vertep/gpu.env" in unit
    assert "$COMFYUI_ARGS" in unit
    assert "torch.cuda.is_available()" in installer
    assert "gpu-profile.py" in installer


def test_generate_and_upgrade_env(tmp_path):
    template = tmp_path / ".env.example"
    output = tmp_path / ".env"
    template.write_text("ADMIN_PASSWORD=replace\nNODE_API_TOKEN=replace\nPOSTGRES_PASSWORD=replace\nTELEGRAM_WEBHOOK_SECRET=\nNEW_KEY=value\n", encoding="utf-8")
    subprocess.run([sys.executable, "scripts/generate-env.py", "--template", str(template), "--output", str(output)], check=True)
    text = output.read_text(encoding="utf-8")
    assert "ADMIN_PASSWORD=replace" not in text
    if os.name != "nt":
        assert stat.S_IMODE(output.stat().st_mode) & 0o077 == 0
    template.write_text(template.read_text(encoding="utf-8") + "LATER_KEY=yes\n", encoding="utf-8")
    subprocess.run([sys.executable, "scripts/upgrade-config.py", "--template", str(template), "--config", str(output)], check=True)
    assert "LATER_KEY=yes" in output.read_text(encoding="utf-8")
    subprocess.run([sys.executable, "scripts/set-env.py", str(output), "LATER_KEY", "changed"], check=True)
    if os.name != "nt":
        assert stat.S_IMODE(output.stat().st_mode) & 0o077 == 0


def test_maintenance_dry_run_and_cleanup(tmp_path):
    repository = MemoryRepository()
    job = sample_job()
    job.status = JobStatus.FAILED
    repository.save_job(job)
    from core.pipeline import JobStore
    store = JobStore(tmp_path, repository=repository)
    report = cleanup_jobs(store, retention_days=1, dry_run=True)
    assert report["jobs"] == [job.job_id]
    assert job.job_id in store.jobs
    temporary = tmp_path / "stale.tmp"
    temporary.write_text("temporary", encoding="utf-8")
    os.utime(temporary, (time.time() - 3600, time.time() - 3600))
    assert str(temporary) in cleanup_temporary_files(tmp_path, older_than_hours=0, dry_run=False)
    assert not temporary.exists()


def test_cleanup_removes_stale_part_leftovers_only(tmp_path):
    """#538 AC7: ``.part`` files a killed write left behind are removed once stale;
    fresh (active) ones and numbered backup chunks are kept."""
    stale = [tmp_path / "job" / ".video.abcd1234.part.mp4", tmp_path / "job" / ".audio.wav.abcd1234.part"]
    fresh = tmp_path / "job" / ".image.png.efgh5678.part"
    chunk = tmp_path / "backup.vtbackup.part0001"
    for path in (*stale, fresh, chunk):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    for path in (*stale, chunk):
        os.utime(path, (time.time() - 48 * 3600, time.time() - 48 * 3600))
    removed = cleanup_temporary_files(tmp_path, older_than_hours=24, dry_run=False)
    assert sorted(removed) == sorted(str(path) for path in stale)
    assert fresh.exists() and chunk.exists() and not any(path.exists() for path in stale)


def test_api_routes_have_unique_method_path_pairs():
    from collections import Counter

    registrations = Counter(
        (method, route.path)
        for route in app.routes
        for method in getattr(route, "methods", ())
    )
    assert {key: count for key, count in registrations.items() if count > 1} == {}


def test_node_drain_preserves_runtime_control(monkeypatch):
    from core.api.nodes import control_node
    from core.telegram.handlers import store
    from core.models import NodeAction

    worker = {"node_name": "test-node", "status": "READY"}
    store.workers["test-node"] = worker
    monkeypatch.setattr(store, "save_worker", lambda item: None)
    result = control_node("test-node", NodeAction(action="drain", reason="test"))
    assert result["desired_state"] == "DRAINING"
    assert result["status"] == "DRAINING"
    assert result["state_changed_at"]


def test_frontend_session_identity_has_a_single_validator_without_role_fallback():
    """Issue #75 S1: обидва clients мають ділити один валідатор identity.

    `SessionApiService.profile` раніше перетворював будь-яку відповідь із role,
    відмінною від moderator, на admin. Оскільки цей client не підключений до
    компонентів, дефект не ловив жоден UI-тест — контракт перевіряється
    статично, разом із забороною будь-якого role-fallback у clients.
    """
    root = Path("web-v2/src/app")
    validator = (root / "core" / "session-identity.ts").read_text(encoding="utf-8")
    assert "SESSION_ROLES" in validator
    assert "resolveSessionIdentity" in validator
    assert "requireSessionIdentity" in validator

    for client in ("core/api/session.api.ts", "core/api/auth.api.ts"):
        source = (root / client).read_text(encoding="utf-8")
        assert "session-identity" in source, f"{client} does not use the shared identity validator"
        # Жодного «все, що не moderator, — це admin».
        assert not re.search(r"role\s*===\s*['\"]moderator['\"]\s*\?\s*['\"]moderator['\"]\s*:\s*['\"]admin['\"]",
                             source), f"{client} still promotes a non-moderator role to admin"
        assert not re.search(r"role\s*:\s*['\"]admin['\"]\s*(\)|,|\})", source), \
            f"{client} hardcodes an admin role instead of reading the validated one"


def test_temporary_cleanup_skips_a_file_an_atomic_write_renamed_meanwhile(tmp_path, monkeypatch):
    """The .tmp of an atomic write can vanish between the listing and stat(): cleanup must
    skip it, not fail the maintenance request (CI 0.0.4.53: 500 on /api/maintenance/cleanup)."""
    gone = tmp_path / "job.json.tmp"
    old = tmp_path / "left.tmp"
    old.write_text("x", encoding="utf-8")
    os.utime(old, (time.time() - 3600, time.time() - 3600))
    real = Path.rglob
    monkeypatch.setattr(Path, "rglob", lambda self, pattern: iter([gone, *real(self, pattern)]))
    assert cleanup_temporary_files(tmp_path, older_than_hours=0, dry_run=False) == [str(old)]


def test_cleanup_retired_containers_scopes_only_stopped_compose_services(tmp_path):
    from pathlib import Path
    script = Path("scripts/vertep").read_text()
    function = script.split("cleanup_retired_containers(){", 1)[1].split(
        "# A systemd daemon-reload", 1)[0]
    body = r'''
ROOT=/opt/vertep
release_root=/opt/vertep/current
compose=(fake_compose)
fake_compose(){ printf "name: vertep\n"; }
docker(){
  if [[ "$1" == ps ]]; then
    [[ "$*" == *"label=com.docker.compose.project=vertep"* ]]
    [[ "$*" == *"status=exited"* ]]
    [[ "$*" == *"label=com.docker.compose.project.working_dir=/opt/vertep"* ]]
    if [[ "$*" == *"service=dispatcher"* && "$*" != *"working_dir=/opt/vertep/current"* ]]; then
      printf "aabbccddeeff\n"
    fi
  elif [[ "$1" == rm ]]; then
    [[ "$#" == 2 && "$2" == aabbccddeeff ]] || exit 99
    printf "%s\n" "$2" >> "$OUT"
  else
    exit 99
  fi
}
'''
    out = tmp_path / "removed"
    import os
    result = subprocess.run(["bash", "-ec", body + "\ncleanup_retired_containers(){" +
                             function + "\ncleanup_retired_containers"],
                            env={**os.environ, "OUT": str(out)}, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert out.read_text().splitlines() == ["aabbccddeeff"]
