import { test, expect } from '@playwright/test';

const SOCIAL = ['youtube_client_id', 'youtube_client_secret', 'youtube_access_token', 'youtube_refresh_token', 'facebook_access_token',
  'instagram_client_id', 'instagram_client_secret', 'instagram_access_token', 'instagram_refresh_token',
  'threads_client_id', 'threads_client_secret', 'threads_access_token', 'threads_refresh_token',
  'tiktok_client_id', 'tiktok_client_secret', 'tiktok_access_token', 'tiktok_refresh_token',
  'telegram_publisher_bot_token'];
const SERVICE = ['telegram_bot_token', 'money_printer_token', 'external_ai_api_key', 'smtp_password'];

function mockApi(page: any, store: Record<string, string>, writes: { method: string; name: string; body?: any }[]) {
  return page.route('**/api/**', async (route: any) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const method = request.method();
    if (path.endsWith('/session')) return route.fulfill({ json: { authenticated: true, username: 'admin', user: 'admin', role: 'admin' } });
    if (path.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL', reason: null }, version: '0' } });
    // The store answers only saved/not saved, as the real API does: values never come back.
    if (path.endsWith('/settings/secrets') && method === 'GET') {
      return route.fulfill({ json: { secrets: Object.fromEntries([...SOCIAL, ...SERVICE].map(name => [name, !!store[name]])) } });
    }
    const secret = path.match(/\/settings\/secrets\/([^/]+)$/);
    if (secret) {
      const name = decodeURIComponent(secret[1]);
      if (method === 'PUT') { store[name] = JSON.parse(request.postData() || '{}').value; writes.push({ method, name }); }
      if (method === 'DELETE') { delete store[name]; writes.push({ method, name }); }
      return route.fulfill({ json: { secrets: {} } });
    }
    if (path.endsWith('/settings/publishing')) return route.fulfill({ json: { public_url: 'https://vertep.example.com' } });
    return route.fulfill({ json: method === 'GET' ? [] : {} });
  });
}

test('у «Публікації» немає спільних облікових даних соцмереж, сервісні ключі — у «Ключах інтеграцій», бот керування — у «Telegram-бот»', async ({ page }) => {
  const store: Record<string, string> = { telegram_bot_token: 'old-bot', youtube_refresh_token: 'old-refresh' };
  const writes: { method: string; name: string }[] = [];
  await mockApi(page, store, writes);

  await page.goto('/settings?tab=publishing');
  const credentials = page.getByTestId('settings-publishing');
  await expect(credentials.getByTestId('publishing-brands-hint')).toContainText('Бренди → Канали', { timeout: 20000 });
  await expect(credentials.getByTestId('publishing-public-url')).toHaveValue('https://vertep.example.com');
  for (const name of SOCIAL) await expect(credentials).not.toContainText(name);
  for (const platform of ['youtube', 'facebook', 'instagram', 'threads', 'tiktok', 'telegram-publishing']) {
    await expect(credentials.getByTestId(`secret-group-${platform}`)).toHaveCount(0);
  }

  await page.goto('/settings?tab=secrets');
  const keys = page.getByTestId('settings-secrets');
  await expect(keys.getByRole('heading', { name: 'Ключі інтеграцій' })).toBeVisible();
  for (const name of SERVICE.filter(item => item !== 'telegram_bot_token')) await expect(keys).toContainText(name);
  const groupsText = (await keys.locator('[data-testid^="secret-group-"]').allInnerTexts()).join('\n');
  for (const name of SOCIAL) expect(groupsText).not.toContain(name);
  // The management bot's token lives with its status in «Telegram-бот»; channels in «Бренди → Канали».
  await expect(keys).not.toContainText('telegram_bot_token');
  await expect(keys.getByTestId('secrets-publishing-moved')).toHaveCount(0);
  await expect(keys).toContainText(/Бренди (?:→|->) Канали/);

  // Editing in the secrets tab writes through the existing secret API, no other value is touched.
  const ai = keys.getByTestId('secret-group-ai');
  await ai.getByText('external_ai_api_key').locator('xpath=ancestor::div[contains(@class,"border-t")][1]')
    .getByRole('button', { name: 'Редагувати' }).click();
  await ai.locator('#secret-external_ai_api_key').fill('new-ai-key');
  await ai.getByRole('button', { name: 'Зберегти' }).click();
  await expect(ai).toContainText('1/1');
  await expect(ai).toContainText('Збережено');
  expect(writes).toEqual([{ method: 'PUT', name: 'external_ai_api_key' }]);
  expect(store).toEqual({ telegram_bot_token: 'old-bot', youtube_refresh_token: 'old-refresh', external_ai_api_key: 'new-ai-key' });
  // Saved values are never rendered.
  const html = await page.content();
  for (const value of ['old-bot', 'old-refresh', 'new-ai-key']) expect(html).not.toContain(value);

  await page.goto('/settings?tab=telegram');
  await expect(page.getByTestId('secret-group-telegram')).toContainText('Збережено');
  await expect(page.getByTestId('settings-telegram')).toContainText('Бренди → Канали');
});

test('старе посилання tab=secrets відкриває «Ключі інтеграцій»; англійська локаль', async ({ page }) => {
  await mockApi(page, {}, []);
  await page.addInitScript(() => localStorage.setItem('vertep_language', 'en'));
  await page.goto('/settings?tab=secrets');
  await expect(page.getByTestId('settings-secrets').getByRole('heading', { name: 'Integration keys' })).toBeVisible({ timeout: 20000 });
  await expect(page.getByTestId('settings-secrets')).toContainText(/Brands (?:→|->) Channels/);
  await page.goto('/settings?tab=publishing');
  const publishing = page.getByTestId('settings-publishing');
  await expect(publishing).toContainText('Public Vertep address', { timeout: 20000 });
  await expect(publishing).toContainText('Brands → Channels');
  await expect(publishing).not.toContainText('Shared platform credentials (fallback)');
  await expect(publishing.getByTestId('secret-group-telegram-publishing')).toHaveCount(0);
  await page.goto('/settings?tab=telegram');
  await expect(page.getByTestId('settings-telegram')).toContainText('It does not publish to channels: publication channels are set in «Brands → Channels».', { timeout: 20000 });
});

test('статус Telegram-бота в інтеграціях v3 має колір відповідно до налаштування', async ({ page }) => {
  let configured = false;
  await mockApi(page, {}, []);
  await page.route('**/api/telegram/status', route => route.fulfill({ json: { configured } }));
  await page.goto('/mc/settings?tab=telegram');
  const telegram = page.getByTestId('settings-telegram');
  await expect(telegram.getByText('Не налаштовано', { exact: true })).toHaveClass(/text-destructive/);

  configured = true;
  await page.reload();
  await expect(telegram.getByText('Налаштовано', { exact: true })).toHaveClass(/text-success/);
});

test('у ключах Mission Control немає підказки про публікацію, форми залишаються', async ({ page }) => {
  await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
  const writes: { method: string; name: string }[] = [];
  await mockApi(page, {}, writes);
  await page.route('**/api/setup', route => route.fulfill({ json: { configured: true } }));
  await page.goto('/mc/settings?tab=secrets');
  const keys = page.getByTestId('settings-secrets');
  await expect(keys.getByRole('heading', { name: 'Ключі інтеграцій' })).toBeVisible();
  await expect(keys.getByTestId('secrets-publishing-moved')).toHaveCount(0);
  await expect(keys.getByTestId('secret-group-ai')).toBeVisible();
  await expect(keys.locator('#new-secret-value')).toHaveAttribute('type', 'password');
  expect(writes).toEqual([]);
});
