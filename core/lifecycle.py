from __future__ import annotations

from contextlib import asynccontextmanager, suppress
from core import restart_hold
from core.api.job_helpers import _job_is_due
from core.api.job_helpers import _prepare_and_dispatch
from core.models import JobStatus
from core.node_registry import write_node_crl
from core.state import executor
from core.state import logger
from core.state import store
from core.state import task_queue
from core.system_state import dispatch_allowed
from pathlib import Path
import asyncio
import logging
import os
from core.runtime import _watchdog
from core.telegram.handlers import (_start_telegram_polling, _stop_telegram_polling, _recover_stale_update_operations, _reconcile_restart_operations)

async def _supervise_watchdog() -> None:
    while True:
        try:
            await _watchdog()
        except Exception:
            logger.exception("Watchdog stopped unexpectedly; restarting")
        else:
            logger.error("Watchdog exited unexpectedly; restarting")
        await asyncio.sleep(1)


async def _refresh_node_crl() -> None:
    while True:
        await asyncio.sleep(3600)
        try:
            await asyncio.to_thread(write_node_crl)
        except Exception:
            logger.exception("Could not refresh the node certificate revocation list")


def _hold_recovered_queue() -> None:
    """Owner decision 30.12.2026: work left from before the restart waits; new work does not."""
    from core.workflow.runtime import workflow_runtime
    ids = {task["task_id"] for task in task_queue.ready_tasks() + task_queue.inflight_tasks()}
    ids |= {job.job_id for job in store.jobs.values() if job.status not in restart_hold.WAITING_FOR_PERSON}
    try:
        workflow = workflow_runtime()
        if workflow is not None:
            ids |= {job_id for job_id, job in workflow.engine._jobs.items()
                    if job["status"] == "IN_PROGRESS" or job.get("resume_after_recovery")}
    except Exception:  # noqa: BLE001 - never block startup
        logger.exception("Workflow queue was not held after restart")
    restart_hold.begin(ids)
    if ids:
        logger.info("Queue recovered after restart starts in %d s", restart_hold.HOLD_SECONDS)


def _redispatch_after_restart() -> None:
    for recovered_job in list(store.jobs.values()):
        if (recovered_job.status in {JobStatus.NEW, JobStatus.WAITING_FOR_SYSTEM}
                and dispatch_allowed() and _job_is_due(recovered_job)):
            if recovered_job.status == JobStatus.WAITING_FOR_SYSTEM:
                store.update(recovered_job, JobStatus.NEW, "SYSTEM RETURNED TO NORMAL")
            executor.submit(_prepare_and_dispatch, recovered_job)
        elif (recovered_job.status == JobStatus.SCRIPT_QUEUED and not recovered_job.script_task_id
              and dispatch_allowed()):
            # CORE stopped between queueing the script task and saving its id: that
            # task is discarded at startup, so the script is queued again.
            executor.submit(_prepare_and_dispatch, recovered_job)


