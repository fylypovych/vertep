import { expect, test } from '@playwright/test';

const admin = { user: 'fixture-admin', role: 'admin', brands: null, display_name: '', email: '', editable: false };
const moderator = { user: 'fixture-moderator', role: 'moderator', brands: ['fixture-a'], display_name: '', email: '', editable: true };

for (const width of [1280, 390]) for (const theme of ['void', 'light']) {
  test(`native MC users preserve authorized brand editing at ${width}px (${theme})`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.addInitScript(activeTheme => {
      localStorage.setItem('vertep_ui_version', 'mc');
      localStorage.setItem('vertep_mc_theme', activeTheme);
    }, theme);
    await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
    const writes: unknown[] = [];
    await page.route('**/api/**', route => {
      const request = route.request();
      const { pathname } = new URL(request.url());
      if (request.method() !== 'GET' && request.method() !== 'HEAD') {
        expect([request.method(), pathname]).toEqual(['PUT', '/api/settings/users/fixture-moderator']);
        writes.push(request.postDataJSON());
        return route.fulfill({ json: { ...moderator, brands: ['fixture-a', 'fixture-b'] } });
      }
      if (pathname === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'fixture-admin', role: 'admin', brands: null } });
      if (pathname === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
      if (pathname === '/api/setup') return route.fulfill({ json: { configured: true } });
      if (pathname === '/api/modules/navigation') return route.fulfill({ json: { items: [] } });
      if (pathname === '/api/settings/users') return route.fulfill({ json: { users: [admin, moderator] } });
      if (pathname === '/api/brands') return route.fulfill({ json: [
        { id: 'fixture-a', name: 'Бренд А' }, { id: 'fixture-b', name: 'Бренд Б' },
      ] });
      return route.fulfill({ json: [] });
    });

    await page.goto('/mc/settings?tab=users');
    await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', theme);
    const users = page.locator('app-mc-settings-users').getByTestId('settings-users');
    await expect(users.getByTestId('user-fixture-admin').getByRole('button')).toHaveCount(0);
    await expect(page.locator('app-settings-users')).toHaveCount(0);
    const row = users.getByTestId('user-fixture-moderator');
    await expect(row).toContainText('Бренд А');
    await row.getByRole('button', { name: 'Редагувати', exact: true }).click();
    await expect(users.getByTestId('user-role-fixture-moderator')).toHaveValue('moderator');
    await expect(users.getByTestId('user-brand-fixture-moderator-fixture-a')).toBeChecked();
    await users.getByTestId('user-brand-fixture-moderator-fixture-b').check();
    await users.getByTestId('user-edit-save').click();
    await expect(row).toContainText('Бренд Б');
    expect(writes).toEqual([{ role: 'moderator', brands: ['fixture-a', 'fixture-b'] }]);
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  });
}
