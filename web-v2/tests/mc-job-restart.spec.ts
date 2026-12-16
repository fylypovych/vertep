import { expect, test } from '@playwright/test';

test('MC jobs restarts a failed job only after confirmation', async ({ page }) => {
  const failed = { job_id: 'JP-22', topic: 'Збій рендеру', brand_id: 'brand-a',
    status: 'FAILED', priority: 1, created_at: '2026-12-15T10:00:00Z' };
  const queued = { ...failed, job_id: 'JP-23', topic: 'Уже в черзі', status: 'NEW' };
  let retried = 0;
  await page.route('**/api/**', route => {
    const { pathname } = new URL(route.request().url());
    switch (pathname) {
      case '/api/session': return route.fulfill({ json: { authenticated: true, user: 'operator',
        role: 'admin', brands: ['brand-a'] } });
      case '/api/status': return route.fulfill({ json: { system: { state: 'NORMAL' } } });
      case '/api/setup': return route.fulfill({ json: { configured: true, roles: {}, hardware: {} } });
      case '/api/modules/navigation': return route.fulfill({ json: { items: [] } });
      case '/api/jobs': return route.fulfill({ json: {
        items: [{ ...failed, status: retried ? 'NEW' : failed.status }, queued], total: 2, page: 1, per_page: 25,
      } });
      case '/api/jobs/JP-22/retry':
        expect(route.request().method()).toBe('POST');
        retried++;
        return route.fulfill({ json: { ...failed, status: 'NEW' } });
      default: return route.fulfill({ json: [] });
    }
  });
  await page.goto('/mc/jobs');
  const restart = page.getByRole('row').filter({ hasText: failed.topic }).getByTestId('list-restart-job');
  await expect(page.getByRole('row').filter({ hasText: queued.topic })).toBeVisible();
  await expect(page.getByRole('row').filter({ hasText: queued.topic }).getByTestId('list-restart-job')).toHaveCount(0);
  await restart.click();
  const dialog = page.locator('app-confirm-dialog');
  await dialog.getByRole('button', { name: 'Скасувати', exact: true }).click();
  expect(retried).toBe(0);
  await restart.click();
  await dialog.getByRole('button', { name: 'Підтвердити', exact: true }).click();
  await expect(restart).toHaveCount(0);
  expect(retried).toBe(1);
});
