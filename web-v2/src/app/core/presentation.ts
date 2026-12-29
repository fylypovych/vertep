import { Job } from './models';

export const JOB_STATUS_GROUPS = {
  active: ['SCRIPT_GENERATING', 'STORYBOARD_GENERATING', 'ASSET_GENERATION', 'VIDEO_GENERATION', 'ASSEMBLY', 'PUBLISHING'],
  queued: ['NEW', 'SCRIPT_QUEUED', 'STORYBOARD_QUEUED'],
  waiting: ['WAITING_FOR_SYSTEM', 'PENDING_APPROVAL', 'SCRIPT_PENDING_APPROVAL', 'SCRIPT_REVISION_REQUESTED', 'STORYBOARD_PENDING_APPROVAL', 'STORYBOARD_READY', 'STORYBOARD_REVISION_REQUESTED', 'VIDEO_PENDING_APPROVAL', 'VIDEO_REVISION_REQUESTED'],
  completed: ['SCRIPT_READY', 'SCRIPT_APPROVED', 'STORYBOARD_APPROVED', 'ASSETS_READY', 'VIDEO_READY', 'READY', 'PUBLISHED'],
  failed: ['FAILED', 'SCRIPT_FAILED', 'STORYBOARD_FAILED'],
} as const;

const STATUS_LABELS: Record<string, string> = {
  NEW: 'Нове', WAITING_FOR_SYSTEM: 'Очікує систему',
  SCRIPT_QUEUED: 'Сценарій у черзі', SCRIPT_GENERATING: 'Створення сценарію',
  SCRIPT_PENDING_APPROVAL: 'Сценарій очікує затвердження', SCRIPT_REVISION_REQUESTED: 'Запитані правки сценарію',
  SCRIPT_APPROVED: 'Сценарій затверджено', SCRIPT_FAILED: 'Помилка сценарію',
  STORYBOARD_QUEUED: 'Розкадровка в черзі', STORYBOARD_GENERATING: 'Створення розкадровки',
  STORYBOARD_PENDING_APPROVAL: 'Розкадровка очікує затвердження',
  STORYBOARD_READY: 'Розкадровка готова до перегляду',
  STORYBOARD_REVISION_REQUESTED: 'Запитані правки', STORYBOARD_REJECTED: 'Розкадровку відхилено',
  STORYBOARD_FAILED: 'Помилка розкадровки', STORYBOARD_APPROVED: 'Розкадровка затверджена',
  SCRIPTING: 'Створення сценарію', SCRIPT_READY: 'Сценарій готовий',
  ASSET_GENERATION: 'Створення матеріалів', ASSETS_READY: 'Матеріали готові',
  VIDEO_GENERATION: 'Створення відео', VIDEO_READY: 'Відео готове', ASSEMBLY: 'Монтаж',
  VIDEO_PENDING_APPROVAL: 'Відео очікує затвердження',
  VIDEO_REVISION_REQUESTED: 'Запитані правки відео', VIDEO_APPROVED: 'Відео затверджене',
  VIDEO_FAILED: 'Помилка відео',
  PENDING_APPROVAL: 'Очікує затвердження', READY: 'Готове', PUBLISHING: 'Публікація',
  PUBLISHED: 'Опубліковано', FAILED: 'Помилка', PAUSED: 'Призупинено', CANCELLED: 'Скасовано',
  ONLINE: 'У мережі', FREE: 'Готовий', BUSY: 'Зайнятий', DRAINING: 'Завершує роботу',
  UPDATING: 'Оновлюється', RECOVERING: 'Відновлюється', OFFLINE: 'Не в мережі',
  ERROR: 'Помилка', QUARANTINED: 'Ізольований', REVOKED: 'Відкликаний', SELF_TESTING: 'Самодіагностика',
  pending: 'Очікує', generating: 'Генерується', ready: 'Готовий', approved: 'Затверджено', superseded: 'Застаріле',
};

