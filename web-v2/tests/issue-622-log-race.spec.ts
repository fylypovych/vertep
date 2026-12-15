import { expect, test } from '@playwright/test';

for (const path of ['/logs', '/mc/logs']) {
  test(`${path}: a previous pagination response cannot replace filtered results`, async ({ page }) => {
    await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
    await page.route('**/api/**', route => {
      const endpoint = new URL(route.request().url()).pathname;
      if (endpoint.endsWith('/session')) return route.fulfill({ json: { authenticated: true, user: 'fixture', role: 'admin' } });
      if (endpoint.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL' } } });
      if (endpoint.endsWith('/setup')) return route.fulfill({ json: { configured: true } });
      if (endpoint.endsWith('/modules/navigation')) return route.fulfill({ json: { items: [] } });
      return route.fulfill({ json: [] });
    });
    let unblock!: () => void;
    const slow = new Promise<void>(resolve => { unblock = resolve; });
    let completed!: () => void;
    const responseAttempted = new Promise<void>(resolve => { completed = resolve; });
    const row = { timestamp: '2026-12-15T12:00:00Z', logger: 'fixture', level: 'INFO' };
    await page.route('**/api/logs*', async route => {
      const query = new URL(route.request().url()).searchParams;
      if (query.has('before')) {
        await slow;
        await route.fulfill({ json: [{ ...row, cursor: 'older', message: 'obsolete pagination' }] }).catch(() => {});
        completed();
        return;
      }
      if (query.get('level') === 'ERROR') {
        await route.fulfill({ json: [{ ...row, level: 'ERROR', cursor: 'fresh', message: 'current filtered result' }] });
        return;
      }
      await route.fulfill({ json: Array.from({ length: 200 }, (_, id) => ({
        ...row, cursor: `initial-${id}`, message: `initial row ${id}`,
      })) });
    });
    await page.goto(path);
    const request = page.waitForRequest(req => new URL(req.url()).searchParams.has('before'));
    await page.getByTestId('logs-load-older').click();
    await request;
    await page.locator('select[name=level]').selectOption('ERROR');
    await page.locator('.logs-filters button[type=submit]').click();
    await expect(page.getByText('current filtered result')).toBeVisible();
    unblock();
    await responseAttempted;
    await expect(page.getByText('initial row 0')).toHaveCount(0);
    await expect(page.getByText('obsolete pagination')).toHaveCount(0);
  });
}
