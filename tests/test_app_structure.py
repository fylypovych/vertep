"""Guard-rail tests for the core/app.py structural refactoring (Issue #110).

These tests enforce the architectural boundaries the refactoring establishes:
no circular imports from ``core.api.*`` back into ``core.app``, and a bounded
file size for the composition root. They fail loudly when a new violation is
introduced.
"""
from __future__ import annotations

import re
import ast
import json
from pathlib import Path

CORE = Path(__file__).resolve().parent.parent / "core"


def test_composition_root_has_no_endpoint_or_business_definitions():
    source = (CORE / "app.py").read_text(encoding="utf-8")
    assert len(source.splitlines()) <= 300
    tree = ast.parse(source)
    assert not any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                   for node in tree.body)
    assignments = [node for node in tree.body if isinstance(node, (ast.Assign, ast.AnnAssign))]
    assert len(assignments) == 1
    assignment = assignments[0]
    assert isinstance(assignment, ast.Assign)
    assert [target.id for target in assignment.targets] == ["app"]
    assert isinstance(assignment.value, ast.Call)
    assert isinstance(assignment.value.func, ast.Name) and assignment.value.func.id == "FastAPI"


def test_all_method_path_contracts_match_the_before_extraction_snapshot():
    from core.app import app
    before = json.loads((Path(__file__).parent / "fixtures/api-routes-before-366.json").read_text())
    after = sorted([method, route.path] for route in app.routes
                   for method in (getattr(route, "methods", None) or ["MOUNT"]))
    # #368 intentionally adds execution routes. Keep the #366 snapshot intact
    # and assert the exact union so removals and accidental additions still fail.
    execution = [
        ["POST", "/api/tasks/claim/workflow"],
        ["POST", "/api/tasks/renew/workflow"],
        ["POST", "/api/tasks/result/workflow"],
        ["GET", "/api/workflow-execution/templates"],
        ["GET", "/api/workflow-execution/{job_id}"],
        ["POST", "/api/workflow-execution/{job_id}/action"],
        ["GET", "/lab-lease/v1/status"],
        ["POST", "/lab-lease/v1/lease/request"],
        ["POST", "/lab-lease/v1/lease/heartbeat"],
        ["POST", "/lab-lease/v1/lease/release"],
        ["POST", "/lab-lease/v1/inference/api/{operation}"],
        ["GET", "/api/public/videos/{job_id}/{version}/{expires}/{signature}.mp4"],
        ["GET", "/api/system/backups/{snapshot_id}/download"],
        # #673: brand picture, book information, a single photo post and the workflow editor.
        ["DELETE", "/api/brands/{brand_id}/logo"],
        ["PUT", "/api/brands/{brand_id}/logo"],
        ["GET", "/api/files/book"],
        ["POST", "/api/publisher/photo-posts"],
        ["POST", "/api/publisher/photo-posts/{draft_id}/photo"],
        ["GET", "/api/workflows-library/steps"],
        ["POST", "/api/system/backups/encryption-key"],  # owner decision 20.11.2026: audited key export.
        ["GET", "/api/settings/dispatch"],
        ["PUT", "/api/settings/dispatch"],
        ["GET", "/api/settings/publishing"],
        ["PUT", "/api/settings/publishing"],
        ["GET", "/api/tasks/publisher-readiness"],
        ["GET", "/api/tasks/{task_id}/secrets"],
        ["PUT", "/api/tasks/{task_id}/secrets"],
        ["GET", "/api/health/control"],  # Management remains reachable without a ready GPU.
        ["POST", "/api/setup/selection"],  # #445 stages the wizard's selected services.
        ["GET", "/api/setup/module-progress"],
        ["GET", "/api/production/task-board"],  # #616: read-only Production board.
        ["GET", "/api/monitoring/grafana-link"],
        ["GET", "/api/session/profile/avatar"],
        ["PUT", "/api/session/profile/avatar"],
        ["GET", "/api/real-tests/scenarios/{rt_id}/lab-confirmation"],
        ["GET", "/api/setup/models/catalog"],  # #573 Ollama model choice and pull in the wizard.
        ["GET", "/api/setup/models/installed"],
        ["GET", "/api/setup/operations/{operation_id}"],
        ["POST", "/api/setup/models/pull"],
        ["POST", "/api/setup/models/pull/{operation_id}/cancel"],
        ["GET", "/api/workflows-library"],  # #674: templates of the installed ComfyUI.
        ["GET", "/api/workflows-library/{name}"],
        ["GET", "/api/workflows-library/{name}/thumbnail"],
        ["GET", "/api/workflows-library/{name}/download"],
        ["POST", "/api/workflows-library/{name}/download"],
        ["POST", "/api/workflows-library/{name}/cancel-download"],
        ["POST", "/api/workflows-library/{name}/save"],
        ["POST", "/api/workflows-library/copy/{kind}/{name}"],
        ["POST", "/api/workflows-library/probe/{kind}/{name}"],
        ["GET", "/api/workflows-library/probe/{task_id}/status"],
        ["GET", "/api/settings/share"],  # #573 /vertep_share SMB settings.
        ["GET", "/api/files"],  # #651: file manager over /vertep_share, role and brand checked per path.
        ["GET", "/api/files/download"],
        ["POST", "/api/files/upload"],
        ["POST", "/api/files/mkdir"],
        ["POST", "/api/files/delete"],
        ["POST", "/api/files/rename"],
        ["GET", "/api/modules/self/characters/{character_id}/usage"],  # 0.0.6.41: Characters token, owner brand only.
        ["GET", "/api/modules/self/character-files/{character}/{kind}/{filename}"],  # #651 A1: Characters token only.
        ["POST", "/api/modules/self/character-files/{character}/{kind}/{filename}"],
        ["DELETE", "/api/modules/self/character-files/{character}/{kind}/{filename}"],
        ["PUT", "/api/modules/self/character-files/{character}/{kind}/{filename}"],
        ["PATCH", "/api/modules/self/character-files/{character}/{kind}/{filename}"],
        ["PUT", "/api/settings/share"],
        ["GET", "/api/settings/request-limit"],  # 0.0.5.49: request size limit (Settings → Загальне).
        ["PUT", "/api/settings/request-limit"],
        ["GET", "/api/system/models/catalog"],  # #454 Ollama tags available for download.
        ["GET", "/api/system/models/comfyui-checkpoint"],
        ["POST", "/api/system/models/comfyui-checkpoint"],
        ["POST", "/api/system/models/comfyui-checkpoint/select"],
        ["POST", "/api/system/models/active"],  # Ollama model used by text tasks.  # active checkpoint from /vertep_share/models.
        ["GET", "/api/nodes/module-registry"],  # #492 node/module/instance registry.
        ["GET", "/api/modules/navigation"],  # owner 23.11.2026: menu entries of READY modules.
        ["POST", "/api/nodes/{node_id}/token"],  # #442 D12: a node renews its 24 h JWT with its secret.
        ["GET", "/api/nodes/module-catalog"],  # #496 modules x nodes catalog.
        ["PUT", "/api/nodes/{node_id}/capabilities"],  # #567 admin capability control.
        ["PUT", "/api/nodes/module-registry/placement/{module_id}"],
        ["PUT", "/api/nodes/module-registry/profile/{node_id}"],
        ["PUT", "/api/nodes/module-registry/approval/{module_id}"],  # #493 permissions, secrets, audit, gateway.
        ["PUT", "/api/nodes/module-registry/secrets/{module_id}"],
        ["GET", "/api/nodes/module-registry/audit"],
        ["POST", "/api/modules/token"],
        ["GET", "/api/modules/self/secrets"],
        ["GET", "/api/modules/ui-extensions"],
        ["GET", "/api/modules/ui/{module_id}/{version}/{path:path}"],
        *[[method, "/api/modules/{namespace}/v{major}/{path:path}"] for method in ("GET", "POST", "PUT", "PATCH", "DELETE")],
        ["GET", "/api/modules/self/database"],  # #494 lifecycle, data and archives.
        ["POST", "/api/modules/self/character-engine/text-tasks"],  # #539: transient Text.
        ["GET", "/api/modules/self/character-engine/text-tasks/{job}"],
        ["POST", "/api/modules/self/character-engine/characters/{brand_id}/{character_id}/memory"],
        ["GET", "/api/modules/self/character-engine/characters/{brand_id}/{character_id}/profile"],  # #539.
        ["GET", "/api/modules/self/character-engine/ce1/authorize"],  # #639: scoped CE1 management, never private access.
        ["GET", "/api/nodes/module-registry/lifecycle"],
        ["POST", "/api/nodes/module-registry/lifecycle/{action}"],
        ["GET", "/api/nodes/module-registry/archives"],
        ["GET", "/api/nodes/module-registry/archives/{name}"],
        ["POST", "/api/nodes/module-registry/archives/{name}/restore"],
        ["POST", "/api/modules/self/tasks"],  # #495 shared capability for modules, node assignments.
        ["GET", "/api/modules/self/tasks/{task_id}"],
        ["POST", "/api/modules/node-assignments"],
        ["GET", "/api/shared-content"],  # #500 Brands «Спільний контент».
        ["POST", "/api/jobs/{job_id}/shared-approval"],
        ["POST", "/api/jobs/{job_id}/shared-approval/revoke"],
        ["POST", "/api/jobs/{job_id}/shared-publications"],
        ["POST", "/api/brands/migrate-to-module"],
        ["GET", "/api/lab/login"],  # #491 L3 shared administrator identity for the LAB panel.
        ["GET", "/api/lab/panel"],
        ["GET", "/api/lab/frame"],  # #491 L2: the LAB panel framed inside Vertep.
        ["POST", "/api/lab/connection-token"],  # #491 the LAB connects itself with a one-time token.
        ["POST", "/api/lab/connect"],
        ["GET", "/api/lab/connection"],
        ["DELETE", "/api/lab/connection"],
        ["POST", "/api/jobs/{job_id}/lip-sync"],  # #544/#548/#551 supplemental media operations on a Job.
        ["POST", "/api/jobs/{job_id}/lora-training"],
        ["POST", "/api/jobs/{job_id}/transcriptions"],
        ["GET", "/api/settings/lab-panel"],  # #491 L2: the LAB panel address set in Settings.
        ["GET", "/api/system/backups/available"],  # «Бекапи» only while the backup service answers.
        ["PUT", "/api/settings/lab-panel"],
        ["GET", "/lab-lease/v1/identity-key"],
        ["GET", "/api/jobs/{job_id}/videos/{version}"],
        ["GET", "/api/modules/self/storyboards"],  # #501 the Storyboard module reads job storyboards.
        ["GET", "/api/modules/self/storyboards/{job_id}"],
        ["POST", "/api/jobs/from-scenario"],  # #508 Scenario Library: create independent Job from scenario version.
        ["POST", "/api/modules/self/storyboards/jobs"],  # #508 Storyboard module creates Job via CORE.
        ["GET", "/api/channels/{channel_id}/credentials"],  # #502 one credential set per channel.
        ["PUT", "/api/channels/{channel_id}/credentials"],
        ["GET", "/api/modules/self/publications"],  # #502 Publishing module: read and act for a verified user.
        ["POST", "/api/modules/self/publications/{job_id}/publish"],  # #500 review of the exact version/hash.  # owner decision 19.11.2026: brands move into the module.
        ["POST", "/api/modules/self/observability/archived"],
        ["GET", "/api/modules/self/observability"],  # #503 the Monitoring module ingests CORE collectors.
        ["POST", "/api/nodes/module-registry/sources/{action}"],  # #511 Registry/GitHub sources, pinned updates.
        ["POST", "/api/nodes/module-registry/advisories/enforce"],  # #511 protective block on a confirmed threat.
        ["POST", "/api/nodes/module-registry/updates/plan"],  # #512 Update Manager plans and approvals.
        ["GET", "/api/nodes/module-registry/updates"],
        ["POST", "/api/nodes/module-registry/updates/{plan_id}/{action}"],
        ["GET", "/api/nodes/module-registry/rollback-points/{module_id}"],  # #513 rollback points.
        ["GET", "/api/nodes/module-registry/updates/recommendations"],  # #515 Updates panel.
        ["GET", "/api/settings/users"],  # owner decision 19.11.2026: moderators and their brands.
        ["POST", "/api/settings/users"],
        ["PUT", "/api/settings/users/{username}"],
        ["DELETE", "/api/settings/users/{username}"],
    ]
    character_operations = [
        ["POST", "/api/characters/{character_id}/activate"],
        ["POST", "/api/characters/{character_id}/deactivate"],
        ["GET", "/api/characters/{character_id}/can-generate"],
        ["POST", "/api/characters/{character_id}/knowledge"],
        ["GET", "/api/characters/{character_id}/knowledge/sources"],
        ["POST", "/api/characters/{character_id}/knowledge/upload"],  # #506 K2 file upload + Worker extraction.
        ["POST", "/api/characters/{character_id}/knowledge/upload-pdf"],  # PDF -> Markdown source.
        ["GET", "/api/characters/{character_id}/knowledge/conversions"],
        ["GET", "/api/production/virtual-studio"],  # #635 read-only Virtual Studio projection.
        ["GET", "/api/publisher/photo-posts"],  # #636 photo post import and scheduling.
        ["POST", "/api/publisher/photo-posts/import/preview"],
        ["POST", "/api/publisher/photo-posts/import/commit"],
        ["GET", "/api/publisher/photo-posts/{draft_id}/photo"],
        ["POST", "/api/publisher/photo-posts/approve"],
        ["POST", "/api/publisher/photo-posts/schedule"],
        ["POST", "/api/publisher/photo-posts/{draft_id}/cancel"],
        ["POST", "/api/publisher/photo-posts/{draft_id}/retry"],
        ["POST", "/api/tasks/claim/photo-post"],
        ["POST", "/api/tasks/result/photo-post"],
        ["GET", "/api/public/photo-post-media/{brand_id}/{draft_id}/{channel_id}/{attempt}/{expires_at}/{signature}.jpg"],
        ["HEAD", "/api/public/photo-post-media/{brand_id}/{draft_id}/{channel_id}/{attempt}/{expires_at}/{signature}.jpg"],
        ["GET", "/api/system/modules"],
        ["POST", "/api/system/modules"],
    ]
    # #561: CORE no longer reports to GitHub; the LAB writes the real-test reports.
    removed = [["POST", "/api/real-tests/runs/{test_run_id}/retry-report"],
               # Deployment roles retired: the same admin surface now selects modules.
               ["GET", "/api/system/roles"], ["POST", "/api/system/roles"]]
    assert all(route in before for route in removed)
    assert after == sorted([route for route in before if route not in removed] + execution + character_operations)


