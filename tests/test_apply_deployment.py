import importlib.util
import json
from pathlib import Path

import pytest


def module():
    path = Path(__file__).parents[1] / "scripts" / "apply-deployment.py"
    spec = importlib.util.spec_from_file_location("apply_deployment", path)
    value = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(value)
    return value


def test_failed_request_is_archived_and_cannot_retrigger(tmp_path):
    root = fixture(tmp_path)
    request = root / "config/deployment-request.json"
    payload = json.loads(request.read_text())
    payload["plan_sha256"] = "invalid"
    original = json.dumps(payload).encode()
    request.write_bytes(original)
    commands = []
    deployment = module()
    with pytest.raises(RuntimeError):
        deployment.apply(root, runner=lambda *args, **kwargs: commands.append(args))
    assert not request.exists()
    archived = list((root / "config/deployment-failed").glob("*.json"))
    assert len(archived) == 1
    assert archived[0].read_bytes() == original
    with pytest.raises(FileNotFoundError):
        deployment.apply(root, runner=lambda *args, **kwargs: commands.append(args))
    assert commands == []


def test_health_inventory_includes_completed_migration():
    from types import SimpleNamespace

    def runner(command, **kwargs):
        rows = [{"Service": "core", "State": "running", "Health": "healthy"}]
        if "--all" in command:
            rows.append({"Service": "migrate", "State": "exited", "ExitCode": 0})
        return SimpleNamespace(stdout="\n".join(json.dumps(row) for row in rows))

    module().wait_for_healthy(["docker", "compose"], {"core", "migrate"}, runner)


def test_failed_apply_preserves_a_new_pending_request(tmp_path, monkeypatch):
    root = fixture(tmp_path)
    request = root / "config/deployment-request.json"
    replacement = b'{"request_id":"new-request"}'
    deployment = module()

    def fail_with_replacement(root, runner):
        request.write_bytes(replacement)
        raise RuntimeError("apply failed")

    monkeypatch.setattr(deployment, "_apply", fail_with_replacement)
    with pytest.raises(RuntimeError, match="apply failed"):
        deployment.apply(root)
    assert request.read_bytes() == replacement
    assert not (root / "config/deployment-failed").exists()


def fixture(tmp_path, role="gpu"):
    root = tmp_path / "vertep"
    (root / "config").mkdir(parents=True)
    roles = {
        "core": {"services": ["proxy", "core", "postgres", "ollama"],
                 "capabilities": ["scheduling"], "modules": ["core"]},
        "gpu": {"services": ["worker", "comfyui", "update-agent"],
            "capabilities": ["image_generation", "video_assembly"], "modules": ["worker", "comfyui"]},
        "text": {"services": ["worker", "ollama", "update-agent"],
             "capabilities": ["text_generation", "video_assembly"], "modules": ["worker", "ollama"]},
    }
    (root / "config/node_roles.json").write_text(json.dumps(roles), encoding="utf-8")
    (root / ".env").write_text(
        "VERTEP_VERSION=0.0.0.20\nNODE_ROLE=unassigned\nREGISTRATION_TOKEN=sensitive\n",
        encoding="utf-8")
    plan = module().create_plan(roles, role, "0.0.0.20")
    (root / "config/deployment-request.json").write_text(json.dumps({
        "schema": 1, "role": role, "version": "0.0.0.20", "ai_backend": "ollama",
        "core_url": None if role == "core" else "https://core.example",
        "plan_sha256": plan["sha256"], "ollama_model": "llama3.2",
    }), encoding="utf-8")
    return root


@pytest.mark.parametrize("packaged_inventory", [False, True])
def test_apply_deployment_uses_only_selected_services_and_erases_token(tmp_path, packaged_inventory):
    root = fixture(tmp_path)
    if packaged_inventory:
        catalog = json.loads((root / "config/node_roles.json").read_text(encoding="utf-8"))
        inventory = {"core": catalog["core"]["services"], "worker": ["worker", "update-agent"],
                     "modules": {"image": ["comfyui"], "text": ["ollama"]}}
        (root / "config/deployment-services.json").write_text(json.dumps(inventory), encoding="utf-8")
        request_path = root / "config/deployment-request.json"
        request = json.loads(request_path.read_text(encoding="utf-8"))
        plan = module().create_plan(catalog, "gpu", request["version"], inventory=inventory)
        request["plan_sha256"] = plan["sha256"]
        request_path.write_text(json.dumps(request), encoding="utf-8")
    commands = []
    selected = {"comfyui", "update-agent", "worker"}

    def runner(command, **kwargs):
        commands.append(command)
        if command[:2] == ["docker", "compose"] and "ps" in command and "--all" in command:
            rows = [json.dumps({"Service": s, "State": "running", "Health": "healthy"})
                    for s in selected]
            class Result:
                stdout = "\n".join(rows) + "\n"
            return Result()
        return None

    result = module().apply(root, runner=runner)
    assert result["state"] == "SUCCEEDED"
    assert result["services"] == ["comfyui", "update-agent", "worker"]
    applied = json.loads((root / "config/deployment-plan.json").read_text(encoding="utf-8"))
    if packaged_inventory:
        assert applied["system_components"] == ["worker"]
        assert applied["selected_modules"] == ["image"]
        assert {"role", "additional_roles"}.isdisjoint(applied)
    assert not (root / "config/deployment-request.json").exists()
    environment = (root / ".env").read_text(encoding="utf-8")
    if packaged_inventory:
        assert "NODE_ROLE=" not in environment
        assert "NODE_ADDITIONAL_ROLES=" not in environment
    else:
        assert "NODE_ROLE=gpu" in environment
    assert "CORE_URL=https://core.example" in environment
    assert "REGISTRATION_TOKEN=\n" in environment
    pull = next(c for c in commands if c[:2] == ["docker", "compose"] and "pull" in c)
    assert pull[-3:] == ["comfyui", "update-agent", "worker"]
    assert any("rm" in command and "core" in command for command in commands)
    assert "ps" in commands[-1]  # Confirm stopped services did not survive removal.


