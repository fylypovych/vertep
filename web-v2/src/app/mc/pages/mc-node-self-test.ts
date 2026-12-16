const labels = {
  ok: 'Пройдено',
  fail: 'Не пройдено',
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
    const evidence = record(data['evidence']);
    for (const [key, name] of [
      ['gpu', 'Графічний модуль'],
      ['moneyprinter', 'MoneyPrinter'],
      ['backup', 'Резервне сховище'],
    ] as const) {
      const probe = record(evidence?.[key]);
      if (!probe) continue;
      const status = probe['http_status'];
      const explicit = probe['status'] ?? probe['passed'] ?? probe['ok'];
      const outputVerified = (key === 'gpu' && probe['kind'] === 'image' &&
        typeof probe['bytes'] === 'number' && probe['bytes'] >= 16) ||
        (key === 'backup' && probe['operation'] === 'write-fsync-read');
      const own = explicit !== undefined ? result(explicit) : typeof status === 'number'
        ? status >= 200 && status < 300 ? 'ok' : status >= 400 && status < 600 ? 'fail' : 'unknown'
        : outputVerified ? 'ok' : 'unknown';
      checks.push({ name, label: labels[own], reason: reason(probe) });
    }
    const role = data['role'];
    const bytes = evidence?.['bytes'];
    const http = evidence?.['http_status'];
    const operation = evidence?.['operation'];
    const hash = (value: unknown) => typeof value === 'string' && /^[a-f0-9]{64}$/i.test(value);
    // Standalone roles report successful probes directly in evidence, not nested by role.
    if (outcome(data) === 'ok' && evidence) {
      if (role === 'gpu' && evidence['kind'] === 'image' && typeof bytes === 'number' && bytes >= 16) {
        checks.push({ name: 'Графічний модуль', label: labels.ok });
      } else if (role === 'text' && hash(evidence['text_sha256'])) {
        checks.push({ name: 'Генерація тексту', label: labels.ok });
      } else if (role === 'voice' && typeof bytes === 'number' && bytes > 0) {
        checks.push({ name: 'Озвучення', label: labels.ok });
      } else if (role === 'monitoring' && typeof http === 'number' && http >= 200 && http < 300) {
        checks.push({ name: 'Моніторинг', label: labels.ok });
      } else if (role === 'backup' && operation === 'write-fsync-read') {
        checks.push({ name: 'Резервне сховище', label: labels.ok });
      }
    }
    if (typeof evidence?.['voice_disabled'] === 'string') {
      checks.push({ name: 'Озвучення', label: labels.skip, reason: 'Сервіс озвучення вимкнено' });
    }
  }
  const time = data?.['checked_at'];
  const checkedAt = typeof time === 'string' && Number.isFinite(Date.parse(time)) ? new Date(time).toISOString() : null;
  const status = pending ? 'pending' : data ? outcome(data) : 'unknown';
  const role = data?.['role'];
  const duration = data?.['duration_ms'];
  const knownRoles = ['core', 'worker', 'gpu', 'text', 'voice', 'publisher', 'monitoring', 'backup'];
  return {
    label: labels[status],
    checkedAt,
    technical: {
      status,
      ...(typeof role === 'string' && knownRoles.includes(role) ? { role } : {}),
      ...(checkedAt ? { checked_at: checkedAt } : {}),
      ...(typeof duration === 'number' && Number.isFinite(duration) && duration >= 0 ? { duration_ms: duration } : {}),
    },
    reason: !pending && data ? reason(data) : undefined,
    checks: pending ? [] : checks,
  };
}
