import { expect, test } from '@playwright/test';
import { activeModules } from './module-menu';

test('MC character cards use readable green and red statuses in the dark theme', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('vertep_mc_theme', 'void'));
  await page.route('**/*', route => {
    const { hostname } = new URL(route.request().url());
    return ['localhost', '127.0.0.1'].includes(hostname) ? route.continue() : route.abort();
  });
  await page.route('**/api/**', route => {
    const { pathname } = new URL(route.request().url());
    if (pathname.endsWith('/session')) {
      return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin', brands: null } });
    }
    if (pathname === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (pathname === '/api/modules/characters/v1/characters') {
      return route.fulfill({ json: [
        { id: 'active', name: 'Активний персонаж', enabled: true },
        { id: 'inactive', name: 'Неактивний персонаж', enabled: true, active: false },
      ] });
    }
    return route.fulfill({ json: [] });
  });
  await activeModules(page);
  await page.goto('/mc/characters');
  const active = page.getByTestId('character-card-active').getByTestId('character-card-status');
  const inactive = page.getByTestId('character-card-inactive').getByTestId('character-card-status');
  await expect(active).toHaveText('Активний');
  await expect(active).toHaveCSS('background-color', 'rgb(220, 252, 231)');
  await expect(active).toHaveCSS('color', 'rgb(20, 83, 45)');
  await expect(inactive).toHaveText('Неактивний');
  await expect(inactive).toHaveCSS('background-color', 'rgb(254, 226, 226)');
  await expect(inactive).toHaveCSS('color', 'rgb(127, 29, 29)');
});
