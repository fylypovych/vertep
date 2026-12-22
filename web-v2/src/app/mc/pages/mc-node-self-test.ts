const labels = {
  ok: 'Пройдено',
  fail: 'Не пройдено',
  degraded: 'Працює з проблемами',
  skip: 'Пропущено',
  pending: 'Очікує перевірки',
  notReady: 'Не готовий',
  unknown: 'Невідомий статус',
} as const;

type Result = keyof typeof labels;
interface Check { name: string; label: string; reason?: string; }
const record = (value: unknown): Record<string, unknown> | undefined =>
  value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : undefined;

function result(value: unknown): Result {
  const key = typeof value === 'string' ? value.trim().toUpperCase() : value;
  if (key === true || key === 'OK' || key === 'PASSED' || key === 'PASS') return 'ok';
  if (key === false || key === 'FAILED' || key === 'FAIL' || key === 'ERROR') return 'fail';
  if (key === 'DEGRADED') return 'degraded';
  if (key === 'SKIP' || key === 'SKIPPED') return 'skip';
  if (key === 'PENDING' || key === 'RUNNING' || key === 'PENDING_SELF_TEST') return 'pending';
  if (key === 'NOT_READY') return 'notReady';
  return 'unknown';
}

function outcome(data: Record<string, unknown>): Result {
  return result(data['status'] ?? data['passed'] ?? data['ok']);
}

// Only known categories are displayed; never echo raw probe exceptions or evidence.
function reason(data: Record<string, unknown>): string | undefined {
  const code = data['reason'] ?? data['not_ready'];
  const error = data['error'];
  if (code === 'gpu_unavailable') return 'GPU недоступний у середовищі виконання.';
  if (code === 'tts_disabled') return 'Сервіс озвучення вимкнено';
  if (code === 'image_model_missing') return 'Модель зображень не налаштована';
  if (typeof error !== 'string' || !error.trim()) return undefined;
  if (error === 'NVIDIA GPU/driver is unavailable') return 'GPU або драйвер NVIDIA недоступний';
  if (error === 'Ollama returned no text') return 'Ollama не повернув текст';
  if (error === 'TTS runtime health check failed') return 'Сервіс озвучення не пройшов перевірку';
  if (error === 'Backup storage read-after-write failed') return 'Не вдалося прочитати запис із резервного сховища';
  return 'Помилка перевірки. Подробиці в логах вузла.';
}

export function presentNodeSelfTest(raw: unknown, pending: boolean) {
  const data = record(raw);
  if (!data && !pending) return null;
  const checks: Check[] = [];
  if (data) {
    const reports = record(data['module_results']);
    const modules: Record<string, string> = {
      text: 'Генерація тексту', image: 'Графічний модуль', audio: 'Озвучення',
      publisher: 'Публікація', monitoring: 'Моніторинг', backup: 'Резервне сховище', moneyprinter: 'MoneyPrinter',
    };
    for (const [moduleId, rawReport] of Object.entries(reports ?? {})) {
      if (!/^[a-z][a-z0-9_-]{0,62}$/.test(moduleId)) continue;
      const report = record(rawReport);
      if (report) checks.push({ name: Object.hasOwn(modules, moduleId) ? modules[moduleId] : moduleId, label: labels[outcome(report)], reason: reason(report) });
    }
  }
  const time = data?.['checked_at'];
  const checkedAt = typeof time === 'string' && Number.isFinite(Date.parse(time)) ? new Date(time).toISOString() : null;
  const status = pending ? 'pending' : data ? outcome(data) : 'unknown';
  const duration = data?.['duration_ms'];
  return {
    label: labels[status],
    checkedAt,
    technical: {
      status,
      ...(checkedAt ? { checked_at: checkedAt } : {}),
      ...(typeof duration === 'number' && Number.isFinite(duration) && duration >= 0 ? { duration_ms: duration } : {}),
    },
    reason: !pending && data ? reason(data) : undefined,
    checks: pending ? [] : checks,
  };
}