export function statusLabel(status?: string): string { return STATUS_LABELS[status || ''] || status || 'Невідомо'; }
/** Load as a short percentage: at most one decimal (1.34765625 -> "1.3%"). */
export function percentLabel(value?: number | null): string | null {
  return value == null ? null : `${Math.round(value * 10) / 10}%`;
}
export function characterAvatarReference(references: readonly { filename: string }[] | undefined,
                                         selected?: string): string | undefined {
  return references?.find(ref => ref.filename === selected)?.filename ?? references?.[0]?.filename;
}
export function nodePlacementLabel(isCoreLocal?: boolean): string {
  return isCoreLocal === true ? 'CORE' : 'Універсальний вузол';
}
export function inStatusGroup(status: string, group: keyof typeof JOB_STATUS_GROUPS): boolean {
  return (JOB_STATUS_GROUPS[group] as readonly string[]).includes(status);
}

export interface JobStatistics {
  total: number;
  active: number;
  queued: number;
  waiting: number;
  completed: number;
  failed: number;
  paused: number;
  cancelled: number;
}

export function computeJobStatistics(jobs: Job[]): JobStatistics {
  const stats: JobStatistics = { total: jobs.length, active: 0, queued: 0, waiting: 0, completed: 0, failed: 0, paused: 0, cancelled: 0 };
  for (const job of jobs) {
    if (inStatusGroup(job.status, 'active') || job.status === 'TTS_GENERATING') stats.active++;
    else if (inStatusGroup(job.status, 'queued')) stats.queued++;
    else if (inStatusGroup(job.status, 'waiting')) stats.waiting++;
    else if (inStatusGroup(job.status, 'completed') || job.status === 'VIDEO_APPROVED') stats.completed++;
    else if (inStatusGroup(job.status, 'failed') || job.status === 'VIDEO_FAILED') stats.failed++;
    else if (job.status === 'PAUSED') stats.paused++;
    else if (job.status === 'CANCELLED') stats.cancelled++;
  }
  return stats;
}

export const JOB_ACTION_STATES: Record<string, readonly string[]> = {
  pause: [...JOB_STATUS_GROUPS.active, 'NEW', 'SCRIPT_QUEUED', 'STORYBOARD_QUEUED'],
  resume: ['PAUSED', 'CANCELLED'],
  retry: ['FAILED', 'SCRIPT_FAILED', 'STORYBOARD_FAILED'],
  regenerate: ['READY', 'ASSETS_READY', 'VIDEO_READY', 'SCRIPT_FAILED', 'STORYBOARD_FAILED'],
  cancel: [...JOB_STATUS_GROUPS.active, ...JOB_STATUS_GROUPS.queued, ...JOB_STATUS_GROUPS.waiting, 'SCRIPT_READY', 'SCRIPT_APPROVED', 'STORYBOARD_APPROVED', 'ASSETS_READY', 'VIDEO_READY'],
  approve: ['READY', 'PENDING_APPROVAL', 'SCRIPT_PENDING_APPROVAL', 'STORYBOARD_PENDING_APPROVAL', 'STORYBOARD_READY'],
  video_approve: ['VIDEO_PENDING_APPROVAL'],
  video_revision: ['VIDEO_PENDING_APPROVAL'],
  video_regenerate: ['VIDEO_REVISION_REQUESTED'],
  publish: ['READY', 'FAILED'],
  delete: ['NEW', 'PAUSED', 'READY', 'FAILED', 'CANCELLED', 'PUBLISHED', 'STORYBOARD_REJECTED', 'STORYBOARD_FAILED', 'SCRIPT_FAILED', 'SCRIPT_REVISION_REQUESTED'],
};

export function jobActionAllowed(action: string, status?: string): boolean {
  return !!status && (JOB_ACTION_STATES[action] || []).includes(status);
}

export const WORKER_STATUS_LABELS: Record<string, string> = {
  ONLINE: 'У мережі', FREE: 'Готовий', BUSY: 'Зайнятий', DRAINING: 'Завершує роботу',
  UPDATING: 'Оновлюється', RECOVERING: 'Відновлюється', OFFLINE: 'Не в мережі',
  ERROR: 'Помилка', QUARANTINED: 'Ізольований', REVOKED: 'Відкликаний', SELF_TESTING: 'Самодіагностика',
  READY: 'Готовий',
};

export function workerStatusLabel(status?: string): string { return WORKER_STATUS_LABELS[status || ''] || status || 'Невідомо'; }