def test_apply_deployment_rejects_tampered_plan(tmp_path):
    root = fixture(tmp_path)
    request = json.loads((root / "config/deployment-request.json").read_text())
    request["plan_sha256"] = "0" * 64
    (root / "config/deployment-request.json").write_text(json.dumps(request), encoding="utf-8")
    with pytest.raises(RuntimeError, match="підписаному каталогу"):
        module().apply(root, runner=lambda *args, **kwargs: None)


def test_worker_inventory_exists_before_start_and_health_wait(tmp_path, monkeypatch):
    root = fixture(tmp_path)
    deployment = module()
    published = []
    started = []
    monkeypatch.setattr(deployment, "gpu_runtime_inventory", lambda root: published.append(True))
    def runner(command, **kwargs):
        if "up" in command:
            assert published == [True], "Worker must receive inventory before startup"
            started.append(True)
        if "ps" in command and "--all" in command:
            if started:
                assert published == [True], "Readiness must not wait on inventory published afterwards"
            from types import SimpleNamespace
            return SimpleNamespace(stdout="\n".join(json.dumps({"Service": name, "State": "running", "Health": "healthy"})
                for name in ("worker", "comfyui", "update-agent")))
    assert deployment.apply(root, runner=runner)["state"] == "SUCCEEDED"


def test_text_deployment_provisions_selected_model(tmp_path):
    root = fixture(tmp_path, "text")
    commands = []
    selected = {"ollama", "update-agent", "worker"}

    def runner(command, **kwargs):
        commands.append(command)
        if command[:2] == ["docker", "compose"] and "ps" in command and "--all" in command:
            rows = [json.dumps({"Service": s, "State": "running", "Health": "healthy"})
                    for s in selected]
            class Result:
                stdout = "\n".join(rows) + "\n"
            return Result()
        return None
    module().apply(root, runner=runner)
    assert any(command[-6:] == ["exec", "-T", "ollama", "ollama", "pull", "llama3.2"]
               for command in commands)


def test_core_deployment_provisions_managed_ollama_model(tmp_path):
    root = fixture(tmp_path, "core")
    commands = []
    selected = {"core", "ollama", "postgres", "proxy", "update-agent"}

    def runner(command, **kwargs):
        commands.append(command)
        if "stop" in command:
            selected.difference_update(command[command.index("stop") + 1:])
        if command[:2] == ["docker", "compose"] and "ps" in command and "--all" in command:
            rows = [json.dumps({"Service": s, "State": "running", "Health": "healthy"})
                    for s in selected]
            class Result:
                stdout = "\n".join(rows) + "\n"
            return Result()
        return None
    module().apply(root, runner=runner)
    assert any(command[-6:] == ["exec", "-T", "ollama", "ollama", "pull", "llama3.2"]
               for command in commands)


@pytest.mark.parametrize("vendor", ["nvidia", "none"])
def test_core_deployment_activates_selected_modules_and_discards_old_roles(tmp_path, vendor):
    root = fixture(tmp_path, "core")
    roles = json.loads((root / "config/node_roles.json").read_text())
    inventory = {"core": roles["core"]["services"], "worker": ["worker", "update-agent"],
                 "modules": {"image": ["comfyui"], "text": ["ollama"]},
                 "execution": {"core": roles["core"], "image": roles["gpu"], "text": roles["text"]}}
    (root / "config/deployment-services.json").write_text(json.dumps(inventory))
    env_path = root / ".env"
    env_path.write_text(env_path.read_text() + f"\nNODE_ADDITIONAL_ROLES=publisher\nGPU_VENDOR={vendor}\n")
    plan = module().create_modular_plan(inventory, "core", "0.0.0.20", ["image", "text"])
    request_path = root / "config/deployment-request.json"
    request = {**json.loads(request_path.read_text()), **module().deployment_request_fields(plan)}
    request.pop("role", None)
    request.pop("additional_roles", None)
    request_path.write_text(json.dumps(request), encoding="utf-8")
    commands = []
    selected = {"core", "worker", "comfyui", "postgres", "proxy", "ollama", "update-agent"}

    if vendor == "none":
        selected.discard("comfyui")

    def runner(command, **kwargs):
        commands.append(command)
        if command[:2] == ["docker", "compose"] and "ps" in command and "--all" in command:
            rows = [json.dumps({"Service": s, "State": "running", "Health": "healthy"})
                    for s in selected]
            class Result:
                stdout = "\n".join(rows) + "\n"
            return Result()
        return None
    result = module().apply(root, runner=runner)
    assert result["selected_modules"] == ["image", "text"]
    assert result["previous_selected_modules"] == []
    assert {"role", "additional_roles", "previous_roles"}.isdisjoint(result)
    from core.deployment_state import legacy_status_view
    assert legacy_status_view(result)["additional_roles"] == ["image", "text"]
    assert {"core", "worker", "ollama"} <= set(result["services"])
    assert ("comfyui" in result["services"]) == (vendor == "nvidia")
    environment = (root / ".env").read_text(encoding="utf-8")
    assert "NODE_ROLE=" not in environment
    assert "NODE_ADDITIONAL_ROLES=" not in environment
    assert ("image_generation" in environment) == (vendor == "nvidia")
    assert "text_generation" in environment


