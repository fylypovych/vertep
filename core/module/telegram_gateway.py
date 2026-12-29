"""Private Telegram Gateway. Routes are bound to the authenticated update by CORE."""
from threading import RLock

from . import gateway

# The chat, callback ID, action and target always come from the original update.
# The module can request a route but cannot supply arguments for a CORE action.
_ACTIONS = {
    "/callbacks/selection": {"select_brand", "select_character", "select_duration"},
    "/callbacks/workflow": {"wf", "select_workflow"},
    "/callbacks/approval": {"approve", "reject"},
    "/callbacks/publication": {"publish_channel", "publish_all"},
    "/callbacks/storyboard": {"sb_ok", "sb_regen", "sb_edit", "sb_reject",
                              "sb_img_ok", "sb_img_regen", "sb_img_edit", "sb_img_scene"},
    "/callbacks/script": {"sc_ok", "sc_regen", "sc_edit", "sc_reject"},
    "/callbacks/video": {"vid_ok", "vid_regen", "vid_edit", "vid_reject"},
    "/callbacks/job": {"status", "cancel"},
}
# Video lengths offered for a new Job, in seconds.
_DURATIONS = (30, 60, 90)
# A durable CLAIMED entry is resumable after a crash. A simultaneous delivery
# in the same process must wait for the first handler to finish.
_claims = RLock()
_running = set()


def callback(update):
    from core.telegram import handlers as api

    chat = str(update.get("message", {}).get("chat", {}).get("id", "unknown"))
    action, _, target = str(update.get("data", "")).partition(":")
    key = str(update.get("id", ""))

    def reject(text="Доступ заборонено."):
        return api.TelegramAdapter().answer_callback(key, text)

    admin = api.is_admin_chat(chat)
    if not key or not (admin or api.is_allowed_chat(chat)):
        return reject()
    route = gateway.telegram_route({"action": action})
    system = route == "/callbacks/system"
    allowed = api.SYSTEM_CALLBACK_DISPATCH if system else _ACTIONS.get(route, ())
    if action not in allowed:
        return reject("Завдання не знайдено" if route == "/callbacks/job" else "Доступ заборонено.")
    if not admin and route not in {"/callbacks/selection", "/callbacks/video"} and action != "status":
        return reject("Доступ заборонено: лише для адміністраторів.")
    if route == "/callbacks/selection":
        handler = {"select_brand": api._handle_brand_selection,
                   "select_character": api._handle_character_selection,
                   "select_duration": api._handle_duration_selection}[action]
        return handler(update, chat, target)
    if route == "/callbacks/workflow":
        return api._workflow_operation(update, chat, action, target)

    def invoke():
        if system:
            return api._handle_system_callback(update, chat, action, target)
        stages = {"/callbacks/storyboard": api._handle_storyboard_callback,
                  "/callbacks/script": api._handle_script_callback, "/callbacks/video": api._handle_video_callback}
        if route in stages:
            return stages[route](update, chat, action, target)
        jobs = {"approve": api._handle_approve_job, "reject": api._handle_reject_job,
                "publish_channel": api._handle_publish_channel, "publish_all": api._handle_publish_all}
        if action in jobs:
            return jobs[action](update, chat, target)
        return api._job_operation(key, action, target, owner_chat=None if admin else chat)

    if route not in {"/callbacks/system", "/callbacks/approval", "/callbacks/publication"}:
        return invoke()
    with _claims:
        duplicate = key in _running
        if not duplicate:
            _running.add(key)
    if duplicate:
        return reject("Операцію вже оброблено.")
    try:
        _, claimed = api.claim_callback(key, actor=f"telegram:{chat}", action=action, target=target or None)
        if not claimed:
            return reject("Операцію вже оброблено.")
        try:
            result = invoke()
        except Exception:
            api.complete_callback(key, status="FAILED")
            raise
        if system:
            api._link_callback_to_operation(key, action, target, chat)
        api.complete_callback(key)
        return result
    finally:
        with _claims:
            _running.discard(key)