/** Runtime state of a Worker or module. */
export const RUNTIME_STATUS_LABELS: Record<string, string> = {
  READY: 'Готовий', ONLINE: 'Готовий', DEGRADED: 'Працює з проблемами', OFFLINE: 'Недоступний',
  PENDING_SELF_TEST: 'Очікує self-test', UPDATING: 'Оновлюється', REVOKED: 'Відкликаний',
  UNKNOWN: 'Невідомо',
};

export function runtimeStatusLabel(status?: string): string { return RUNTIME_STATUS_LABELS[status || ''] || 'Невідомо'; }

/** Update executor state (scripts/update-agent.py) and rolling update state (core/rolling_update.py). */
export const UPDATE_STATE_LABELS: Record<string, string> = {
  IDLE: 'Очікування', CHECKING: 'Перевірка', DOWNLOADING: 'Завантаження', UPDATING: 'Оновлення',
  RUNNING: 'Виконується', SUCCEEDED: 'Успішно', FAILED: 'Помилка', ROLLED_BACK: 'Відкочено',
  ROLLING_BACK: 'Відкат', ROLLBACK_FAILED: 'Відкат не вдався', AWAITING_PROMOTION: 'Очікує підтвердження',
  CANCELLED: 'Скасовано', PENDING: 'Очікує',
};

export function updateStateLabel(state?: string): string { return UPDATE_STATE_LABELS[state || ''] || state || '—'; }

/** Global system state (core/system_state.py). */
export const SYSTEM_STATE_LABELS: Record<string, string> = {
  NORMAL: 'Штатна робота', MAINTENANCE: 'Обслуговування', UPDATING: 'Оновлення',
  RECOVERING: 'Відновлення', READ_ONLY: 'Лише читання', EMERGENCY: 'Аварійний режим', DRAIN: 'Завершення задач',
};

export function systemStateLabel(state?: string): string { return SYSTEM_STATE_LABELS[state || ''] || state || '—'; }

export const TASK_TYPE_LABELS: Record<string, string> = {
  image: 'Зображення', video: 'Відео',
};

export function taskTypeLabel(value?: string): string { return TASK_TYPE_LABELS[value || ''] || value || '—'; }

export const CHANNEL_LABELS: Record<string, string> = {
  youtube: 'YouTube', tiktok: 'TikTok', instagram: 'Instagram',
  facebook: 'Facebook', threads: 'Threads', telegram: 'Telegram',
};

export function channelLabel(value?: string): string { return CHANNEL_LABELS[value || ''] || value || '—'; }

const IMAGE_TEMPLATE_LABELS: Record<string, string> = {
  'workflows/image/demo.json': 'Стандартний',
  'workflows/image/sdxl-9x16.json': 'Вертикальний 9:16',
  'workflows/image/sdxl-16x9.json': 'Горизонтальний 16:9',
  'workflows/image/hires-16x9.json': 'Горизонтальний 16:9, збільшений',
  'workflows/image/ip-adapter.json': 'За референсами персонажа',
  'workflows/image/ip-adapter-9x16.json': 'За референсами, вертикальний 9:16',
};

export function imageTemplateLabel(path?: string): string {
  return IMAGE_TEMPLATE_LABELS[path || ''] || path?.split('/').pop()?.replace(/\.json$/, '') || '—';
}

/** Why a module is not ready: failed checks, missing or stopped services, silent nodes (label is translated). */
export function runtimeProblems(evidence?: {
  nodes?: { live?: boolean }[];
  local?: { failed_checks?: string[]; services_missing?: string[]; services_unhealthy?: string[] } | null;
}): { label: string; detail: string }[] {
  const local = evidence?.local;
  const problems: { label: string; detail: string }[] = [];
  if (local?.failed_checks?.length) problems.push({ label: 'Не пройшли перевірки:', detail: local.failed_checks.join(', ') });
  if (local?.services_missing?.length) problems.push({ label: 'Не запущено служби:', detail: local.services_missing.join(', ') });
  if (local?.services_unhealthy?.length) problems.push({ label: 'Зупинено служби:', detail: local.services_unhealthy.join(', ') });
  const silent = (evidence?.nodes || []).filter(node => !node.live).length;
  if (silent) problems.push({ label: 'Вузлів без зв’язку або self-test:', detail: String(silent) });
  return problems;
}