@pytest.mark.parametrize("modular", [False, True], ids=["legacy", "modular"])
@pytest.mark.parametrize("wizard_completed", [False, True])
def test_core_worker_is_not_awaited_before_the_wizard_completes(tmp_path, wizard_completed, modular):
    """The CORE host's Worker enrolls only after the First Run Wizard; before that the
    wizard's own deployment must not wait for it (it would time out and roll back)."""
    root = fixture(tmp_path, "core")
    deployment = module()
    roles = json.loads((root / "config/node_roles.json").read_text(encoding="utf-8"))
    if modular:
        inventory = {
            "core": roles["core"]["services"],
            "worker": ["worker", "update-agent"],
            "modules": {"image": ["comfyui"]},
            "execution": {"core": roles["core"], "image": roles["gpu"]},
        }
        (root / "config/deployment-services.json").write_text(json.dumps(inventory), encoding="utf-8")
        plan = deployment.create_modular_plan(inventory, "core", "0.0.0.20", ["image"])
    else:
        plan = deployment.create_plan(roles, "core", "0.0.0.20", ["gpu"])
    request = {
        **deployment.deployment_request_fields(plan),
        "ai_backend": "ollama",
        "ollama_model": "llama3.2",
        "core_url": None,
    }
    (root / "config/deployment-request.json").write_text(json.dumps(request), encoding="utf-8")
    if wizard_completed:
        (root / "config/installation.json").write_text(json.dumps({"completed_at": "2026-12-01"}), encoding="utf-8")

    def runner(command, **kwargs):
        if command[:2] == ["docker", "compose"] and "ps" in command and "--all" in command:
            rows = [json.dumps({"Service": s, "State": "running",
                                "Health": "unhealthy" if s == "worker" else "healthy"})
                    for s in plan["services"] if s != "migrate"]
            class Result:
                stdout = "\n".join(rows) + "\n"
            return Result()
        return None
    if wizard_completed:
        with pytest.raises(RuntimeError, match="worker"):
            deployment.apply(root, runner=runner)
    else:
        assert deployment.apply(root, runner=runner)["state"] == "SUCCEEDED"


def test_apply_deployment_rejects_environment_injection(tmp_path):
    root = fixture(tmp_path)
    request_path = root / "config/deployment-request.json"
    request = json.loads(request_path.read_text())
    request["core_url"] = "https://core.example\nNODE_ROLE=core"
    request_path.write_text(json.dumps(request), encoding="utf-8")
    with pytest.raises(ValueError, match="CORE_URL"):
        module().apply(root, runner=lambda *args, **kwargs: None)


def test_apply_deployment_rejects_unsafe_model_name(tmp_path):
    root = fixture(tmp_path, "text")
    request_path = root / "config/deployment-request.json"
    request = json.loads(request_path.read_text())
    request["ollama_model"] = "model name"
    request_path.write_text(json.dumps(request), encoding="utf-8")
    with pytest.raises(ValueError, match="Ollama"):
        module().apply(root, runner=lambda *args, **kwargs: None)


def test_apply_deployment_rejects_request_for_another_version(tmp_path):
    root = fixture(tmp_path)
    request_path = root / "config/deployment-request.json"
    request = json.loads(request_path.read_text())
    request["version"] = "0.0.0.99"
    request_path.write_text(json.dumps(request), encoding="utf-8")
    with pytest.raises(RuntimeError, match="іншої версії"):
        module().apply(root, runner=lambda *args, **kwargs: None)


def test_wait_for_healthy_fails_on_empty_inventory(tmp_path):
    root = fixture(tmp_path)
    mod = module()
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = ""
            return Result()
        return None
    with pytest.raises(RuntimeError, match="порожній або пошкоджений"):
        mod.wait_for_healthy(["docker", "compose"], {"worker"}, runner=runner)


