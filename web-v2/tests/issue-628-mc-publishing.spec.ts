import { expect, test, type Page } from '@playwright/test';

async function mockSettings(page: Page, state: 'NORMAL' | 'READ_ONLY') {
  const saves: unknown[] = [];
  await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
  await page.route('**/api/**', route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (path === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'fixture', role: 'admin' } });
    if (path === '/api/status') return route.fulfill({ json: { system: { state } } });
    if (path === '/api/settings/publishing') {
      if (request.method() === 'GET') return route.fulfill({ json: { public_url: 'https://before.example' } });
      const body = request.postDataJSON();
      saves.push({ method: request.method(), body });
      if (body.public_url === 'http://internal') {
        return route.fulfill({ status: 400, json: { detail: 'Публічна адреса має мати вигляд https://домен' } });
      }
      return route.fulfill({ json: { public_url: 'https://after.example' } });
    }
    if (path.endsWith('/logo')) return route.fulfill({ status: 404 });
    return route.fulfill({ json: [] });
  });
  return saves;
}

for (const width of [1280, 390]) for (const theme of ['void', 'light']) {
  test(`native MC publishing settings · ${theme} ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.addInitScript(activeTheme => {
      localStorage.setItem('vertep_ui_version', 'mc');
      localStorage.setItem('vertep_mc_theme', activeTheme);
    }, theme);
    const saves = await mockSettings(page, 'NORMAL');
    await page.goto('/mc/settings?tab=publishing');
    const section = page.locator('app-mc-settings-publishing').getByTestId('settings-publishing');
    await expect(section).toBeVisible();
    await expect(page.locator('app-settings-publishing')).toHaveCount(0);
    await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', theme);
    await expect(section.getByTestId('publishing-brands-hint').getByRole('link')).toHaveAttribute('href', '/mc/brands');
    const input = section.getByTestId('publishing-public-url');
    await expect(input).toHaveValue('https://before.example');
    await input.fill('http://internal');
    await section.getByTestId('publishing-save').click();
    await expect(section.getByRole('alert')).toContainText('https://домен');
    await expect(input).toHaveValue('http://internal');
    await input.fill('https://after.example');
    await section.getByTestId('publishing-save').click();
    await expect.poll(() => saves).toEqual([
      { method: 'PUT', body: { public_url: 'http://internal' } },
      { method: 'PUT', body: { public_url: 'https://after.example' } },
    ]);
    await expect(section.getByRole('alert')).toHaveCount(0);
    await expect(input).toHaveValue('https://after.example');
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  });
}

test('native MC publishing settings stay read-only under the CORE policy', async ({ page }) => {
  const saves = await mockSettings(page, 'READ_ONLY');
  await page.goto('/mc/settings?tab=publishing');
  const section = page.locator('app-mc-settings-publishing').getByTestId('settings-publishing');
  await expect(section.getByTestId('publishing-public-url')).toHaveValue('https://before.example');
  await expect(section.getByTestId('publishing-public-url')).toBeDisabled();
  await expect(section.getByTestId('publishing-save')).toBeDisabled();
  expect(saves).toEqual([]);
});
