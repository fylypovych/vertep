import { test, expect } from '@playwright/test';

function mockApi(page: any, update: () => Record<string, unknown>, onCheck = () => {}) {
  return page.route('**/api/**', async (route: any) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/session')) return route.fulfill({ json: { authenticated: true, username: 'admin', user: 'admin', role: 'admin' } });
    if (path.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL', reason: null }, version: '0' } });
    if (path.endsWith('/system/update/check')) { onCheck(); return route.fulfill({ json: { state: 'PENDING' } }); }
    if (path.endsWith('/system/update')) return route.fulfill({ json: update() });
    if (path.endsWith('/settings/publishing')) return route.fulfill({ json: { public_url: 'https://vertep.example.com' } });
    if (path.endsWith('/settings/secrets')) return route.fulfill({ json: { secrets: { money_printer_token: true, telegram_bot_token: true } } });
    return route.fulfill({ json: {} });
  });
}

const base = { current_version: '1', phase: 'NORMAL', progress: 0, message: '', log: [] };

test('показує прогрес завантаження образу окремо від загального прогресу', async ({ page }) => {
  const activity = {
    step: 'Downloading',
    subject: 'ghcr.io/fylypovych/vertep-comfyui:0.0.5.34',
    layer_percent: 32,
    layer_bytes: 128 * 1048576,
    layer_total_bytes: 400 * 1048576,
  };
  await mockApi(page, () => ({
    ...base, state: 'RUNNING', phase: 'RESTARTING', progress: 80, activity,
    updated_at: '2026-12-11T15:32:03Z',
  }));
  await page.goto('/settings?tab=update');
  await expect(page.getByTestId('update-progress').getByRole('progressbar')).toHaveAttribute('aria-valuenow', '80');
  const stage = page.getByTestId('update-stage');
  await expect(stage).toContainText('Завантаження шару образу');
  await expect(stage).toContainText(activity.subject);
  await expect(stage).toContainText('Шар 32% (128 / 400 MiB)');
  activity.layer_percent = 50;
  activity.layer_bytes = 200 * 1048576;
  await expect(stage).toContainText('Шар 50% (200 / 400 MiB)', { timeout: 10000 });
});

test('ОНОВИТИ активна лише після успішної перевірки з новим релізом', async ({ page }) => {
  let status: Record<string, unknown> = { ...base, state: 'IDLE', available_version: '2', update_available: true };
  let checks = 0;
  await mockApi(page, () => status, () => { checks++; status = { ...base, action: 'check', state: 'SUCCEEDED', available_version: '2', update_available: true }; });
  await page.goto('/settings?tab=update');
  await expect(page.getByTestId('update-install')).toBeDisabled({ timeout: 20000 });
  await page.getByTestId('update-check').click();
  await expect(page.getByTestId('update-install')).toBeEnabled();
  expect(checks).toBe(1);
});

test('ОНОВИТИ лишається неактивною, якщо нового релізу немає або перевірка впала', async ({ page }) => {
  let status: Record<string, unknown> = { ...base, action: 'check', state: 'SUCCEEDED', update_available: false };
  await mockApi(page, () => status);
  await page.goto('/settings?tab=update');
  await expect(page.getByTestId('update-install')).toBeDisabled({ timeout: 20000 });
  status = { ...base, action: 'check', state: 'FAILED', update_available: true };
  await page.reload();
  await expect(page.getByTestId('update-install')).toBeDisabled({ timeout: 20000 });
});

test('англійською кнопка називається UPDATE', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('vertep_language', 'en'));
  await mockApi(page, () => ({ ...base, state: 'IDLE' }));
  await page.goto('/settings?tab=update');
  await expect(page.getByTestId('update-install')).toHaveText('UPDATE', { timeout: 20000 });
  await expect(page.getByTestId('update-check')).toHaveText('Check for updates');
});

test('у «Публікації» лише адреса та посилання на бренди, сервісні ключі — плитками у «Ключах інтеграцій», бот — у «Telegram-бот»', async ({ page }) => {
  await mockApi(page, () => ({}));
  await page.goto('/settings?tab=publishing');
  await expect(page.getByTestId('publishing-brands-hint')).toContainText('Бренди → Канали', { timeout: 20000 });
  await expect(page.getByTestId('publishing-public-url')).toBeVisible();
  await expect(page.getByTestId('secret-group-youtube')).toHaveCount(0);
  await page.goto('/settings?tab=secrets');
  const moneyprinter = page.getByTestId('secret-group-moneyprinter');
  await expect(moneyprinter).toContainText('MoneyPrinterTurbo', { timeout: 20000 });
  await expect(moneyprinter).toContainText('money_printer_token');
  await expect(moneyprinter).toContainText('1/1');
  await page.goto('/settings?tab=telegram');
  await expect(page.getByTestId('secret-group-telegram')).toContainText('telegram_bot_token', { timeout: 20000 });
});
