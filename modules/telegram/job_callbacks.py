"""Presentation of the results of authorized Gateway operations."""
from .handlers import channel_menu, character_menu, duration_menu


def characters(choices, brand_id):
    if choices is None:
        return "Модуль «Персонажі» недоступний. Спробуйте пізніше.", None, None
    if not choices:
        return "Для цього бренду немає персонажів. Створіть персонажа в модулі «Персонажі».", None, None
    return ("Оберіть персонажа для цього завдання:", character_menu(choices),
            {"status": "character_selection", "brand_id": brand_id, "characters": [c["id"] for c in choices]})


def durations(options):
    return "Оберіть довжину ролика:", duration_menu(options), {"status": "duration_selection", "durations": list(options)}


def approved(job_id, brand_id, channels):
    if not channels:
        return (f"{job_id} схвалено (каналів немає)",
                f"⚠️ {job_id} схвалено, але для бренду {brand_id} немає активних каналів.", None)
    return (f"{job_id} схвалено", f"✅ {job_id} схвалено. Оберіть канали для публікації:",
            channel_menu(job_id, channels))


def published(kind, target, result):
    status = {"PUBLISHED": "✅ Опубліковано", "QUEUED": "📤 Опубліковано в чергу"}.get(result.get("status"))
    return f"{kind} ({target}): " + (status or f"❌ Помилка: {result.get('error', 'невідомо')}")


def publication_summary(job_id, deliveries):
    statuses = [status for _, _, status in deliveries]
    labels = {"PUBLISHED": "✅ Опубліковано", "QUEUED": "⏳ У черзі"}
    summary = "\n".join(f"{labels.get(status, '❌ Не опубліковано')} · {kind}: {target}"
                        for kind, target, status in deliveries) or "Немає активних каналів"
    if "QUEUED" in statuses:
        answer = "Публікація в черзі"
    elif statuses and all(status == "PUBLISHED" for status in statuses):
        answer = "Публікацію завершено"
    elif statuses:
        answer = "Не всі канали опубліковано"
    else:
        answer = "Немає активних каналів"
    return answer, f"📊 Підсумок публікації {job_id}:\n{summary}"


def stage_answer(action, job_id, version=None, scene_index=None):
    if action == "sb_img_scene":
        return f"🔁 Перегенеровую превʼю сцени {scene_index or ''}."
    return {
        "sb_ok": "✅ Розкадровку схвалено. Генерую відео для сцен — надішлю ролик на схвалення, коли буде готовий.",
        "sb_reject": f"❌ Розкадровку {version} відхилено.",
        "sb_edit": "Надішліть одним повідомленням, що потрібно змінити.",
        "sb_img_ok": f"🖼️ Превʼю розкадровки {version} схвалено. Відео розблоковано.",
        "sb_img_regen": "🔁 Перегенеровую всі превʼю розкадровки.",
        "sb_img_edit": "Надішліть правки до превʼю одним повідомленням.",
        "sb_regen": "🔄 Генерую нову версію розкадровки.",
        "sc_ok": f"✅ Сценарій {job_id} схвалено.",
        "sc_edit": "Надішліть одним повідомленням, що потрібно змінити у сценарії.",
        "sc_regen": "🔄 Перегенеровую сценарій…",
        "sc_reject": f"❌ Сценарій {job_id} відхилено.",
        "vid_ok": f"✅ Відео {job_id} схвалено.",
        "vid_edit": "Надішліть одним повідомленням, що потрібно змінити у відео.",
        "vid_regen": "🔄 Перегенеровую відео…",
        "vid_reject": f"❌ Відео {job_id} відхилено.",
    }.get(action, f"Невідома дія: {action}")


def select_brand(request):
    if not request("/selection/brand"):
        return request("/answer", "Сесію закрито. Почніть спочатку.")
    request("/answer", "Бренд обрано. Тепер оберіть персонажа.")
    return request("/selection/choices")


def select_character(request):
    if not request("/selection/pending"):
        return request("/answer", "Сесію закрито. Почніть спочатку.")
    request("/answer", "Перевіряю персонажа…")
    result = request("/selection/create")
    if "next" in result:
        return result["next"]
    if "error" in result:
        detail = result["error"]
        request("/message", f"❌ Не вдалося завершити створення завдання: {detail}\nПеревірте конфігурацію персонажа та сховище. Вибір збережено — можна повторити спробу.")
        return {"status": "creation_failed", "error": detail}
    key = result["job_id"]
    request("/message", f"✅ Завдання {key} збережено. Воно доступне в адмінці у списку «Завдання».")
    if not request("/selection/start"):
        request("/message", f"❌ Завдання {key} збережено, але обробку не вдалося запустити. Перевірте його стан в адмінці.")
    return {"job_id": key}
