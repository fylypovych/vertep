import { test, expect } from '@playwright/test';

test('Меню та вкладки перемикають список і виконання без подвійного виділення', async ({ page }) => {
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin' } });
    if (path === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (path === '/api/modules/navigation') return route.fulfill({ json: { items: [] } });
    if (path === '/api/queue' || path === '/api/tasks/queue') return route.fulfill({ json: { ready: [], inflight: [], dead_letter: [] } });
    return route.fulfill({ json: [] });
  });
  await page.goto('/mc/jobs');
  const nav = page.locator('#mc-navigation');
  const jobs = nav.getByRole('link', { name: 'Усі завдання', exact: true });
  const queue = nav.getByRole('link', { name: 'Черга виконання', exact: true });
  await expect(jobs).toHaveAttribute('aria-current', 'page');
  await queue.click();
  await expect(page).toHaveURL(/\/queue$/);
  await expect(page.getByTestId('queue-page')).toBeVisible();
  await expect(queue).toHaveAttribute('aria-current', 'page');
  await expect(jobs).not.toHaveAttribute('aria-current', 'page');
  await jobs.click();
  await expect(page).toHaveURL(/\/jobs$/);
  await expect(page.getByTestId('queue-page')).toHaveCount(0);
  await page.getByTestId('jobs-page').getByRole('link', { name: 'Черга виконання', exact: true }).click();
  await expect(page).toHaveURL(/\/queue$/);
  await expect(page.getByTestId('queue-page')).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(/\/jobs$/);
  await expect(page.getByTestId('queue-page')).toHaveCount(0);
});
