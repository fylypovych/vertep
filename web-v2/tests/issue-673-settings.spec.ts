import { expect, Page, test } from '@playwright/test';

async function mock(page: Page, replies: Record<string, unknown>) {
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin' } });
    if (path === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    return route.fulfill({ json: replies[path] ?? [] });
  });
}
const fits = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

test('integrations are grouped, filtered and lead to their own settings', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mock(page, {
    '/api/integrations': { ollama: { status: 'ONLINE', http_status: 200 }, comfyui: { status: 'OFFLINE' }, publisher: { youtube: { configured: true } } },
    '/api/settings/secrets': { secrets: { telegram_bot_token: true, smtp_password: false } },
    '/api/settings/providers': { matrix: { stt: { backend: 'faster-whisper', configured: false } } },
  });
  await page.goto('/mc/settings?tab=connection-status');
  await expect(page.getByTestId('integrations-group')).toHaveCount(3);
  await expect(page.getByTestId('service-status-telegram')).toContainText('Налаштовано');
  await expect(page.getByTestId('service-status-smtp')).toContainText('Не налаштовано');
  await expect(page.getByTestId('service-status-tts')).toContainText('Немає даних');
  await expect(page.getByTestId('service-status-telegram').getByRole('link')).toHaveAttribute('href', '/mc/settings?tab=telegram');
  await expect(page.getByTestId('service-status-channels').getByRole('link')).toHaveAttribute('href', '/mc/brands');
  expect(await fits(page)).toBe(true);
  await page.getByTestId('integrations-state').selectOption({ label: 'Потребують уваги' });
  await expect(page.locator('[data-testid^="service-status-"]')).toHaveCount(1);
  await expect(page.getByTestId('service-status-comfyui')).toBeVisible();
});

test('every certificate has a row and its own details', async ({ page }) => {
  await mock(page, {
    '/api/security/check': { ok: true, weak_or_missing: [], recommendation: '', checks: {
      secrets_store: { status: 'ok', detail: '' }, integrations: [], effective_config: {},
      certificates: {
        server_certificate: { present: true, status: 'ok', subject: 'CN=vertep', issuer: 'CN=vertep-ca', expires_at: '2027-01-31T10:00:00Z', days_remaining: 32 },
        node_ca: { present: true, status: 'expiring', subject: 'CN=nodes', days_remaining: 3 },
        server_key: { present: true, status: 'ok', sha256: 'a'.repeat(64) },
      } } },
    '/api/system/certificates': { status: 'HEALTHY' },
  });
  await page.goto('/mc/settings?tab=certificates');
  await expect(page.getByTestId('certificate-row-node_ca')).toContainText('3');
  await page.getByTestId('certificate-row-node_ca').getByRole('button').click();
  await expect(page.getByTestId('certificate-details')).toContainText('CN=nodes');
  await page.getByTestId('certificate-row-server_certificate').getByRole('button').click();
  await expect(page.getByTestId('certificate-details')).toHaveCount(1);
  await expect(page.getByTestId('certificate-details')).toContainText('CN=vertep-ca');
});

test('provider card joins the address, the model and the masked key', async ({ page }) => {
  await mock(page, { '/api/settings/providers': { matrix: { llm: { backend: 'openai', options: ['ollama', 'openai'], configured: true,
    connection: { endpoint: 'https://ai.example', model: 'model-x', key_required: true, key_set: true } } } } });
  await page.goto('/mc/settings?tab=providers');
  const connection = page.getByTestId('provider-connection-llm');
  await expect(connection).toContainText('https://ai.example');
  await expect(connection).toContainText('model-x');
  await expect(connection).toContainText('••••••••');
});

test('journal draws loaded records along time and marks errors', async ({ page }) => {
  await mock(page, { '/api/logs': [
    { level: 'ERROR', message: 'last', logger: 'CORE', timestamp: '2026-12-15T12:00:00Z' },
    { level: 'INFO', message: 'first', logger: 'CORE', timestamp: '2026-12-15T10:00:00Z' },
  ] });
  await page.goto('/mc/logs');
  const bars = page.getByTestId('logs-timeline').locator('[title]');
  await expect(bars).toHaveCount(30);
  await expect(bars.last()).toHaveAttribute('title', /· 1 · ERROR 1$/);
  await expect(bars.first()).toHaveAttribute('title', /· 1$/);
});