def test_wait_for_healthy_fails_on_malformed_inventory(tmp_path):
    root = fixture(tmp_path)
    mod = module()
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = "not json\n{broken\n"
            return Result()
        return None
    with pytest.raises(RuntimeError, match="порожній або пошкоджений"):
        mod.wait_for_healthy(["docker", "compose"], {"worker"}, runner=runner)


def test_wait_for_healthy_fails_on_missing_service(tmp_path):
    root = fixture(tmp_path)
    mod = module()
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = '{"Service": "worker", "State": "running", "Health": "healthy"}\n'
            return Result()
        return None
    with pytest.raises(RuntimeError, match="бракує сервісів"):
        mod.wait_for_healthy(["docker", "compose"], {"worker", "comfyui"}, runner=runner)


def test_wait_for_healthy_fails_on_unhealthy_service(tmp_path):
    root = fixture(tmp_path)
    mod = module()
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = '{"Service": "worker", "State": "running", "Health": "unhealthy"}\n'
            return Result()
        return None
    with pytest.raises(RuntimeError, match="не пройшли перевірку стану"):
        mod.wait_for_healthy(["docker", "compose"], {"worker"}, runner=runner)


def test_wait_for_healthy_fails_on_failed_migrate(tmp_path):
    root = fixture(tmp_path)
    mod = module()
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = '{"Service": "migrate", "State": "exited", "ExitCode": 1}\n'
            return Result()
        return None
    with pytest.raises(RuntimeError, match="не пройшли перевірку стану"):
        mod.wait_for_healthy(["docker", "compose"], {"migrate"}, runner=runner)


def test_wait_for_healthy_fails_when_migrate_evidence_is_absent(tmp_path):
    """M6: an absent migrate record is not migration evidence and must not pass."""
    root = fixture(tmp_path)
    mod = module()
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = ('{"Service": "core", "State": "running", "Health": "healthy"}\n'
                          '{"Service": "postgres", "State": "running", "Health": "healthy"}\n')
            return Result()
        return None
    with pytest.raises(RuntimeError, match="Немає підтвердження міграції"):
        mod.wait_for_healthy(["docker", "compose"], {"core", "postgres", "migrate"},
                             runner=runner, timeout_seconds=0)


def test_wait_for_healthy_without_migrate_service_does_not_require_evidence(tmp_path):
    """A role that runs no migrations (GPU/Text/Voice) is not blocked by the gate."""
    root = fixture(tmp_path)
    mod = module()
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = ('{"Service": "worker", "State": "running", "Health": "healthy"}\n'
                          '{"Service": "comfyui", "State": "running", "Health": "healthy"}\n')
            return Result()
        return None
    mod.wait_for_healthy(["docker", "compose"], {"worker", "comfyui"}, runner=runner,
                         timeout_seconds=0)