def message(chat, source_id, text, original):
    """Match the requested capability to the real command. Only projected data leaves CORE."""
    from core.telegram import handlers as api

    adapter = api.TelegramAdapter()
    admin = api.is_admin_chat(chat)
    if not (admin or api.is_allowed_chat(chat)):
        return adapter.send_message(chat, "Доступ заборонено.")
    route = gateway.telegram_route({"text": text})
    command, _, target = text.partition(" ")
    target = target.strip()
    actions = {"/retry": api.retry_job, "/cancel": api.cancel_job,
               "/approve": api.approve_job, "/publish": api.publish_job}

    def reply(result=None):
        return adapter.send_message(chat, gateway.telegram_reply(route, result))

    if route == "/messages/welcome" and text == "/start":
        return reply()
    if route == "/messages/system-menu" and admin and text in {"/system", "/admin"}:
        return api._send_system_menu(chat)
    if route == "/messages/operation" and command == "/operation" and target:
        operation = api.get_operation(target)
        if not admin and operation and operation.get("requested_by") != f"telegram:{chat}":
            operation = None
        return reply(api._format_operation(operation) if operation else None)
    if route in {"/messages/status", "/messages/jobs"} and text.startswith("/" + route.split("/")[-1]):
        jobs = [job for job in api.store.jobs.values() if admin or str(job.source).startswith(f"telegram:{chat}:")]
        if route == "/messages/status":
            status = api.JobStatus
            active = sum(job.status not in {status.READY, status.PUBLISHED, status.FAILED, status.CANCELLED}
                         for job in jobs)
            return reply({"total": len(jobs), "active": active, "queue": api.task_queue.depth()})
        return reply([(job.job_id, api.job_status_text(job.status), job.topic[:50]) for job in jobs[-10:]])
    if route == "/messages/workers" and text.startswith("/workers"):
        return reply([(w["node_name"], w["status"], w.get("gpu_name", "")) for w in api.workers()])
    if ((route == "/messages/job" and command == "/job")
            or (route == "/messages/job-command" and admin and command in actions)):
        job = api.store.jobs.get(target)
        if not job or (not admin and not str(job.source).startswith(f"telegram:{chat}:")):
            return reply()
        if command in actions:
            actions[command](job.job_id)
        result = {"id": job.job_id, "status": api.job_status_text(job.status)}
        if command == "/job":
            result["scenes"] = [(s.index, api.scene_status_text(s.status), len(s.attempts)) for s in job.scenes]
        return reply(result)
    if route == "/messages/topic" and command not in {*actions, "/admin", "/system"}:
        return api._topic_operation(chat, source_id, text, original)
    return adapter.send_message(chat, "Доступ заборонено.")


def selection(callback, chat, *, brand=None, character=None, duration=None):
    """Offer the dialog one capability bound to the previously authorized chat and selection."""
    from core.telegram import job_callbacks as api
    from core.api.jobs import _check_character_module
    from core.telegram.workflows import offer_workflows
    from modules.telegram import job_callbacks as dialog

    adapter = api.TelegramAdapter()
    key = str(callback.get("id", ""))
    job = None
    selected = False
    started = False
    if duration is not None:
        # The character was offered and checked in this chat before its length question.
        character = (api._telegram_pending_character.get(chat) or {}).get("character", "")
        duration = int(duration) if duration in map(str, _DURATIONS) else None

    def request(route, text=None):
        nonlocal job, selected, started
        if route in {"/answer", "/message"} and isinstance(text, str):
            try:
                if route == "/answer":
                    return adapter.answer_callback(key, text)
                return adapter.send_message(chat, text)
            except Exception:
                api.logger.warning("Telegram dialog delivery failed")
                return None
        if brand is not None:
            if route == "/selection/brand" and not selected:
                pending = api._telegram_pending_brands.get(chat)
                if not pending or brand not in pending.get("offered_brands", ()):
                    return False
                api._telegram_pending_brands.pop(chat, None)
                api._telegram_pending_character[chat] = {"pending": pending, "brand_id": brand}
                selected = True
                return True
            if route == "/selection/choices" and selected:
                return api._send_character_selection(chat, brand)
        elif character is not None:
            state = api._telegram_pending_character.get(chat)
            if route == "/selection/pending":
                return bool(state) and bool(character)
            if route == "/selection/create" and state and job is None:
                owner = state["brand_id"]
                try:
                    _check_character_module(character, owner)
                    offered = offer_workflows(chat, state, character)
                    if offered is not None:
                        return {"next": offered}
                    if duration is None:
                        state["character"] = character
                        text, keyboard, result = dialog.durations(_DURATIONS)
                        adapter.send_message(chat, text, keyboard)
                        return {"next": result}
                    job = api._create_job_from_telegram(state["pending"], owner, character, duration)
                except Exception as error:
                    return {"error": api._sanitize_creation_error(error)}
                api._telegram_pending_character.pop(chat, None)
                return {"job_id": job.job_id}
            if route == "/selection/start" and job is not None and not started:
                started = True
                try:
                    api._start_job(job)
                except Exception:
                    api.logger.exception("Telegram job start failed", extra={"job_id": job.job_id})
                    return False
                return True
        raise PermissionError("Telegram selection route denied")

    result = dialog.select_brand(request) if brand is not None else dialog.select_character(request)
    return job.model_dump(mode="json") if job is not None else result
