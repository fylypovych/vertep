import { expect, test } from '@playwright/test';

const job = { job_id: 'JP-22', topic: 'Репортаж Production', brand_id: 'brand-a',
  character_id: 'reader', status: 'NEW', priority: 1, created_at: '2026-12-15T10:00:00Z',
  scheduled_for: '2026-12-15T11:00:00Z', stages: {}, scenes: [], artifacts: [], events: [],
  task_type: 'image', approval_status: 'pending', published_to: [] };

for (const width of [1280, 390]) {
 for (const theme of ["void", "light"] as const) {
  test(`dedicated MC queue and Job detail at ${width}px (${theme})`, async ({ page }, testInfo) => {
    await page.addInitScript(value => window.localStorage.setItem("vertep_mc_theme", value), theme);
    await page.setViewportSize({ width, height: 900 });
    const mutations: string[] = [];
    await page.route('**/*', route => {
      const { hostname } = new URL(route.request().url());
      return ['localhost', '127.0.0.1'].includes(hostname) ? route.continue() : route.abort();
    });
    await page.route('**/api/**', route => {
      const { pathname } = new URL(route.request().url());
      const method = route.request().method();
      if (method !== 'GET') mutations.push(method + ' ' + pathname);
      if (pathname === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'reader',
        role: 'moderator', brands: ['brand-a'] } });
      if (pathname === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
      if (pathname === '/api/setup') return route.fulfill({ json: { configured: true, roles: {}, hardware: {} } });
      if (pathname === '/api/modules/navigation') return route.fulfill({ json: { items: [] } });
      if (pathname === '/api/tasks/queue') return route.fulfill({ json: {
        ready: [{ task: 'image', task_id: 'ready-a', job_id: 'JP-22', scene_id: 's1' }],
        inflight: [{ task: 'image', task_id: 'work-b', job_id: 'JP-22' }],
      } });
      if (pathname === '/api/tasks/dead-letter') return route.fulfill({ json: [
        { task: 'image', task_id: 'dead-c', job_id: 'JP-22', scene_id: 's1', error: 'model unavailable' },
      ] });
      if (pathname === '/api/jobs/JP-22') return route.fulfill({ json: job });
      if (pathname === '/api/jobs') return route.fulfill({ json: [job] });
      return route.fulfill({ json: [] });
    });
    await page.goto('/mc/queue');
    const queue = page.getByTestId('queue-page');
    await expect(queue.getByRole('heading', { name: 'Черга виконання', exact: true })).toBeVisible();
    await expect(queue.getByText('Репортаж Production')).toBeVisible();
    await expect(queue.getByText('Не вдалося виконати завдання', { exact: true })).toBeVisible();
    await expect(queue.getByText('model unavailable')).not.toBeVisible();
    await queue.getByText('Технічні подробиці', { exact: true }).click();
    await expect(queue.getByText('model unavailable')).toBeVisible();
    await expect(queue.getByText(/ready-a/)).toBeVisible();
    await expect(queue.getByText(/work-b/)).toBeVisible();
    await expect(queue.getByTestId('mc-queue-retry')).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.screenshot({path: testInfo.outputPath(`mc-queue-${width}-${theme}.png`), animations: 'disabled', fullPage: true});
    const details = queue.locator('#mc-queue-scheduled').getByRole('link', { name: 'Відкрити' });
    await details.focus();
    await details.press('Enter');
    await expect(page).toHaveURL(/\/mc\/jobs\/JP-22$/);
    const detail = page.getByTestId('mc-job-detail');
    await expect(detail.getByRole('heading', { name: 'Репортаж Production' })).toBeVisible();
    await expect(detail.getByText(/JP-22 · brand-a/)).toBeVisible();
    await expect(detail.getByTestId('edit-job-button')).toBeDisabled();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    expect(mutations).toEqual([]);
    await page.screenshot({path: testInfo.outputPath(`mc-job-detail-${width}-${theme}.png`), animations: 'disabled', fullPage: true});
  });
}
}
