import { expect, test } from '@playwright/test';

test('MC queue localizes the headings, task names, and error summary without a reload', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('vertep_language', 'uk'));
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/session')) {
      return route.fulfill({ json: { authenticated: true, user: 'reader', role: 'moderator', brands: ['brand01'] } });
    }
    if (path.endsWith('/tasks/queue')) {
      return route.fulfill({ json: { ready: [{ task_id: 'a', job_id: 'b', task: 'voice', scene_id: '1' }], inflight: [] } });
    }
    if (path.endsWith('/tasks/dead-letter')) {
      return route.fulfill({ json: [{ task_id: 'c', job_id: 'b', error: 'Worker timeout' }] });
    }
    return route.fulfill({ json: [] });
  });

  await page.goto('/mc/queue');
  const queue = page.getByTestId('queue-page');
  await expect(queue.getByRole('heading', { name: 'Черга виконання' })).toBeVisible();
  await expect(queue.getByText('Синтез голосу')).toBeVisible();
  await expect(queue.getByText('Не вдалося виконати завдання')).toBeVisible();
  await expect(queue.getByText('Worker timeout')).not.toBeVisible();
  await page.getByTestId('language-en').click();
  await expect(queue.getByRole('heading', { name: 'Execution queue' })).toBeVisible();
  await expect(queue.getByText('Voice synthesis')).toBeVisible();
  await expect(queue.getByText('Task failed', { exact: true })).toBeVisible();
  await queue.getByText('Technical details').click();
  await expect(queue.getByText('Worker timeout')).toBeVisible();
  await expect(page).toHaveURL(/\/mc\/queue$/);
});
