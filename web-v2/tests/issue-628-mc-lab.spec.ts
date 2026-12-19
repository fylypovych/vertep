import { expect, test } from '@playwright/test';

test('MC LAB settings uses native tokens and the existing connection API', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 900 });
  await page.addInitScript(() => {
    localStorage.setItem('vertep_ui_version', 'mc');
    localStorage.setItem('vertep_mc_theme', 'void');
  });
  await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
  const writes: [string, string, unknown][] = [];
  let connected = false;
  let mode = 'NORMAL';
  let panel = 'https://lab.invalid';
  await page.route('**/api/**', route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const method = request.method();
    if (method !== 'GET') writes.push([method, path, request.postDataJSON()]);
    if (path === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'fixture', role: 'admin' } });
    if (path === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (path === '/api/status') return route.fulfill({ json: { system: { state: mode } } });
    if (path === '/api/settings/lab-panel') {
      if (method === 'PUT') panel = request.postDataJSON().url;
      return route.fulfill({ json: { url: panel } });
    }
    if (path === '/api/lab/connection-token' && method === 'POST') {
      return route.fulfill({ json: { token: 'fixture-once', core_certificate_sha256: 'fixture-core-pin' } });
    }
    if (path === '/api/lab/connection') {
      if (method === 'DELETE') connected = false;
      return route.fulfill({ json: { connected, panel_url: connected ? panel : null } });
    }
    return route.fulfill({ json: {} });
  });

  await page.goto('/mc/settings?tab=lab');
  const box = page.locator('app-mc-lab-connection').getByTestId('lab-panel');
  await expect(box.getByRole('heading', { name: 'Лабораторія (LAB)' })).toBeVisible();
  await expect(page.locator('app-lab-connection')).toHaveCount(0);
  await expect(box.getByTestId('lab-panel-url')).toHaveValue('https://lab.invalid');
  await expect(box.getByTestId('lab-panel-url')).toBeEnabled();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await box.getByTestId('lab-panel-url').fill('https://new-lab.invalid');
  await box.getByTestId('lab-panel-save').click();
  await expect.poll(() => panel).toBe('https://new-lab.invalid');

  await box.getByTestId('lab-connect').click();
  await expect(box.getByTestId('lab-connect-command')).toContainText('fixture-once');
  connected = true;
  await box.getByRole('button', { name: 'Перевірити підключення LAB' }).click();
  await expect(box.getByTestId('lab-connected')).toContainText('https://new-lab.invalid');
  await expect(box.getByTestId('lab-connect-command')).toHaveCount(0);

  await box.getByTestId('lab-disconnect').click();
  await expect(box.getByTestId('lab-connect')).toBeVisible();
  expect(writes).toEqual([
    ['PUT', '/api/settings/lab-panel', { url: 'https://new-lab.invalid' }],
    ['POST', '/api/lab/connection-token', {}],
    ['DELETE', '/api/lab/connection', null],
  ]);

  mode = 'READ_ONLY';
  await page.reload();
  await expect(box.getByTestId('lab-panel-save')).toBeDisabled();
  await expect(box.getByTestId('lab-connect')).toBeDisabled();
});
