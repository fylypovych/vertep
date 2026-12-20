"""Telegram notification delivery and system dialogs. CORE authorizes each action."""
import logging

from core.logging_config import secret_redact

logger = logging.getLogger(__name__)


def deliver_notifications(adapter, notifications, acknowledge_notification) -> None:
    """Retry final operation delivery after CORE/process restarts."""
    for notification in notifications:
        try:
            result = adapter.send_message(notification["chat_id"], notification["message"])
        except Exception as error:
            logger.warning("Telegram operation notification delivery failed: %s",
                           secret_redact(str(error)))  # str(error) carries the token URL
            continue
        if isinstance(result, dict) and result.get("status") == "STUB":
            # Nothing was delivered (the bot token is not configured), so the
            # notification has to stay queued for the next attempt
            # (Issue #174.2).
            logger.warning("Telegram operation notification was not delivered: %s",
                           result.get("reason"))
            continue
        acknowledge_notification(notification["notification_id"])


def send_confirmation(adapter, chat_id: str, message: str, confirm_data: str,
                       cancel_data: str = "sys_cancel"):
    adapter.send_message(
        chat_id,
        message,
        reply_markup={"inline_keyboard": [
            [{"text": "✅ Підтвердити", "callback_data": confirm_data}],
            [{"text": "❌ Скасувати", "callback_data": cancel_data}],
        ]},
    )


def send_system_menu(adapter, chat_id: str) -> dict:
    menu = {
        "inline_keyboard": [
            [
                {"text": "📊 Статус", "callback_data": "sys_status:menu"},
                {"text": "🔄 Оновлення", "callback_data": "sys_update:menu"},
                {"text": "🔁 Рестарт", "callback_data": "sys_restart:menu"},
            ],
            [
                {"text": "💾 Резервна копія", "callback_data": "sys_backup:menu"},
                {"text": "♻️ Відновлення", "callback_data": "sys_restore:menu"},
                {"text": "🧪 Тест", "callback_data": "sys_test:menu"},
            ],
        ]
    }
    return adapter.send_message(chat_id, "🛠 Керування системою:", reply_markup=menu)


def send_backups_list(adapter, chat_id: str, snapshots: list) -> dict:
    lines = [f"⚠️ ПЕРШЕ підтвердження відновлення\nОберіть snapshot:"]
    keyboard = []
    for snap in snapshots[:10]:
        sid = snap.get("snapshot_id", "?")
        created = snap.get("created_at", "?")
        keyboard.append([{"text": f"💾 {sid[:18]} ({created[:10]})",
                          "callback_data": f"sys_restore_select:{sid}"}])
    keyboard.append([{"text": "❌ Скасувати", "callback_data": "sys_cancel"}])
    return adapter.send_message(chat_id, "\n".join(lines), reply_markup={"inline_keyboard": keyboard})


def send_nodes_list(adapter, chat_id: str, nodes: list, confirm_prefix: str) -> dict:
    keyboard = []
    for node in nodes:
        node_id = node.get("node_id") or node.get("node_name", "?")
        status = node.get("status", "?")
        keyboard.append([{"text": f"🖥 {node_id} ({status})",
                          "callback_data": f"{confirm_prefix}:{node_id}"}])
    keyboard.append([{"text": "❌ Скасувати", "callback_data": "sys_cancel"}])
    return adapter.send_message(chat_id, "Оберіть вузол:", reply_markup={"inline_keyboard": keyboard})


def send_restart_menu(adapter, chat_id):
    keyboard = {"inline_keyboard": [
        [{"text": "🔁 Core", "callback_data": "sys_restart_core"},
         {"text": "🔁 Worker", "callback_data": "sys_restart_worker"}],
        [{"text": "❌ Скасувати", "callback_data": "sys_cancel"}],
    ]}
    return adapter.send_message(
        chat_id, "Оберіть що перезапустити:", reply_markup=keyboard
    )


def send_test_menu(adapter, chat_id):
    keyboard = {
        "inline_keyboard": [
            [{"text": "⚡ Швидкий", "callback_data": "sys_test_quick"},
             {"text": "📋 Повний", "callback_data": "sys_test_full"}],
            [{"text": "🖥 Тест вузла", "callback_data": "sys_test_node"}],
            [{"text": "❌ Скасувати", "callback_data": "sys_cancel"}],
        ]
    }
    return adapter.send_message(
        chat_id, "Оберіть тип тесту:", reply_markup=keyboard
    )
