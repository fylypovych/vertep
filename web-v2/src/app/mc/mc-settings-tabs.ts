export interface McSection {
  label: string;
  group: 'system' | 'settings';
  iconPath: string;
  pages: { id: string; label: string }[];
}

/** Admin sections of the MC sidebar; each page is one `/mc/settings?tab=<id>` screen. */
export const MC_SECTIONS: McSection[] = [
  {
    label: 'Налаштування', group: 'settings',
    iconPath: 'M12 6V4m0 2a2 2 0 100 4m0-4a2 2 0 110 4m-6 8a2 2 0 100-4m0 4a2 2 0 110-4m0-6V4',
    pages: [{ id: 'overview', label: 'Системні параметри' }, { id: 'system-info', label: 'Системний стан' }],
  },
  {
    label: 'Оновлення', group: 'system',
    iconPath: 'M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15',
    pages: [
      { id: 'update', label: 'Система й модулі' },
      { id: 'rolling-update', label: 'Вузли поетапно' },
    ],
  },
  {
    label: 'Резервні копії', group: 'system',
    iconPath: 'M5 8h14M5 8a2 2 0 110-4h14a2 2 0 110 4M5 8v10a2 2 0 002 2h10a2 2 0 002-2V8m-9 4h4',
    pages: [{ id: 'backup', label: 'Резервні копії' }],
  },
  {
    label: 'Обслуговування', group: 'system',
    iconPath: 'M13 10V3L4 14h7v7l9-11h-7z',
    pages: [
      { id: 'self-test', label: 'Самоперевірка' },
      { id: 'cleanup', label: 'Очищення' },
      { id: 'restart', label: 'Перезапуск CORE' },
      { id: 'module-archives', label: 'Архіви й аудит модулів' },
    ],
  },
  {
    label: 'Загальне', group: 'settings',
    iconPath: 'M12 6V4m0 2a2 2 0 100 4m0-4a2 2 0 110 4m-6 8a2 2 0 100-4m0 4a2 2 0 110-4m0 4v2m0-6V4m6 6v10m6-2a2 2 0 100-4m0 4a2 2 0 110-4m0 4v2m0-6V4',
    pages: [
      { id: 'publishing', label: 'Публікація' },
      { id: 'request-limit', label: 'Ліміти розміру' },
      { id: 'share', label: 'Спільна тека' },
      { id: 'branding', label: 'Брендинг' },
    ],
  },
  {
    label: 'Конвеєр', group: 'settings',
    iconPath: 'M15 10l4.553-2.276A1 1 0 0121 8.618v6.764a1 1 0 01-1.447.894L15 14M5 18h8a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z',
    pages: [
      { id: 'providers', label: 'Провайдери' },
      { id: 'video-engine', label: 'Рушій відеогенерації' },
      { id: 'workflow-mode', label: 'Режим workflow' },
    ],
  },
  {
    label: 'Моделі', group: 'settings',
    iconPath: 'M19.428 15.428a2 2 0 00-1.022-.547l-2.387-.477a6 6 0 00-3.86.517l-.318.158a6 6 0 01-3.86.517L6.05 15.21a2 2 0 00-1.806.547M8 4h8l-1 1v5.172a2 2 0 00.586 1.414l5 5c1.26 1.26.367 3.414-1.415 3.414H4.828c-1.782 0-2.674-2.154-1.414-3.414l5-5A2 2 0 009 10.172V5L8 4z',
    pages: [
      { id: 'models', label: 'Ollama' },
      { id: 'comfyui', label: 'ComfyUI' },
      { id: 'voice', label: 'Перевірка голосу' },
    ],
  },
  {
    label: 'Розподіл задач', group: 'settings',
    iconPath: 'M8 7h12m0 0l-4-4m4 4l-4 4m0 6H4m0 0l4 4m-4-4l4-4',
    pages: [
      { id: 'dispatch', label: 'Політика' },
      { id: 'bindings', label: 'Прив’язка до вузлів' },
      { id: 'lab', label: 'Підключення лабораторії' },
    ],
  },
  {
    label: 'Інтеграції', group: 'settings',
    iconPath: 'M15 7a2 2 0 012 2m4 0a6 6 0 01-7.743 5.743L11 17H9v2H7v2H4a1 1 0 01-1-1v-2.586a1 1 0 01.293-.707l5.964-5.964A6 6 0 1121 9z',
    pages: [
      { id: 'connection-status', label: 'Стан підключень' },
      { id: 'telegram', label: 'Telegram-бот' },
      { id: 'secrets', label: 'Ключі' },
    ],
  },
  {
    label: 'Доступ', group: 'settings',
    iconPath: 'M9 12l2 2 4-4m5.618-4.016A11.955 11.955 0 0112 2.944a11.955 11.955 0 01-8.618 3.04A12.02 12.02 0 003 9c0 5.591 3.824 10.29 9 11.622 5.176-1.332 9-6.03 9-11.622 0-1.042-.133-2.052-.382-3.016z',
    pages: [
      { id: 'users', label: 'Користувачі' },
      { id: 'security', label: 'Безпека' },
      { id: 'certificates', label: 'Сертифікати' },
    ],
  },
];

/** Section ids of earlier panels and links -> the page that holds their first block now. */
const OLD_TABS: Record<string, string> = {
  system: 'publishing',
  general: 'publishing',
  pipeline: 'providers',
  integrations: 'telegram',
  access: 'users',
  maintenance: 'update',
  'module-updates': 'update',
};

export function mcSettingsPage(tab?: string | null, fragment?: string | null): string {
  if (tab === 'models' && fragment === 'comfyui-checkpoint') return 'comfyui';
  const id = OLD_TABS[tab ?? ''] ?? tab ?? '';
  return MC_SECTIONS.some(section => section.pages.some(page => page.id === id)) ? id : 'publishing';
}
