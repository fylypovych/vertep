import { expect, test } from '@playwright/test';

test('a late answer of an earlier request does not hide the failure of the newest one', async ({ page }) => {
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
  let requests = 0;
  await page.route('**/api/alerts*', async route => {
    if (++requests > 1) return route.abort();
    await slow;
    return route.fulfill({ json: [] });
  });
  const alerts = page.getByTestId('alerts-page');
  await page.goto('/v3/monitor?tab=alerts');
  await expect(alerts.locator('app-loading-state')).toBeVisible();
  await alerts.getByRole('button', { name: 'Оновити', exact: true }).click();
  await expect(alerts.locator('app-error-state')).toBeVisible();
  const late = page.waitForResponse('**/api/alerts*');
  unblock();
  await late;
  await page.waitForTimeout(200);
  await expect(alerts.locator('app-error-state')).toBeVisible();
});
