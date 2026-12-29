"""One Telegram update per invocation. Only the Gateway holds the chat and original payload."""
import json
import sys


def callback_route(action):
    if action.startswith("sys_"):
        return "system"
    if action in {"select_brand", "select_character", "select_duration"}:
        return "selection"
    if action in {"wf", "select_workflow"}:
        return "workflow"
    if action in {"approve", "reject"}:
        return "approval"
    if action in {"publish_channel", "publish_all"}:
        return "publication"
    if action.startswith("sb_"):
        return "storyboard"
    if action.startswith("sc_"):
        return "script"
    if action.startswith("vid_"):
        return "video"
    return "job"


def message_route(text):
    if text == "/start":
        return "welcome"
    if text in {"/system", "/admin"}:
        return "system-menu"
    for command in ("status", "jobs", "workers"):
        if text.startswith("/" + command):
            return command
    if text.startswith("/operation "):
        return "operation"
    if text.startswith("/job "):
        return "job"
    if text.partition(" ")[0] in {"/retry", "/cancel", "/approve", "/publish"} and " " in text:
        return "job-command"
    return "topic"


def handle(update):
    if "action" in update:
        return "/callbacks/" + callback_route(update["action"])
    return "/messages/" + message_route(update["text"])


def brand_menu(brands):
    return {"inline_keyboard": [
        [{"text": f"📁 {name}", "callback_data": f"select_brand:{key}"}] for key, name in brands
    ]}


def character_menu(characters):
    return {"inline_keyboard": [
        [{"text": f"👤 {char['name']}", "callback_data": f"select_character:{char['id']}"}]
        for char in characters
    ]}


def duration_menu(options):
    return {"inline_keyboard": [
        [{"text": f"⏱ {seconds} с", "callback_data": f"select_duration:{seconds}"} for seconds in options]
    ]}


def channel_menu(job_id, channels):
    rows = [[{"text": f"📤 {kind}: {target}", "callback_data": f"publish_channel:{key}:{job_id}"}]
            for key, kind, target in channels]
    rows.append([{"text": "📢 Опублікувати всюди", "callback_data": f"publish_all:{job_id}"}])
    return {"inline_keyboard": rows}


def message_reply(route, result):
    if route == "/messages/welcome":
        return "Vertep Bot підключений.\nНадішліть тему для створення контенту."
    if route == "/messages/status":
        return "Jobs: {total}\nActive: {active}\nQueue: {queue}".format(**result)
    if route == "/messages/jobs":
        return "\n".join(f"{key} {state} — {topic}" for key, state, topic in result) or "Завдань немає"
    if route == "/messages/workers":
        return "\n".join(f"{name} {state} {gpu}" for name, state, gpu in result) or "No workers"
    if route == "/messages/operation":
        return result or "Операцію не знайдено."
    if route in {"/messages/job", "/messages/job-command"}:
        if result is None:
            return "Завдання не знайдено"
        title = "{id}: {status}".format(**result)
        if "scenes" not in result:
            return title
        scenes = "\n".join(f"Сцена {i}: {state} (спроб: {attempts})" for i, state, attempts in result["scenes"])
        return title + "\n" + (scenes or "Сцени ще не сплановано")
    raise ValueError("Unsupported message reply")


if __name__ == "__main__":
    event = json.load(sys.stdin)
    if "result" in event:
        print(json.dumps({"reply": message_reply(event["route"], event["result"])}))
    else:
        print(json.dumps({"route": handle(event)}))
