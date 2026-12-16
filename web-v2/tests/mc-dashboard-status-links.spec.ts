import { expect, test } from '@playwright/test';

const groups = {
  active: 'TTS_GENERATING', queued: 'NEW', completed: 'READY', failed: 'VIDEO_FAILED',
  paused: 'PAUSED', cancelled: 'CANCELLED', waiting: 'WAITING_FOR_SYSTEM',
} as const;

test('dashboard status tiles open the matching Jobs filter', async ({ page }) => {
  const jobs = Object.entries(groups).map(([group, status]) => ({
    job_id: 'job-' + group, topic: 'fixture-' + group, status, brand_id: 'brand-a',
    character_id: 'reader', priority: 1, created_at: '2026-12-15T10:00:00Z',
  }));
  await page.route('**/api/**', route => {
    const { pathname, searchParams } = new URL(route.request().url());
    if (pathname === '/api/session') return route.fulfill({ json: {
      authenticated: true, user: 'reader', role: 'moderator', brands: ['brand-a'],
    } });
    if (pathname === '/api/setup') return route.fulfill({ json: { configured: true, roles: {}, hardware: {} } });
    if (pathname === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (pathname === '/api/modules/navigation') return route.fulfill({ json: { items: [] } });
    if (pathname === '/api/jobs') {
      if (!searchParams.has('page')) return route.fulfill({ json: jobs });
      const group = searchParams.get('status_group');
      const items = jobs.filter(job => !group || job.job_id === 'job-' + group);
      return route.fulfill({ json: { items, total: items.length, page: 1, per_page: 20, pages: 1, has_more: false } });
    }
    return route.fulfill({ json: [] });
  });

  for (const group of Object.keys(groups)) {
    await page.goto('/mc');
    const tile = page.getByTestId('job-status-' + group);
    await expect(tile).toContainText('1');
    await expect(tile).toHaveAttribute('href', '/mc/jobs?group=' + group);
    const request = page.waitForRequest(req => {
      const url = new URL(req.url());
      return url.pathname === '/api/jobs' && url.searchParams.get('status_group') === group;
    });
    await tile.focus();
    await tile.press('Enter');
    await request;
    await expect(page.getByTestId('jobs-status-filter')).toHaveValue(group);
    await expect(page.getByTestId('jobs-table').getByText('fixture-' + group)).toBeVisible();
    await expect(page.getByTestId('jobs-table').getByRole('rowgroup').last().getByRole('row')).toHaveCount(1);
  }
});