def test_apply_deployment_rolls_back_env_and_plan_on_failure(tmp_path):
    root = fixture(tmp_path)
    original_env = (root / ".env").read_text(encoding="utf-8")
    mod = module()
    # First create a valid deployment-plan.json
    plan = mod.create_plan(json.loads((root / "config/node_roles.json").read_text()), "gpu", "0.0.0.20")
    (root / "config/deployment-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    original_plan = (root / "config/deployment-plan.json").read_text(encoding="utf-8")

    call_count = {"wait_for_healthy": 0}
    def runner(command, **kwargs):
        if "ps" in command:
            call_count["wait_for_healthy"] += 1
            # Simulate worker unhealthy among selected services
            class Result:
                stdout = ('{"Service": "comfyui", "State": "running", "Health": "healthy"}\n'
                          '{"Service": "update-agent", "State": "running", "Health": "healthy"}\n'
                          '{"Service": "worker", "State": "running", "Health": "unhealthy"}\n')
            return Result()
        return None

    with pytest.raises(RuntimeError, match="перевірку стану|робочому стані"):
        mod.apply(root, runner=runner)

    # Check rollback restored .env and deployment-plan.json
    assert (root / ".env").read_text(encoding="utf-8") == original_env
    assert (root / "config/deployment-plan.json").read_text(encoding="utf-8") == original_plan
    # Check deployment-status.json has FAILED state with error
    status = json.loads((root / "config/deployment-status.json").read_text(encoding="utf-8"))
    assert status["state"] == "FAILED"
    assert "error" in status
    assert "updated_at" in status


def test_apply_deployment_preserves_status_progress_result_on_failure(tmp_path):
    root = fixture(tmp_path)
    mod = module()
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = '{"Service": "worker", "State": "running", "Health": "unhealthy"}\n'
            return Result()
        return None

    with pytest.raises(RuntimeError):
        mod.apply(root, runner=runner)

    status = json.loads((root / "config/deployment-status.json").read_text(encoding="utf-8"))
    assert status["state"] == "FAILED"
    assert "error" in status
    assert "updated_at" in status
    assert status["role"] == "gpu"
    assert "services" in status
    assert "additional_roles" in status
def test_restore_runtime_reports_unverified_health_when_wait_fails(tmp_path):
    """M6: a rollback whose restarted set never becomes healthy must not claim success."""
    mod = module()
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = '{"Service": "ollama", "State": "running", "Health": "unhealthy"}\n'
            return Result()
        return None
    result = mod._restore_runtime(["docker", "compose"], {"ollama"}, {"comfyui"}, runner=runner)
    assert result["restored"] is False
    assert result["health_verified"] is False
    assert result["restarted"] == ["ollama"]
    assert result["removed"] == ["comfyui"]
    assert result["errors"]


def test_restore_runtime_reports_verified_health_on_success(tmp_path):
    """M6: a rollback that re-verifies the previous set healthy is explicitly attested."""
    mod = module()
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = '{"Service": "ollama", "State": "running", "Health": "healthy"}\n'
            return Result()
        return None
    result = mod._restore_runtime(["docker", "compose"], {"ollama"}, {"comfyui"}, runner=runner)
    assert result["restored"] is True
    assert result["health_verified"] is True
    assert result["restarted"] == ["ollama"]
    assert result["removed"] == ["comfyui"]
    assert not result["errors"]


def test_failed_apply_records_explicit_rollback_attestation(tmp_path):
    """M6: deployment-status.json records whether the rollback health was verified."""
    root = fixture(tmp_path)
    mod = module()
    roles = json.loads((root / "config/node_roles.json").read_text())
    previous = mod.create_plan(roles, "text", "0.0.0.20")
    (root / "config/deployment-plan.json").write_text(json.dumps(previous), encoding="utf-8")
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = '{"Service": "worker", "State": "running", "Health": "unhealthy"}\n'
            return Result()
        return None

    with pytest.raises(RuntimeError):
        mod.apply(root, runner=runner)

    status = json.loads((root / "config/deployment-status.json").read_text(encoding="utf-8"))
    assert "rollback" in status
    assert status["rollback"]["health_verified"] is False
    assert status["rollback"]["restarted"] == sorted(previous["services"])
    assert status["rollback"]["removed"] == sorted(
        set(mod.create_plan(roles, "gpu", "0.0.0.20")["services"]) - set(previous["services"]))


def test_wait_for_healthy_rejects_missing_health_evidence(tmp_path):
    """A running container with no health data must not count as healthy."""
    root = fixture(tmp_path)
    mod = module()
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = '{"Service": "worker", "State": "running", "Health": ""}\n'
            return Result()
        return None
    # Missing Health evidence is neither ready nor failed -> only a timeout can
    # resolve it, proving that absent evidence does not shortcut to success.
    with pytest.raises(RuntimeError, match="часу очікування"):
        mod.wait_for_healthy(["docker", "compose"], {"worker"}, runner=runner, timeout_seconds=0)


def test_apply_rolls_back_previous_runtime_set_after_partial_compose(tmp_path):
    """A failed apply re-starts the previous service set and removes superseded services."""
    root = fixture(tmp_path)
    mod = module()
    roles = json.loads((root / "config/node_roles.json").read_text(encoding="utf-8"))
    previous = mod.create_plan(roles, "text", "0.0.0.20")
    (root / "config/deployment-plan.json").write_text(json.dumps(previous), encoding="utf-8")

    recorded = []
    def runner(command, **kwargs):
        recorded.append(command)
        if "ps" in command:
            class Result:
                # If checking rollback services (ollama, update-agent, worker) return healthy
                stdout = ('{"Service": "ollama", "State": "running", "Health": "healthy"}\n'
                          '{"Service": "comfyui", "State": "running", "Health": "healthy"}\n'
                          '{"Service": "update-agent", "State": "running", "Health": "healthy"}\n'
                          + json.dumps({"Service": "worker", "State": "running",
                                        "Health": "healthy" if any("up" in c and "ollama" in c for c in recorded) else "unhealthy"}) + '\n')
            return Result()
        return None

    with pytest.raises(RuntimeError, match="перевірку стану|робочому стані"):
        mod.apply(root, runner=runner)

    # Configuration restored back to the previous ("text") role.
    assert "NODE_ROLE=gpu" not in (root / ".env").read_text(encoding="utf-8")
    restored = json.loads((root / "config/deployment-plan.json").read_text(encoding="utf-8"))
    assert restored["role"] == "text"

    up_commands = [c for c in recorded if c[0] == "docker" and c[1] == "compose" and "up" in c]
    # Rollback re-started the previous set, including a service not in the new gpu role.
    assert any("ollama" in c and "comfyui" not in c for c in up_commands)
    # The service introduced only by the failed gpu apply (comfyui) was torn down.
    assert any("stop" in c and "comfyui" in c for c in recorded)
    assert any("rm" in c and "-f" in c and "comfyui" in c for c in recorded)


def test_restore_runtime_verifies_set_with_no_previous_services(tmp_path):
    """M6: a first-ever deployment rollback must still prove the leftover set is gone."""
    mod = module()
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = ""
            return Result()
        return None
    result = mod._restore_runtime(["docker", "compose"], set(), {"comfyui"}, runner=runner)
    assert result["restored"] is True
    assert result["health_verified"] is True
    assert result["runtime_set_verified"] is True
    assert result["observed_services"] == []
    assert not result["errors"]


def test_restore_runtime_fails_when_superseded_service_survives(tmp_path):
    """M6: a leftover service from the failed apply must block a restored claim."""
    mod = module()
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = '{"Service": "comfyui", "State": "running", "Health": "healthy"}\n'
            return Result()
        return None
    result = mod._restore_runtime(["docker", "compose"], set(), {"comfyui"}, runner=runner)
    assert result["restored"] is False
    assert result["runtime_set_verified"] is False
    assert result["errors"]


def test_restore_runtime_reports_incomplete_restored_set(tmp_path):
    """M6: restored health that does not cover the previous set is not attested."""
    mod = module()
    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = '{"Service": "ollama", "State": "running", "Health": "healthy"}\n'
            return Result()
        return None
    result = mod._restore_runtime(["docker", "compose"], {"ollama", "worker"}, {"comfyui"},
                                  runner=runner)
    assert result["restored"] is False
    assert result["runtime_set_verified"] is False
    assert "worker" in result["missing_services"]


def test_apply_fails_when_observed_runtime_set_differs_from_plan(tmp_path):
    """M6: a partially applied runtime set must not be reported as SUCCEEDED."""
    root = fixture(tmp_path)
    mod = module()
    selected = {"comfyui", "update-agent", "worker"}

    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                # comfyui never appears: the runtime set does not match the plan.
                stdout = "\n".join(
                    json.dumps({"Service": s, "State": "running", "Health": "healthy"})
                    for s in selected - {"comfyui"}) + "\n"
            return Result()
        return None

    with pytest.raises(RuntimeError, match="бракує сервісів"):
        mod.apply(root, runner=runner)
    status = json.loads((root / "config/deployment-status.json").read_text(encoding="utf-8"))
    assert status["state"] == "FAILED"


def test_apply_records_verified_runtime_set_on_success(tmp_path):
    """M6: a successful apply attests the observed runtime set explicitly."""
    root = fixture(tmp_path)
    mod = module()
    selected = {"comfyui", "update-agent", "worker"}

    def runner(command, **kwargs):
        if "ps" in command:
            class Result:
                stdout = "\n".join(
                    json.dumps({"Service": s, "State": "running", "Health": "healthy"})
                    for s in selected) + "\n"
            return Result()
        return None

    result = mod.apply(root, runner=runner)
    assert result["runtime_set_verified"] is True
    assert result["observed_services"] == sorted(selected)
    inventory = json.loads((root / "config/runtime-inventory.json").read_text(encoding="utf-8"))
    assert inventory["runtime_set_verified"] is True
    assert inventory["missing_services"] == []


def test_module_status_is_derived_from_observed_containers(tmp_path):
    """M6: module status must be measured, never a fabricated HEALTHY constant."""
    mod = module()
    containers = [{"service": "worker", "state": "running", "health": "healthy"},
                  {"service": "comfyui", "state": "exited", "health": ""}]
    status = mod._module_status(containers, ["worker", "comfyui", "web_ui"])
    assert status["worker"] == "HEALTHY"
    assert status["comfyui"] == "DEGRADED"
    # A module with no observed container is UNKNOWN, not a fabricated HEALTHY.
    assert status["web_ui"] == "UNKNOWN"
    assert mod._module_status([], ["worker"]) == {"worker": "UNKNOWN"}
    healthy = mod._module_status([{"service": "worker", "state": "running", "health": "healthy"}],
                                 ["worker", "comfyui"])
    assert healthy == {"worker": "HEALTHY", "comfyui": "HEALTHY"}


def test_apply_refreshes_inventory_after_rollback(tmp_path):
    """M6: after a rollback the inventory must describe the restored runtime."""
    root = fixture(tmp_path)
    mod = module()
    roles = json.loads((root / "config/node_roles.json").read_text(encoding="utf-8"))
    previous = mod.create_plan(roles, "text", "0.0.0.20")
    (root / "config/deployment-plan.json").write_text(json.dumps(previous), encoding="utf-8")
    restored_services = set(previous["services"])

    def runner(command, **kwargs):
        if "ps" in command:
            rows = [json.dumps({"Service": s, "State": "running", "Health": "healthy"})
                    for s in sorted(restored_services)]
            class Result:
                stdout = "\n".join(rows) + "\n"
            return Result()
        return None

    with pytest.raises(RuntimeError):
        mod.apply(root, runner=runner)

    inventory = json.loads((root / "config/runtime-inventory.json").read_text(encoding="utf-8"))
    assert inventory.get("after_rollback") is True
    assert set(inventory["services"]) == restored_services
    status = json.loads((root / "config/deployment-status.json").read_text(encoding="utf-8"))
    assert status["rollback"]["runtime_set_verified"] is True
    assert status["rollback"]["inventory_refreshed"] is True


def test_apply_rescues_legacy_roots_before_recreate(tmp_path, monkeypatch):
    """i.0.0.1.34: roots are copied out of the old container before `up`."""
    from types import SimpleNamespace

    root = fixture(tmp_path, "core")
    characters = tmp_path / "persist" / "characters"
    monkeypatch.setenv("CHARACTERS_ROOT", str(characters))
    monkeypatch.setenv("BRANDS_ROOT", str(tmp_path / "persist" / "brands"))
    monkeypatch.setenv("WORKFLOWS_ROOT", str(tmp_path / "persist" / "workflows"))
    selected = {"proxy", "core", "postgres", "ollama"}
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if command[:2] == ["docker", "compose"] and "ps" in command and "--all" in command:
            rows = [json.dumps({"Service": s, "ID": f"old-{s}", "State": "running",
                                "Health": "healthy"}) for s in sorted(selected)]
            return SimpleNamespace(stdout="\n".join(rows) + "\n", returncode=0, stderr="")
        if command[:2] == ["docker", "exec"]:
            exists = command[-1] == "/app/characters"
            return SimpleNamespace(returncode=0 if exists else 1, stdout="", stderr="")
        if command[:2] == ["docker", "cp"]:
            destination = Path(command[3])
            destination.mkdir(parents=True, exist_ok=True)
            if command[2] == "old-core:/app/characters":
                (destination / "mage.json").write_text("legacy", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    result = module().apply(root, runner=runner)
    assert result["state"] == "SUCCEEDED"
    # The rescued record is merged into the persistent root.
    assert (characters / "mage.json").read_text(encoding="utf-8") == "legacy"
    cp_index = next(i for i, c in enumerate(calls) if c[:2] == ["docker", "cp"])
    up_index = next(i for i, c in enumerate(calls)
                    if c[:2] == ["docker", "compose"] and "up" in c)
    assert cp_index < up_index, "legacy roots must be rescued before recreate"


def test_apply_aborts_before_recreate_when_rescue_fails(tmp_path, monkeypatch):
    """i.0.0.1.34: a failed rescue must not destroy the only copy."""
    from types import SimpleNamespace

    root = fixture(tmp_path, "core")
    monkeypatch.setenv("CHARACTERS_ROOT", str(tmp_path / "persist" / "characters"))
    selected = {"proxy", "core", "postgres", "ollama"}
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if command[:2] == ["docker", "compose"] and "ps" in command and "--all" in command:
            rows = [json.dumps({"Service": s, "ID": f"old-{s}", "State": "running"})
                    for s in sorted(selected)]
            return SimpleNamespace(stdout="\n".join(rows) + "\n", returncode=0, stderr="")
        if command[:2] == ["docker", "exec"]:
            return SimpleNamespace(returncode=0 if command[-1] == "/app/characters" else 1,
                                   stdout="", stderr="")
        if command[:2] == ["docker", "cp"]:
            return SimpleNamespace(returncode=1, stdout="", stderr="copy failed")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with pytest.raises(RuntimeError, match="Врятувати|врятувати"):
        module().apply(root, runner=runner)
    # No container was recreated or removed on a failed rescue.
    destructive = [c for c in calls if c[:2] == ["docker", "compose"]
                   and any(verb in c for verb in ("up", "rm", "stop"))]
    assert destructive == []
    # Config is rolled back to the previous values instead of left half-applied.
    assert "NODE_ROLE=unassigned" in (root / ".env").read_text(encoding="utf-8")


def test_every_role_service_has_a_healthcheck_the_deployment_can_wait_for():
    """wait_for_healthy needs "healthy" from every selected service: a role service
    without a healthcheck (node-exporter, 0.0.4.49 stand) never became ready and every
    deployment with it rolled back after the timeout, taking the Worker with it."""
    import yaml
    from core.deployment_plan import deployment_services, execution_profiles
    root = Path(__file__).resolve().parents[1]
    roles = execution_profiles(deployment_services(root / "config/deployment-services.json"))
    services = yaml.safe_load((root / "deploy/docker-compose.yml").read_text(encoding="utf-8"))["services"]
    wanted = {service for role in roles.values() if isinstance(role, dict) for service in role.get("services", [])}
    without = sorted(name for name in wanted - {"migrate"}  # a one-shot job, judged by its exit code
                     if not services[name].get("healthcheck"))
    assert without == []


def test_wait_for_healthy_timeout_names_the_services_that_are_not_ready(monkeypatch):
    mod = module()
    rows = [{"Service": "core", "State": "running", "Health": "healthy"},
            {"Service": "node-exporter", "State": "running", "Health": ""}]
    monkeypatch.setattr(mod, "compose_rows", lambda *args, **kwargs: rows)
    with pytest.raises(RuntimeError, match="часу очікування: node-exporter$"):
        mod.wait_for_healthy(["docker", "compose"], {"core", "node-exporter"}, timeout_seconds=0)


def test_pull_images_uses_missing_policy_and_retries_transient_error(monkeypatch):
    import subprocess

    mod = module()
    calls = []
    sleeps = []
    monkeypatch.setattr(mod.time, "sleep", lambda seconds: sleeps.append(seconds))

    def runner(command, **kwargs):
        calls.append(command)
        if len(calls) < 2:
            raise subprocess.CalledProcessError(1, command)

    mod._pull_images(["docker", "compose"], {"ollama", "tts"}, runner=runner, attempts=3, retry_delay=2.0)
    assert len(calls) == 2
    assert calls[0] == ["docker", "compose", "pull", "--policy", "missing", "ollama", "tts"]
    assert sleeps == [2.0]


def test_apply_migrates_rescued_roots_into_host_storage_without_env(tmp_path, monkeypatch):
    """On the host systemd unit STORAGE_ROOT is unset and /data is read-only;
    rescued roots must land in the shared tree (#573) rather than failing on /data."""
    from types import SimpleNamespace

    root = fixture(tmp_path, "core")
    for var in ("STORAGE_ROOT", "JOB_ROOT", "CHARACTERS_ROOT", "BRANDS_ROOT", "WORKFLOWS_ROOT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("VERTEP_SHARE_ROOT", str(tmp_path / "share"))
    selected = {"proxy", "core", "postgres", "ollama"}

    def runner(command, **kwargs):
        if command[:2] == ["docker", "compose"] and "ps" in command and "--all" in command:
            rows = [json.dumps({"Service": s, "ID": f"old-{s}", "State": "running",
                                "Health": "healthy"}) for s in sorted(selected)]
            return SimpleNamespace(stdout="\n".join(rows) + "\n", returncode=0, stderr="")
        if command[:2] == ["docker", "exec"]:
            return SimpleNamespace(returncode=0 if command[-1] == "/app/characters" else 1,
                                   stdout="", stderr="")
        if command[:2] == ["docker", "cp"]:
            destination = Path(command[3])
            destination.mkdir(parents=True, exist_ok=True)
            if command[2] == "old-core:/app/characters":
                (destination / "hero.json").write_text("rescued", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    result = module().apply(root, runner=runner)
    assert result["state"] == "SUCCEEDED"
    assert (tmp_path / "share" / "assets" / "characters" / "hero.json").read_text(encoding="utf-8") == "rescued"
    assert "STORAGE_ROOT" not in __import__("os").environ
    assert "CHARACTERS_ROOT" not in __import__("os").environ


def test_universal_worker_deploys_with_enrolled_identity(tmp_path):
    from types import SimpleNamespace

    deployment = module()
    root = fixture(tmp_path)
    config = root / "config"
    catalog = json.loads((config / "node_roles.json").read_text())
    inventory = {"core": catalog["core"]["services"], "worker": ["worker", "update-agent"], "modules": {}}
    (config / "deployment-services.json").write_text(json.dumps(inventory))
    (config / "node-credentials.json").write_text(json.dumps({
        "role": "worker", "worker_id": "node-01", "jwt": "test-token",
    }))
    request = config / "deployment-request.json"
    payload = json.loads(request.read_text())
    plan = deployment.create_plan(catalog, "worker", payload["version"], inventory=inventory)
    request.write_text(json.dumps({**deployment.deployment_request_fields(plan),
                                   "core_url": payload["core_url"], "ai_backend": "skip"}))

    def runner(command, **_kwargs):
        if "ps" in command:
            return SimpleNamespace(stdout="\n".join(
                json.dumps({"Service": service, "State": "running", "Health": "healthy"})
                for service in inventory["worker"]))
        return SimpleNamespace(stdout="")

    (config / "node_roles.json").rename(config / "legacy-catalog.json")
    deployment.apply(root, runner)
    env = (root / ".env").read_text()
    assert "NODE_ROLE=" not in env
    assert "NODE_ADDITIONAL_ROLES=" not in env
    assert "NODE_NAME=node-01\n" in env
    assert "CORE_CA_PATH=/data/config/core-onboarding.crt\n" in env
    assert "NODE_CAPABILITIES=\n" in env
    assert "test-token" not in env
    assert json.loads((config / "deployment-plan.json").read_text()) == plan


def test_modular_request_rejects_mixed_selection_and_preserves_applied_plan(tmp_path):
    root = fixture(tmp_path)
    config = root / "config"
    catalog = json.loads((config / "node_roles.json").read_text())
    inventory = {"core": catalog["core"]["services"], "worker": ["worker", "update-agent"],
                 "modules": {"image": ["comfyui"]}}
    (config / "deployment-services.json").write_text(json.dumps(inventory))
    deployment = module()
    plan = deployment.create_plan(catalog, "core", "0.0.0.20", inventory=inventory)
    original_plan = json.dumps(plan)
    (config / "deployment-plan.json").write_text(original_plan)
    request_path = config / "deployment-request.json"
    request_path.write_text(json.dumps({**deployment.deployment_request_fields(plan), "role": "gpu"}))
    calls = []

    with pytest.raises(ValueError, match="системних компонентів"):
        deployment.apply(root, lambda *args, **kwargs: calls.append(args))
    assert calls == []
    assert (config / "deployment-plan.json").read_text() == original_plan
    assert json.loads((config / "deployment-status.json").read_text())["state"] == "FAILED"
