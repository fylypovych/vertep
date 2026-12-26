import { test, expect } from '@playwright/test';

async function mockCommon(page: import('@playwright/test').Page, alerts: () => unknown) {
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin' } });
    if (path === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path === '/api/alerts/7/acknowledge') return route.fulfill({ json: { state: 'acknowledged' } });
    if (path === '/api/logs') {
      expect(url.searchParams.get('include_alerts')).toBe('true');
      const value = alerts();
      if (value instanceof Error) return route.fulfill({ status: 500, json: { detail: 'boom' } });
      const level = url.searchParams.get('level');
      return route.fulfill({ json: (value as { level: string }[]).filter(entry => !level || level === entry.level) });
    }
    return route.fulfill({ json: [] });
  });
}

test('Алерти: порожній стан, помилка та підтвердження firing-алерту', async ({ page }) => {
  let body: unknown = [];
  await mockCommon(page, () => body);

  await page.goto('/mc/logs');
  await expect(page).toHaveURL(/\/mc\/logs$/);
  await expect(page.getByTestId('empty-state')).toBeVisible();

  // Failure surfaces as a firing alert bound to the node entity.
  body = [
    { alert_id: '7', level: 'ERROR', alert_type: 'WORKER_OFFLINE', node_name: 'gpu-1', alert_state: 'firing', message: 'node down' },
    { level: 'INFO', message: 'ordinary log' },
  ];
  await page.locator('select[name="level"]').selectOption('ERROR');
  await page.getByRole('button', { name: 'Оновити' }).click();
  await expect(page.locator('[title="WORKER_OFFLINE"]')).toBeVisible();
  await expect(page.getByText('gpu-1').first()).toBeVisible();
  await expect(page.getByText('ordinary log')).toHaveCount(0);

  const ackCalls: string[] = [];
  page.on('request', req => { if (req.url().includes('/acknowledge')) ackCalls.push(req.url()); });

  await page.getByTestId('alert-ack-7').click();
  await expect(page.getByTestId('alert-ack-7')).toHaveCount(0);
  await expect(page.getByText(/підтверджене/)).toBeVisible();
  expect(ackCalls.some(url => url.includes('/api/alerts/7/acknowledge'))).toBe(true);

  // Backend error surfaces the error state with a retry action.
  body = new Error('down');
  await page.getByRole('button', { name: 'Оновити' }).click();
  await expect(page.getByTestId('error-state')).toBeVisible();
});
