"""Telegram keyboards. No access to CORE state or credentials."""


def script_keyboard(job_id: str) -> dict:
    """Inline keyboard for script approval."""
    return {"inline_keyboard": [
        [
            {"text": "✅ Схвалити сценарій", "callback_data": f"sc_ok:{job_id}"},
            {"text": "🔄 Перегенерувати", "callback_data": f"sc_regen:{job_id}"},
        ],
        [
            {"text": "✍️ Запросити правки", "callback_data": f"sc_edit:{job_id}"},
            {"text": "❌ Відхилити", "callback_data": f"sc_reject:{job_id}"},
        ],
    ]}


def video_approval_keyboard(job_id: str, version: int | None = None) -> dict:
    """Inline keyboard for video approval, bound to the current version.

    Embedding the version in the ``vid_ok`` callback lets the handler reject a
    stale approval if the video was regenerated since the preview was sent.
    """
    ref = f"{job_id}:{version}" if version else job_id
    return {"inline_keyboard": [
        [
            {"text": "✅ Схвалити відео", "callback_data": f"vid_ok:{ref}"},
            {"text": "🔄 Перегенерувати", "callback_data": f"vid_regen:{job_id}"},
        ],
        [
            {"text": "✍️ Запросити правки", "callback_data": f"vid_edit:{job_id}"},
            {"text": "❌ Відхилити", "callback_data": f"vid_reject:{ref}"},
        ],
    ]}


def storyboard_keyboard(job_id: str, version: int, image_version: int | None = None) -> dict:
    # Keep legacy callbacks; add image storyboard controls carrying the reviewed
    # image_version so stale image callbacks are rejected server-side (Issue #36).
    # Two buttons per row: wider rows cut the labels on a phone.
    reviewed = _imgv(image_version)
    return {"inline_keyboard": [
        [{"text": "✅ Схвалити", "callback_data": f"sb_ok:{job_id}:{version}"},
         {"text": "🔄 Перегенерувати", "callback_data": f"sb_regen:{job_id}:{version}"}],
        [{"text": "✍️ Запросити правки", "callback_data": f"sb_edit:{job_id}:{version}"},
         {"text": "❌ Відхилити", "callback_data": f"sb_reject:{job_id}:{version}"}],
        [{"text": "🖼️ Схвалити превʼю", "callback_data": f"sb_img_ok:{job_id}:{version}:{reviewed}"},
         {"text": "🔁 Нові превʼю", "callback_data": f"sb_img_regen:{job_id}:{version}:{reviewed}"}],
        [{"text": "✏️ Правки превʼю", "callback_data": f"sb_img_edit:{job_id}:{version}:{reviewed}"}],
    ]}


def _imgv(image_version: int | None) -> str:
    return str(image_version) if image_version else ""


def image_storyboard_keyboard(job_id: str, version: int, scene_index: int | None = None,
                              image_version: int | None = None) -> dict:
    if scene_index is not None:
        return {"inline_keyboard": [[
            {"text": f"🔁 Сцена {scene_index}", "callback_data": f"sb_img_scene:{job_id}:{version}:{_imgv(image_version)}:{scene_index}"},
            {"text": "🖼️ Схвалити превʼю", "callback_data": f"sb_img_ok:{job_id}:{version}:{_imgv(image_version)}"},
        ]]}
    return storyboard_keyboard(job_id, version, image_version)


def workflow_selection(definitions):
    keyboard = {"inline_keyboard": [[{"text": definition["name"], "callback_data": f"select_workflow:{index}"}]
                                     for index, definition in enumerate(definitions.values())]}
    return keyboard


def workflow_controls(job_id, job):
    keyboard = [[{"text": "Оновити стан", "callback_data": f"wf:s:{job_id}"},
                 {"text": "Пауза", "callback_data": f"wf:p:{job_id}"}],
                [{"text": "Продовжити", "callback_data": f"wf:r:{job_id}"},
                 {"text": "Скасувати", "callback_data": f"wf:c:{job_id}"}]]
    for index, (task_id, task) in enumerate(job["tasks"].items()):
        if task["status"] == "COMPLETED" and task["approval"] == "PENDING":
            keyboard.append([{"text": f"Схвалити {task_id}", "callback_data": f"wf:a:{job_id}:{index}:{task.get('revision', 1)}"},
                             {"text": f"Відхилити {task_id}", "callback_data": f"wf:n:{job_id}:{index}:{task.get('revision', 1)}"}])
        definition = next(item for item in job["definition"]["tasks"] if item["id"] == task_id)
        if definition.get("type") in {"text_generation", "script"} and job["status"] in {"IN_PROGRESS", "PAUSED"}:
            keyboard.append([{"text": f"Правки {task_id}", "callback_data": f"wf:e:{job_id}:{index}:{task.get('revision', 1)}"}])
    return {"inline_keyboard": keyboard}


def approval_request(job_id, brand_id, topic, source):
    text = (
        f"📋 Новий Job потребує затвердження\n"
        f"ID: {job_id}\n"
        f"Бренд: {brand_id}\n"
        f"Тема: {topic[:200]}\n"
        f"Джерело: {source}"
    )
    keyboard = {"inline_keyboard": [
        [{"text": "✅ Схвалити", "callback_data": f"approve:{job_id}"},
         {"text": "❌ Відхилити", "callback_data": f"reject:{job_id}"}]
    ]}
    return text, keyboard
