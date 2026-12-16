import { expect, test } from '@playwright/test';

for (const role of ['admin', 'moderator']) {
  test(`MC Telegram settings: ${role} access and one management-bot panel`, async ({ page }) => {
    await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
    let privilegedReads = 0;
    const mutations: string[] = [];
    await page.route('**/api/**', route => {
      const { pathname } = new URL(route.request().url());
      const method = route.request().method();
      if (method !== 'GET') {
        mutations.push(method + ' ' + pathname);
        return route.fulfill({ status: 501, json: {} });
      }
      if (pathname === '/api/session') return route.fulfill({ json: {
        authenticated: true, user: 'fixture', role, brands: ['fixture-brand'],
      } });
      if (pathname === '/api/setup') return route.fulfill({ json: { configured: true, roles: {}, hardware: {} } });
      if (pathname === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
      if (pathname === '/api/modules/navigation') return route.fulfill({ json: { items: [] } });
      if (pathname === '/api/telegram/status') {
        privilegedReads++;
        return route.fulfill({ json: {
          configured: true, polling_enabled: true, bot_username: 'FixtureBot',
          admin_chat_ids: '444001', allowed_chat_ids: '444002',
        } });
      }
      if (pathname === '/api/telegram/bot-info') throw Error('unused bot-info call');
      if (pathname === '/api/settings/secrets') {
        privilegedReads++;
        return route.fulfill({ json: { secrets: { telegram_bot_token: true } } });
      }
      return route.fulfill({ json: [] });
    });
    await page.goto('/mc/settings?tab=telegram');
    const card = page.getByTestId('settings-telegram');
    if (role === 'moderator') {
      await expect(page).not.toHaveURL(/\/mc\/settings/);
      await expect(card).toHaveCount(0);
      expect(privilegedReads).toBe(0);
      expect(mutations).toEqual([]);
      return;
    }
    await expect(card.getByRole('heading', { name: 'VertepTelegramBot' })).toBeVisible();
    await expect(card.getByRole('heading', { name: 'Telegram-бот', exact: true })).toHaveCount(0);
    await expect(card.getByText('FixtureBot')).toBeVisible();
    await expect(card.getByText('Дозволені chat ID:', { exact: false })).toHaveCount(0);
    await expect(card.getByText('Адміністративні chat ID:', { exact: false })).toHaveCount(0);
    await expect(card.getByTestId('telegram-admin-chats-input')).toHaveValue('444001');
    await expect(card.getByTestId('telegram-allowed-chats-input')).toHaveValue('444002');
    await expect(card.getByTestId('telegram-access-save')).toBeEnabled();
    const token = card.getByTestId('telegram-bot-token');
    await expect(token.getByRole('button', { name: 'Видалити', exact: true })).toBeVisible();
    await token.getByRole('button', { name: 'Редагувати', exact: true }).click();
    const editor = token.locator('input[type=password]');
    await expect(editor).toBeVisible();
    await expect(editor).toHaveValue('');
    await token.getByRole('button', { name: 'Скасувати', exact: true }).click();
    expect(mutations).toEqual([]);
  });
}
