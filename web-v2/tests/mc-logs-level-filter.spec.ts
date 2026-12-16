import { expect, test } from '@playwright/test';

test('MC log level applies immediately, preserves filters and cancels an older request', async ({ page }) => {
  let releaseWarning!: () => void;
  let warningFinished!: () => void;
  const warningGate = new Promise<void>(resolve => { releaseWarning = resolve; });
  const warningDone = new Promise<void>(resolve => { warningFinished = resolve; });

  await page.route('**/api/**', async route => {
    const { pathname, searchParams } = new URL(route.request().url());
    if (pathname === '/api/session') return route.fulfill({ json: {
      authenticated: true, user: 'reader', role: 'moderator', brands: ['brand-a'],
    } });
    if (pathname === '/api/setup') return route.fulfill({ json: { configured: true, roles: {}, hardware: {} } });
    if (pathname === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (pathname === '/api/modules/navigation') return route.fulfill({ json: { items: [] } });
    if (pathname === '/api/logs') {
      const level = searchParams.get('level');
      const json = [{ level: level || 'INFO', message: 'fixture-' + (level || 'ALL'), logger: 'CORE',
        timestamp: '2026-12-15T10:00:00Z' }];
      if (level === 'WARNING') {
        await warningGate;
        try { await route.fulfill({ json }); } catch { /* browser canceled the superseded request */ }
        finally { warningFinished(); }
        return;
      }
      return route.fulfill({ json });
    }
    return route.fulfill({ json: [] });
  });
  const requestFor = (level: string | null) => page.waitForRequest(request => {
    const url = new URL(request.url());
    return url.pathname === '/api/logs' && url.searchParams.get('level') === level;
  });

  await page.goto('/mc/logs');
  const logs = page.getByTestId('logs-page');
  await expect(logs.getByText('fixture-ALL')).toBeVisible();
  const level = logs.locator('select[name="level"]');
  await logs.getByLabel('Job ID').fill('job-filter');
  await logs.locator('input[name="nodeName"]').fill('worker-filter');
  await logs.locator('select[name="limit"]').selectOption({ label: '500' });

  const warning = requestFor('WARNING');
  try {
    await level.selectOption('WARNING');
    const warningRequest = await warning;
    const canceled = page.waitForEvent('requestfailed', request => request === warningRequest);
    const error = requestFor('ERROR');
    await level.selectOption('ERROR');
    const params = new URL((await error).url()).searchParams;
    expect(Object.fromEntries(params)).toMatchObject({
      level: 'ERROR', job_id: 'job-filter', node_name: 'worker-filter', limit: '500', include_alerts: 'true',
    });
    expect(params.has('before')).toBe(false);
    await expect(logs.getByText('fixture-ERROR')).toBeVisible();
    await canceled;
  } finally {
    releaseWarning();
  }
  await warningDone;
  await expect(logs.getByText('fixture-WARNING')).toHaveCount(0);
  await expect(logs.getByText('fixture-ERROR')).toBeVisible();

  const all = requestFor(null);
  await level.selectOption('');
  await all;
  await expect(logs.getByText('fixture-ALL')).toBeVisible();
});