async def _maintain_checkpoint_uploads() -> None:
    from .comfyui_checkpoint import cleanup_configured_uploads

    while True:
        try:
            await asyncio.to_thread(cleanup_configured_uploads)
        except OSError:
            logging.getLogger(__name__).exception("Checkpoint upload cleanup failed")
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(_app):
    # i.0.0.4.12: a failure keeps the file and stays visible; the store is not replaced.
    try:
        from .first_run import migrate_secret_file_to_database
        if migrate_secret_file_to_database():
            logging.getLogger(__name__).info("Secret store moved to PostgreSQL; the file was removed")
    except Exception:
        logging.getLogger(__name__).exception("Secret store migration failed; the file was kept")
    # Issue 32: migrate ephemeral characters/brands/workflows to persistent storage on startup.
    try:
        from .persistent_data import ensure_persistent_user_data, workflows_persistent_root
        res = ensure_persistent_user_data()
        os.environ.setdefault("WORKFLOWS_ROOT", str(workflows_persistent_root()))
        # Re-point the already-imported registry if it was created with the old fallback.
        try:
            from .state import workflow_registry as _wr
            env_wf = os.getenv("WORKFLOWS_ROOT")
            if env_wf and str(_wr.root) != env_wf:
                _wr.root = Path(env_wf)
        except Exception:
            pass
        try:
            from .state import logger as _lg
            _lg.info("Persistent user-data ensured at startup: %s", res)
        except Exception:
            pass
    except Exception as _e:
        try:
            from .state import logger as _lg2
            _lg2.warning("Persistent user-data ensure failed: %s", _e)
        except Exception:
            pass
    # #643: refresh persisted SMB views at startup so legacy duplicate folder
    # claims are excluded without requiring a password change or a new login.
    try:
        from .share_settings import refresh_views
        refresh_views()
    except Exception:  # noqa: BLE001 - network folders never block startup
        logging.getLogger(__name__).exception("SMB views were not refreshed")
    mtls_required = os.getenv("NODE_MTLS_REQUIRED", "false").lower() == "true"
    if mtls_required:
        write_node_crl()
    # Issue #78: a provider backend chosen in the Web UI must survive restarts.
    try:
        from .provider_switch import apply_provider_overrides, reset_provider_registry
        if apply_provider_overrides():
            reset_provider_registry()
    except Exception as override_error:  # noqa: BLE001 - never block startup
        try:
            from .state import logger as _ov_log
            _ov_log.warning("Provider override apply failed: %s", override_error)
        except Exception:
            pass
    # JobStore resets interrupted scripts before Redis is constructed. Retire
    # their old leases before dispatching replacements, including durable owners.
    from .knowledge_dispatch import is_extract_task
    for task in task_queue.ready_tasks() + task_queue.inflight_tasks():
        if is_extract_task(task):
            continue  # belongs to a character, not to a Job: keeps waiting for a Worker
        job = store.jobs.get(task.get("job_id"))
        if not job:
            # The Job was deleted earlier: its task can never run.
            task_queue.discard(task["task_id"])
            continue
        obsolete_script = task.get("task") == "script" and job.script_task_id != task["task_id"]
        obsolete_voice = task.get("task") == "voice" and task["task_id"] not in job.tts_active_task_ids
        recovering_publish = task.get("task") == "publish" and task["task_id"] in job.publish_task_ids
        if recovering_publish and task_queue.inflight_active(task["task_id"]):
            # A CORE restart does not prove the owning Publisher stopped.
            # Preserve its live lease; a new runtime identity or lease expiry
            # reconciles a genuinely interrupted Worker separately.
            continue
        if not (obsolete_script or obsolete_voice or recovering_publish):
            continue
        if recovering_publish:
            task_queue.release(task["task_id"])
        else:
            task_queue.discard(task["task_id"])
        owner = None
        for worker in store.workers.values():
            if worker.get("current_task") == task["task_id"]:
                owner = worker.get("node_name")
                worker["current_task"] = None
                worker["current_job"] = None
                worker["status"] = "OFFLINE"
                store.save_worker(worker)
        store.repository.record_task(task, "RELEASED", owner, error="task interrupted by CORE restart")
    _hold_recovered_queue()
    _redispatch_after_restart()
    watchdog_task = asyncio.create_task(_supervise_watchdog(), name="core-watchdog")
    from .module.first_run import provision_initial_modules
    module_setup_task = asyncio.create_task(provision_initial_modules())
    # Issue #174.3: an update operation whose host request was lost must reach
    # a terminal state after a restart, otherwise every retry is refused.
    try:
        recovered = _recover_stale_update_operations()
        if recovered:
            logger.warning("Recovered %d stale update operation(s) after restart", len(recovered))
    except Exception as recover_error:  # noqa: BLE001 - never block startup
        logger.warning("Update operation recovery failed: %s", recover_error)
    # Issue #174.4: a restart operation whose effect survived the process
    # restart must be finished and reported to the operator.
    try:
        finished = _reconcile_restart_operations()
        if finished:
            logger.warning("Finished %d restart operation(s) after restart", len(finished))
    except Exception as reconcile_error:  # noqa: BLE001 - never block startup
        logger.warning("Restart operation reconciliation failed: %s", reconcile_error)
    # Issue #78: model pulls live on background threads/worker commands and do
    # not survive a CORE restart — fail the orphaned ones so a retry is possible.
    try:
        from .pull_executor import reconcile_model_pull_operations
        recovered = reconcile_model_pull_operations()
        if recovered:
            logger.warning("Reconciled %d orphaned model operation(s) after restart", recovered)
    except Exception as reconcile_error:  # noqa: BLE001 - never block startup
        logger.warning("Model operation reconcile failed: %s", reconcile_error)
    # The polling service delivers the durable notifications that the
    # reconciliation above has queued, so it starts after the recovery.
    from core.module.telegram import enabled as telegram_enabled

    async def supervise_telegram():
        active = False
        first_start = True
        stop_private = None
        try:
            while True:
                ready = await asyncio.to_thread(telegram_enabled, migrate=first_start)
                first_start = False
                if ready and not active:
                    from modules.telegram.character_bot_polling import launch
                    await asyncio.to_thread(_start_telegram_polling)
                    stop_private = await asyncio.to_thread(launch)
                elif active and not ready:
                    await asyncio.to_thread(_stop_telegram_polling)
                    if stop_private:
                        await asyncio.to_thread(stop_private)
                        stop_private = None
                active = ready
                await asyncio.sleep(3)
        finally:
            if stop_private:
                await asyncio.to_thread(stop_private)
            await asyncio.to_thread(_stop_telegram_polling)

    checkpoint_task = asyncio.create_task(_maintain_checkpoint_uploads())
    telegram_task = asyncio.create_task(supervise_telegram())
    crl_task = asyncio.create_task(_refresh_node_crl()) if mtls_required else None
    try:
        yield
    finally:
        restart_hold.begin(())
        if crl_task is not None:
            crl_task.cancel()
        checkpoint_task.cancel()
        with suppress(asyncio.CancelledError):
            await checkpoint_task
        watchdog_task.cancel()
        module_setup_task.cancel()
        telegram_task.cancel()
        with suppress(asyncio.CancelledError):
            await telegram_task
        with suppress(asyncio.CancelledError):
            await watchdog_task