def test_api_and_telegram_cannot_resolve_the_composition_root_at_runtime():
    for directory in (CORE / "api", CORE / "telegram"):
        for path in directory.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    assert all(alias.name != "core.app" for alias in node.names), path
                if isinstance(node, ast.ImportFrom):
                    assert node.module != "core.app", path
                    assert not (node.module == "core" and any(alias.name == "app" for alias in node.names)), path
                if isinstance(node, ast.Constant):
                    assert node.value != "core.app", path
                if isinstance(node, ast.Attribute):
                    assert not (isinstance(node.value, ast.Name) and node.value.id == "sys"
                                and node.attr == "modules"), path


def test_core_api_modules_do_not_import_core_app():
    """No module under core/api/ may import core.app (Issue #110 Phase B).

    ``core.app`` is the composition root: it imports every router. If a router
    imported ``core.app`` back at module level, the import graph would be
    cyclic and the routers could not be tested in isolation.
    """
    import_pattern = re.compile(
        r"^\s*(?:from\s+core(?:\.app)?|import\s+core(?:\.app)?)\b.*", re.MULTILINE)
    offenders = []
    for path in sorted((CORE / "api").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for match in import_pattern.finditer(text):
            line = match.group(0)
            # Only flag real imports of core.app, not mentions in docstrings
            # or comments.
            stripped = line.lstrip()
            if stripped.startswith(("#", '"""', "'''")):
                continue
            if "core.app" in line or "core import app" in line:
                offenders.append(f"{path.name}: {line.strip()}")
    assert not offenders, (
        "core/api/* must not import core.app (Issue #110 Phase B):\n"
        + "\n".join(offenders))


def test_core_telegram_modules_do_not_import_core_app():
    """No module under core/telegram/ may import core.app (Issue #110 Phase D)."""
    telegram_dir = CORE / "telegram"
    if not telegram_dir.is_dir():
        return  # Phase D not yet applied; nothing to check yet
    import_pattern = re.compile(
        r"^\s*(?:from\s+core(?:\.app)?|import\s+core(?:\.app)?)\b.*", re.MULTILINE)
    offenders = []
    for path in sorted(telegram_dir.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for match in import_pattern.finditer(text):
            line = match.group(0)
            stripped = line.lstrip()
            if stripped.startswith(("#", '"""', "'''")):
                continue
            if "core.app" in line or "core import app" in line:
                offenders.append(f"{path.relative_to(CORE)}: {line.strip()}")
    assert not offenders, (
        "core/telegram/* must not import core.app (Issue #110 Phase D):\n"
        + "\n".join(offenders))


def test_system_router_registered_in_app():
    """core/api/system.py must exist and be wired into core.app (Issue #110 Phase C).

    The file was re-added as a real System API implementation (update, recovery,
    roles, rolling update, restart, node status) and must be include_router'd in
    core/app.py so the /api/system/* endpoints are served.
    """
    assert (CORE / "api" / "system.py").exists(), (
        "core/api/system.py must exist (real System API, Issue #110 Phase C)")
    text = (CORE / "app.py").read_text(encoding="utf-8")
    assert "from .api.system import router as system_router" in text, (
        "core/app.py must import system_router")
    assert "app.include_router(system_router)" in text, (
        "core/app.py must register system_router")


def test_video_regeneration_functions_live_in_pipeline():
    """The shared video-regeneration path lives in core.pipeline (Phase B).

    ``core/api/jobs.py`` and the Telegram handlers both need
    ``_finalize_video_regenerate``.  It must be importable from
    ``core.pipeline`` without going through ``core.app``.
    """
    from core.pipeline import (_finalize_video_regenerate,
                               _collect_reassembly_inputs,
                               _notify_video_regeneration)
    assert callable(_finalize_video_regenerate)
    assert callable(_collect_reassembly_inputs)
    assert callable(_notify_video_regeneration)
